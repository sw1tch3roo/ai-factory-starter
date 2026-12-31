"""Registration of owner-selected OSS Contributor installations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
from threading import RLock
import time
import uuid

from apps.factory_sessions.protocols import Failure
from apps.factory_sessions.service import key
from .setup import dump

SOURCE_DIGEST = "5cef8922a6a064073682d8b4a8109c41228baf9ef1df1ec756bfda8c00fd381b"
BOOTSTRAP = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"
RELEASE = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"
ACTIONS = {"oss_status", "oss_queue", "oss_run", "oss_pause", "oss_stop", "oss_resume", "oss_selection",
           "oss_experience", "oss_results", "oss_rights_status", "oss_rights_decide", "oss_handoff",
           "oss_task", "oss_activity", "oss_hint", "oss_limits", "oss_retry", "oss_discover", "oss_routes", "oss_pass"}
REPO = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+")
SHA = re.compile(r"[a-f0-9]{64}")
TARGET_ID = re.compile(r"[0-9a-f]{32}")
SYNTHETIC_NODE = "83f766c7d54f39f0f8f99bf6ae4364c1db505399c2fb270155d3d975d2789c37"
SEALED_EXAMPLE = "4851dfbf386d9f0a13e26f73d84c11426d917425b739e35b3a1f45271ad14889"
EXECUTORS = {"main": ("fixture-main", "fixture-main-alt"),
             "implement": ("fixture-builder",), "review": ("fixture-reviewer",)}
PASS_CONTROLS = {"status", "activity", "hint", "limits", "retry", "pause", "stop", "resume", "discover"}
MAX_OUTPUT = 2 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tree_digest(root, *, ignore=()):
    files = {}
    stack = [root]
    while stack:
        for path in stack.pop().iterdir():
            relative = path.relative_to(root)
            if relative.parts[0] in ignore:
                continue
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                stack.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_size <= 8 * 1024 * 1024:
                files[relative.as_posix()] = [stat.S_IMODE(info.st_mode), digest(path.read_bytes())]
                if len(files) > 200:
                    raise Failure("oss_source_changed")
            else:
                raise Failure("oss_source_changed")
    return digest(dump(files).encode())


def example_metadata(entry):
    fixture = entry["fixture"]
    if (not fixture or fixture["sha256"] != SEALED_EXAMPLE
            or entry["projects"] != {"example/repo": 123} or entry["owner_id"] != 48866003):
        return {}
    try:
        if tree_digest(private_directory(fixture["root"])) == SEALED_EXAMPLE:
            return {"example_key": "synthetic-parser-10"}
    except (OSError, Failure):
        pass
    return {}


def private_directory(raw):
    path = Path(raw)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise Failure("oss_registration_invalid")
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Failure("oss_registration_invalid")
    return path


class OSSBackend:
    kind = "oss_contributor"
    catalog = "registered-oss"
    title = "OSS Contributor"
    actions = ACTIONS

    def __init__(self, host):
        self.host = host
        self.registrations = {}
        self.release = next((label for label, spec in host.config["releases"].items()
                             if spec["sha256"] == RELEASE), None)
        self.reason = "oss_registration_required"
        catalog = host.config.get("oss_catalog")
        if not catalog:
            return
        if not isinstance(catalog, dict) or len(catalog) > 12:
            self.reason = "oss_registration_invalid"
            return
        if not self.release or host.config["bootstrap"]["sha256"] != BOOTSTRAP:
            self.reason = "oss_release_unavailable"
            return
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            self.reason = "oss_sandbox_unavailable"
            return
        try:
            for name, spec in catalog.items():
                self.registrations[key(name)] = self.registration(spec)
        except (OSError, ValueError, TypeError, Failure):
            self.registrations.clear()
            self.reason = "oss_registration_invalid"
            return
        self.reason = None

    def registration(self, spec):
        from .host import shape

        shape(spec, "root profile projects owner_id fixture")
        root = private_directory(spec["root"])
        for known in self.registrations.values():
            if root.is_relative_to(known["root"]) or known["root"].is_relative_to(root):
                raise Failure("oss_registration_invalid")
        profile = private_directory(root / key(spec["profile"]))
        source = root / "source"
        if source.is_symlink() or not source.is_dir() or tree_digest(source, ignore=(".oss-state",)) != SOURCE_DIGEST:
            raise Failure("oss_source_changed")
        projects = spec["projects"]
        if (type(spec["owner_id"]) is not int or not 0 < spec["owner_id"] < 2**53
                or not isinstance(projects, dict) or not 1 <= len(projects) <= 32
                or any(not REPO.fullmatch(name) or type(repo) is not int or not 0 < repo < 2**53
                       for name, repo in projects.items())
                or len(set(projects.values())) != len(projects)):
            raise Failure("oss_registration_invalid")
        fixture = spec["fixture"]
        if fixture is not None:
            shape(fixture, "sha256 node")
            fixture_dir = private_directory(root / "fixture")
            if tree_digest(fixture_dir) != fixture["sha256"] or not (fixture_dir / "driver.py").is_file():
                raise Failure("oss_fixture_unapproved")
            node = Path(fixture["node"]).resolve(strict=True)
            if not Path(fixture["node"]).is_absolute() or digest(node.read_bytes()) != SYNTHETIC_NODE:
                raise Failure("oss_fixture_unapproved")
            fixture = {"root": fixture_dir, "node": node, "sha256": fixture["sha256"]}
        return {"root": root, "source": source, "profile": profile, "projects": projects,
                "owner_id": spec["owner_id"], "fixture": fixture,
                "binding": digest(dump(spec).encode())}

    def descriptor(self):
        return {"id": self.kind, "catalog": self.catalog, "title": self.title, "available": self.reason is None,
                "reason": self.reason, "release": self.release, "registrations": [
                    {"id": name, "projects": sorted(entry["projects"]),
                     "execution": "synthetic_fixture" if entry["fixture"] else "guarded_runner_required"}
                    | example_metadata(entry)
                    for name, entry in self.registrations.items()]}

    def selection(self, args):
        from .host import shape

        shape(args, "adapter catalog registration")
        if self.reason:
            raise Failure(self.reason)
        registration = key(args["registration"])
        if args["catalog"] != self.catalog or registration not in self.registrations:
            raise Failure("ready_catalog_denied")
        if any(row.get("registration") == registration and row["adapter"] == self.kind
               for row in self.host.ready.rows()):
            raise Failure("oss_registration_in_use")
        return {"registration": registration, "binding": self.registrations[registration]["binding"]}

    def entry(self, row):
        entry = self.registrations.get(row["registration"])
        if not entry or entry["binding"] != row["binding"]:
            raise Failure("oss_registration_changed")
        return entry

    def prepare(self, row):
        self.call(self.entry(row), "bind", {})

    def open(self, row):
        return OSSProject(self, row)

    def call(self, entry, action, args, expires_at=None):
        with self.channel(entry, action, args, expires_at) as send:
            return send()

    @contextmanager
    def channel(self, entry, action, args, expires_at=None):
        source, profile = entry["source"], entry["profile"]
        if tree_digest(source, ignore=(".oss-state",)) != SOURCE_DIGEST:
            raise Failure("oss_source_changed")
        state = source / ".oss-state"
        if state.exists() or state.is_symlink():
            private_directory(state)
        bootstrap = Path(self.host.config["bootstrap"]["path"]).resolve(strict=True)
        release = Path(self.host.config["releases"][self.release]["path"]).resolve(strict=True)
        if digest(bootstrap.read_bytes()) != BOOTSTRAP or digest(release.read_bytes()) != RELEASE:
            raise Failure("oss_release_unavailable")
        python = Path(sys.executable).resolve(strict=True)
        worker = Path(__file__).with_name("oss_worker.py").resolve()
        fixture = entry["fixture"] if action == "serve_pass" else None
        if action == "serve_pass" and (not fixture or tree_digest(fixture["root"]) != fixture["sha256"]
                                or digest(fixture["node"].read_bytes()) != SYNTHETIC_NODE):
            raise Failure("oss_guarded_runner_required")
        with tempfile.TemporaryDirectory(prefix="oss-call-", dir=entry["root"]) as temp:
            # paths below are selected exclusively by the host owner.
            def rules(paths, kind):
                return " ".join(f"({kind} {json.dumps(str(path))})" for path in paths)

            read = [source, profile, temp]
            literal = [bootstrap, release, worker]
            executables = [python]
            framework = python.parent.parent / "Resources/Python.app/Contents/MacOS/Python"
            if framework.is_file():
                executables.append(framework.resolve())
            if fixture:
                read += [fixture["root"]]
                literal += [fixture["node"]]
                literal += [Path("/usr/bin/patch")]
                executables += [fixture["node"], Path("/usr/bin/patch")]
            # The system interpreter needs metadata for path resolution. Fence user and temporary data.
            private = rules(("/Users", "/Volumes", "/private/tmp", "/private/var/folders",
                             "/private/var/root", "/private/etc", "/opt", "/usr/local"), "subpath")
            read.append(Path(sys.base_prefix).resolve())
            literal += executables + [Path("/private/etc/localtime")]
            policy = ("(version 1) (allow default) (deny network*) "
                      f"(deny file-read-data (require-all (require-any {private}) "
                      f"(require-not (require-any {rules(read, 'subpath')} {rules(literal, 'literal')})))) "
                      f"(deny file-write*) (allow file-write* {rules((state, profile, temp), 'subpath')} "
                      '(literal "/dev/null")) '
                      f"(deny process-exec) (allow process-exec {rules(executables, 'literal')})")
            message = {"source": str(source), "profile": str(profile), "action": action, "args": args,
                       "bootstrap": str(bootstrap), "release": str(release),
                       "fixture": str(fixture["root"]) if fixture else None,
                       "node": str(fixture["node"]) if fixture else None,
                       "projects": entry["projects"], "owner_id": entry["owner_id"], "expires_at": expires_at}
            env = {"HOME": temp, "TMPDIR": temp, "PATH": "", "LC_ALL": "C"}
            with subprocess.Popen(["/usr/bin/sandbox-exec", "-p", policy, str(python), "-IB", str(worker)],
                                  cwd=temp, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0) as process:
                def send(payload=None):
                    try:
                        process.stdin.write((dump(message if payload is None else payload) + "\n").encode())
                        process.stdin.flush()
                        data = bytearray()
                        deadline = time.monotonic() + 15
                        while b"\n" not in data:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                                raise Failure("worker_timeout")
                            chunk = os.read(process.stdout.fileno(), 65536)
                            if not chunk:
                                raise Failure("worker_channel_lost")
                            data.extend(chunk)
                            if len(data) > MAX_OUTPUT:
                                raise Failure("oss_output_too_large")
                        body = json.loads(data)
                    except (OSError, ValueError):
                        raise Failure("worker_channel_lost") from None
                    if "error" in body:
                        code = body["error"]
                        raise Failure(code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,80}", code)
                                      else "oss_operation_blocked")
                    return body["result"]

                try:
                    yield send
                finally:
                    try:
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait()


class OSSProject:
    def __init__(self, backend, row):
        self.backend, self.host, self.name = backend, backend.host, row["id"]
        self.registration = backend.entry(row)
        self.controller = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oss-control")
        self.runner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oss-run")
        self.current = None
        self.channel_lock = RLock()
        self.active = None
        with self.host.journal.transaction():
            pending = self.host.journal.db.execute("""
                SELECT json_extract(e.body, '$.data') FROM events e
                WHERE e.installation=? AND json_extract(e.body, '$.type')='oss_work'
                  AND json_extract(e.body, '$.data.state') IN ('scheduled','started')
                  AND NOT EXISTS (
                    SELECT 1 FROM events later
                    WHERE later.installation=e.installation AND later.seq>e.seq
                      AND json_extract(later.body, '$.type')='oss_work'
                      AND json_extract(later.body, '$.data.id')=json_extract(e.body, '$.data.id'))
                """, (self.name,)).fetchall()
            for (data,) in pending:
                self.host.journal.event(self.name, "oss_work", json.loads(data) | {
                    "state": "outcome_unknown", "reason": "host_restarted"})

    def snapshot(self):
        return {"id": self.name, "kind": self.backend.kind, "title": self.backend.title,
                "control": self.host.journal.project(self.name), "projects": sorted(self.registration["projects"]),
                "mode": "synthetic_fixture" if self.registration["fixture"] else "guarded_runner_required",
                "write_readiness": "external_transport_unavailable"} | example_metadata(self.registration)

    def stop(self):
        self.controller.shutdown()
        self.runner.shutdown()

    def routing(self):
        control = self.host.journal.project(self.name)
        choices = EXECUTORS if self.registration["fixture"] else {}
        return {"revision": control.get("executor_revision", 1), "allowed": choices,
                "selected": control.get("executors", {role: variants[0] for role, variants in choices.items()}),
                "mode": "synthetic_fixture" if choices else "guarded_runner_required"}

    def hint_target(self, task, attempt, stage, expires_at):
        with self.channel_lock:
            if not self.active:
                return False
            activity = self.active({"action": "activity", "args": {"command_request_id": None},
                                    "expires_at": expires_at})
        return any(agent["phase"] == stage and (target := agent["target"])
                   and target["id"] == task and target["attempt_id"] == attempt and target["can_hint"]
                   for agent in activity["agents"])

    def dispatch(self, command):
        from .host import now, shape

        action, args = command["action"], command["args"]
        if action not in ACTIONS:
            raise Failure("operation_denied")
        if self.host.journal.project(self.name)["version"] != command["version"]:
            raise Failure("stale_project")
        if command["expires_at"] <= now():
            raise Failure("expired_operation")
        busy = self.current is not None and not self.current.done()
        routing = self.routing()
        if action == "oss_routes":
            shape(args, "expected_revision selected confirmed")
            if args["confirmed"] is not True:
                raise Failure("confirmation_required")
            if busy:
                raise Failure("oss_runner_busy")
            if type(args["expected_revision"]) is not int or args["expected_revision"] != routing["revision"]:
                raise Failure("oss_routes_changed")
            chosen = args["selected"]
            if (not routing["allowed"] or not isinstance(chosen, dict) or chosen.keys() != routing["allowed"].keys()
                    or any(chosen[role] not in variants for role, variants in routing["allowed"].items())):
                raise Failure("oss_executor_denied")
            control = self.host.journal.project(self.name)
            self.host.journal.save_project(self.name, control | {"version": control["version"] + 1,
                                            "executor_revision": routing["revision"] + 1, "executors": chosen}, action)
            return self.routing()

        if action in ("oss_run", "oss_pass"):
            if not self.registration["fixture"]:
                raise Failure("oss_guarded_runner_required")
            shape(args, "task confirmed routes_revision executor_revision" if action == "oss_run"
                  else "confirmed executor_revision")
            if args["confirmed"] is not True:
                raise Failure("confirmation_required")
            if type(args["executor_revision"]) is not int or args["executor_revision"] != routing["revision"]:
                raise Failure("oss_routes_changed")
            if action == "oss_pass":
                return self.schedule(command, routing, None, None, busy)
            key(args["task"])
            if not isinstance(args["routes_revision"], str) or not SHA.fullmatch(args["routes_revision"]):
                raise Failure("invalid_fields")
            return self.schedule(command, routing, args["task"], args["routes_revision"], busy)

        name = action.removeprefix("oss_")
        if name in PASS_CONTROLS:
            args = args | {"command_request_id": str(uuid.uuid5(
                uuid.NAMESPACE_URL, self.registration["binding"] + "/" + self.name + "/" + command["id"]))}
        if name == "discover" and not self.registration["fixture"]:
            raise Failure("oss_guarded_runner_required")
        if busy and name in {"queue", "retry"}:
            raise Failure("oss_runner_busy")
        with self.channel_lock:
            if self.active and name in PASS_CONTROLS:
                result = self.active({"action": name, "args": args, "expires_at": command["expires_at"]})
            else:
                result = self.backend.call(self.registration, name, args, command["expires_at"])
        if name == "status":
            return result | {"executors": routing}
        if name == "activity" and "oss_hint" not in self.host.config["permissions"]:
            for agent in result["agents"]:
                if agent["target"]:
                    agent["target"]["can_hint"] = False
        if name == "discover" and result["state"] == "requested" and not busy:
            # OSS coalesces requests and records its own cooldown and global search result.
            self.schedule(command, routing, None, None, busy)
        if name in {"discover", "retry"}:
            result = result | {"request_id": args["command_request_id"]}
        if name in {"pause", "stop", "resume"}:
            control = self.host.journal.project(self.name)
            self.host.journal.save_project(self.name, control | {"version": control["version"] + 1,
                                                                "paused": name != "resume"}, action)
        return result

    def schedule(self, command, routing, task, routes_revision, busy):
        if not self.registration["fixture"]:
            raise Failure("oss_guarded_runner_required")
        if busy:
            raise Failure("oss_runner_busy")
        with self.host.journal.transaction():
            self.host.journal.event(self.name, "oss_work", {"id": command["id"], "task": task, "state": "scheduled"})
        self.current = self.runner.submit(self.run, command, routing, task, routes_revision)
        return {"state": "scheduled", "operation": command["id"], "mode": "synthetic_fixture"}

    def run(self, command, routing, task, routes_revision):
        from .host import now

        operation = command["id"]
        with self.host.journal.transaction():
            self.host.journal.event(self.name, "oss_work", {"id": operation, "task": task, "state": "started"})
        try:
            control = self.host.journal.project(self.name)
            if control["version"] != command["version"] or control["paused"]:
                raise Failure("stale_project")
            if command["expires_at"] <= now():
                raise Failure("expired_operation")
            args = {"task": task, "routes_revision": routes_revision, "routing": routing,
                    "expires_at": command["expires_at"]}
            with self.backend.channel(self.registration, "serve_pass", args) as send:
                with self.channel_lock:
                    send()
                    self.active = send
                until = time.monotonic() + 180
                try:
                    while True:
                        with self.channel_lock:
                            result = send({"action": "poll"})
                        if result is not None:
                            break
                        if time.monotonic() >= until:
                            raise Failure("worker_timeout")
                        time.sleep(0.1)
                finally:
                    with self.channel_lock:
                        self.active = None
        except (Failure, OSError) as error:
            state = "outcome_unknown" if str(error) in ("worker_channel_lost", "worker_timeout") else "refused"
            data = {"state": state, "reason": str(error) if isinstance(error, Failure) else "oss_worker_unavailable"}
        else:
            data = {"state": "observed", "result": result}
        with self.host.journal.transaction():
            self.host.journal.event(self.name, "oss_work", {"id": operation, "task": task} | data)
