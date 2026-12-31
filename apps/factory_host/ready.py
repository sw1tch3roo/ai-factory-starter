"""The server-owned catalogue of reviewed controllers."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
from threading import Event, RLock, Thread

from apps.factory_sessions.protocols import Failure
from apps.factory_sessions.service import key
from .oss_ready import OSSBackend
from .setup import SOURCE, dump, entry

CREATE = "wizard_install_ready"
NODE_ACTIONS = {"node_approve", "node_revoke", "node_retry", "node_reconcile", "node_handoff"}
JOURNAL_ACTIONS = {"reconcile-pending", "handoff", "operations"}
LIMIT = 12
NODE_FILES = ("cli.py", "fixtures.py", "migration.py", "mirror.py", "node.sb",
              "node_migration.py", "reviewer.py", "store.py", "support.py")
NODE_SOURCE = "c783173e69e6a681bbbf21adaffc853fc329ce23b84588cb958371afc83f8395"
NODE_RELEASE = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"
NODE_BOOTSTRAP = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"


class NodeBackend:
    kind = "node_migration"
    catalog = "offline-node-fixtures"
    title = "Node.js and npm migration demo"
    actions = NODE_ACTIONS

    def __init__(self, host):
        self.host = host
        self.tools = host.config.get("node_demo")
        self.release = next((name for name, item in host.config["releases"].items()
                             if item["sha256"] == NODE_RELEASE), None)
        self.projects = []
        self.pilot = None
        self.reason = self.unavailable()

    def unavailable(self):
        if platform.system() != "Darwin" or platform.machine() != "arm64" or not Path("/usr/bin/sandbox-exec").is_file():
            return "macos_arm64_seatbelt_required"
        if sys.version_info < (3, 12):
            return "node_python_312_required"
        if not self.tools:
            return "approved_node_bundles_required"
        if self.release is None or self.host.config["bootstrap"]["sha256"] != NODE_BOOTSTRAP:
            return "node_release_unavailable"
        try:
            result = self.call("probe")
        except Failure as error:
            return str(error)
        self.projects, self.pilot = result["projects"], result["pilot"]
        return None

    def descriptor(self):
        return {"id": self.kind, "catalog": self.catalog, "title": self.title, "demo": True,
                "available": self.reason is None, "reason": self.reason,
                "projects": self.projects, "pilot": self.pilot, "release": self.release,
                "execution": "deterministic_local", "destination": "local_team_inbox"}

    def call(self, action, *, root=None, name=None, payload=None, projects=None):
        try:
            adapter = SOURCE / "examples/node-migration"
            digest = hashlib.sha256(dump({
                name: hashlib.sha256((adapter / name).read_bytes()).hexdigest() for name in NODE_FILES
            }).encode()).hexdigest()
            if digest != NODE_SOURCE:
                raise Failure("node_adapter_not_approved")
            message = {"action": action, "tools": self.tools,
                       "bootstrap": self.host.config["bootstrap"]["path"],
                       "release": self.host.config["releases"][self.release]["path"],
                       "root": str(root), "name": name, "payload": payload, "projects": projects}
            with tempfile.TemporaryDirectory(prefix="node-call-", dir=self.host.root) as work:
                env = {"PATH": "/usr/bin:/bin", "HOME": work, "TMPDIR": work, "XDG_CACHE_HOME": work, "LC_ALL": "C"}
                with tempfile.TemporaryFile(dir=work) as output:
                    with subprocess.Popen([sys.executable, "-IB", str(Path(__file__).with_name("node_native.py"))],
                                          stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                                          cwd=work, env=env, start_new_session=True) as process:
                        try:
                            process.communicate(dump(message).encode(), timeout=240)
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            process.wait()
                            raise Failure("worker_timeout") from None
                        if process.returncode:
                            raise Failure("worker_channel_lost")
                    output.seek(0)
                    raw = output.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise Failure("node_output_too_large")
            data = json.loads(raw)
            if "error" in data:
                error = data["error"]
                raise Failure(error if isinstance(error, str) and re.fullmatch(r"[a-z0-9_]{1,80}", error)
                              else "node_check_unavailable")
            return data["result"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise Failure("node_check_unavailable") from error

    def prepare(self, row):
        if self.reason:
            raise Failure(self.reason)
        root = self.host.root / row["id"]
        self.call("create", root=root, name=row["id"], projects=row["projects"])

    def selection(self, args):
        from .host import shape

        shape(args, "adapter catalog projects")
        if self.reason:
            raise Failure(self.reason)
        if args["catalog"] != self.catalog:
            raise Failure("ready_catalog_denied")
        projects = args["projects"]
        if (not isinstance(projects, list) or not 1 <= len(projects) <= len(self.projects)
            or any(not isinstance(value, str) or value not in self.projects for value in projects)
            or projects[0] != self.pilot or len(set(projects)) != len(projects)):
            raise Failure("node_scope_denied")
        return {"projects": projects}

    def open(self, row):
        return NodeProject(self, row)


class NodeProject:
    def __init__(self, backend, row):
        self.backend, self.host = backend, backend.host
        self.name = row["id"]
        self.directory = entry(self.host.root, self.name)
        if self.directory != self.host.root / self.name:
            raise Failure("node_instance_path_changed")
        self.controller = ThreadPoolExecutor(max_workers=1, thread_name_prefix="node-controller")
        self.stopping = Event()
        self.lock = RLock()
        self.product = None
        self.operations = None
        self.diagnostic = None
        self.last_pass = None
        self.waiting = None
        self.phase = "starting"
        with self.host.journal.changed:
            saved = self.host.journal.db.execute(
                "SELECT json_extract(body,'$.data.usable_publication') FROM events WHERE installation=? "
                "AND json_extract(body,'$.data.usable_publication') IS NOT NULL ORDER BY seq DESC LIMIT 1",
                (self.name,)).fetchone()
            campaign = self.host.journal.db.execute(
                "SELECT json_extract(body,'$.data.campaign') FROM events WHERE installation=? AND "
                "json_extract(body,'$.type') = 'node_changed' AND json_extract(body,'$.data.campaign') IS NOT NULL "
                "ORDER BY seq DESC LIMIT 1", (self.name,)).fetchone()
        self.usable_publication = json.loads(saved[0]) if saved else None
        self.campaign_binding = campaign[0] if campaign else None
        self.observer = Thread(target=self.observe, name="node-observer", daemon=True)
        self.observer.start()

    def call(self, action, **payload):
        if self.backend.reason and (action not in JOURNAL_ACTIONS or self.backend.release is None):
            raise Failure(self.backend.reason)
        return self.backend.call(action, root=self.directory, name=self.name, payload=payload)

    def refresh(self, product, phase, *, operations=None, diagnostic=None):
        campaign = (product or {}).get("campaign", {})
        mirror = campaign.get("mirror", {})
        usable = mirror.get("last_usable")
        if mirror.get("freshness") == "fresh" and not campaign["blockers"]:
            usable = {key: value for key, value in mirror.items() if key != "freshness"}
        if product is not None:
            operations = {key: product[key] for key in ("local_operations", "pending_receipts")}
        with self.lock:
            if (self.product, self.phase, self.operations, self.diagnostic) == (product, phase, operations, diagnostic):
                return
            self.product, self.phase = product, phase
            self.operations, self.diagnostic = operations, diagnostic
            if campaign.get("id"):
                self.campaign_binding = campaign["id"]
            if usable == self.usable_publication:
                usable = None
            elif usable:
                self.usable_publication = usable
        event = {"phase": phase, "campaign": campaign.get("id"),
                 "operations": len((product or {}).get("local_operations", ()))}
        if usable:
            event["usable_publication"] = usable
        with self.host.journal.transaction():
            self.host.journal.event(self.name, "node_changed", event)

    def observe(self):
        while not self.stopping.is_set():
            self.controller.submit(self.tick).result()
            self.stopping.wait(1)

    def tick(self):
        from .host import now

        revoked = self.host.journal.project(self.name).get("revoked")
        active_pass = False
        try:
            status = self.call("status")
            if revoked:
                self.refresh(status, "revoked")
                return
            if status == self.waiting:
                return
            campaign = status["campaign"]
            if not status["pending_receipts"] and (campaign["blockers"] or
                                                   (campaign["decision"] or {}).get("value") != "approved"):
                self.waiting = status
                self.refresh(status, "pair_unavailable" if campaign["blockers"] else "awaiting_pair_decision")
                return
            self.refresh(status, "running")
            active_pass = True
            pass_result = self.call("cycle")
            phase = pass_result["state"]
            product = self.call("status")
            self.last_pass = (now(), {
                "status": "finished_before_revocation",
                "accepted_operations": sorted(set(product["local_operations"]) - set(status["local_operations"])),
                "pending_operations": [item["operation_id"] for item in product["pending_receipts"]],
            })
            self.waiting = None if phase == "advanced" or product["pending_receipts"] else product
            self.refresh(product, phase)
        except Failure as error:
            self.waiting = None
            if active_pass:
                self.last_pass = (now(), {"status": "outcome_unknown"})
            try:
                operations = self.call("operations")
            except Failure:
                operations = None
            self.refresh(None, "revoked" if revoked else str(error), operations=operations, diagnostic=str(error))

    def snapshot(self):
        with self.lock:
            return {"id": self.name, "kind": self.backend.kind, "title": self.backend.title,
                    "control": self.host.journal.project(self.name), "phase": self.phase, "status": self.product,
                    "campaign_binding": self.campaign_binding, "diagnostic": self.diagnostic,
                    "operations": self.operations,
                    "last_usable_publication": self.usable_publication}

    def stop(self):
        self.stopping.set()
        self.observer.join()
        self.controller.shutdown()

    def dispatch(self, command):
        from .host import now, shape

        action, args = command["action"], command["args"]
        if action not in NODE_ACTIONS:
            raise Failure("operation_denied")
        control = self.host.journal.project(self.name)
        if command["version"] != control["version"]:
            raise Failure("stale_project")
        if command["expires_at"] <= now():
            raise Failure("expired_operation")
        if action == "node_handoff":
            shape(args, "operation")
            return self.call("handoff", operation=key(args["operation"]))
        if action == "node_reconcile":
            shape(args, "task operation")
            key(args["task"])
            key(args["operation"])
            self.waiting = None
            return self.call("reconcile-pending", **args)
        if control.get("revoked"):
            raise Failure("node_exercise_revoked")
        if action == "node_revoke":
            shape(args, "campaign")
            if self.campaign_binding is None:
                raise Failure("campaign_binding_unavailable")
            if args["campaign"] != self.campaign_binding:
                raise Failure("stale_campaign")
            in_flight = self.last_pass[1] if self.last_pass and self.last_pass[0] >= command["accepted_at"] else None
            result = self.host.journal.save_project(self.name, control | {
                "revoked": True, "paused": True, "version": control["version"] + 1,
                "revocation": {"campaign": self.campaign_binding, "in_flight": in_flight},
            }, action)
            self.refresh(self.product, "revoked", operations=self.operations, diagnostic=self.diagnostic)
            return result
        status = self.call("status")
        self.refresh(status, self.phase)
        campaign = status["campaign"]
        if action == "node_retry":
            if set(args) not in ({"campaign", "task"}, {"campaign", "task", "operation"},
                                 {"campaign", "task", "packet_hash"}):
                raise Failure("invalid_fields")
        else:
            shape(args, "campaign")
        if args["campaign"] != campaign["id"] or campaign["id"] is None:
            raise Failure("stale_campaign")
        if command["expires_at"] <= now():
            raise Failure("expired_operation")
        if "packet_hash" in args:
            return self.call("recheck", campaign=campaign["id"], task=key(args["task"]), packet_hash=key(args["packet_hash"]))
        self.waiting = None
        if action == "node_approve":
            return self.call("decide-pair", campaign=campaign["id"], decision="approved")
        retry = {name: key(args[name]) for name in ("task", "operation") if name in args}
        if not any(item.get("task") == retry["task"] for wave in status["waves"] for item in wave):
            raise Failure("stale_task")
        return self.call("retry", **retry)


# Only server code can register a controller and its allowed actions.
CONTROLLERS = (NodeBackend, OSSBackend)
READY_ACTIONS = set().union(*(controller.actions for controller in CONTROLLERS))


class ReadyFactories:
    def __init__(self, host):
        self.host = host
        self.backends = {controller.kind: controller(host) for controller in CONTROLLERS}
        self.lock = RLock()
        with host.journal.transaction():
            host.journal.db.execute("CREATE TABLE IF NOT EXISTS ready_factories (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        self.unavailable = {}
        for row in self.rows():
            if row["status"] == "active":
                try:
                    host.installations[row["id"]] = self.backends[row["adapter"]].open(row)
                except (OSError, ValueError, Failure):
                    self.unavailable[row["id"]] = "ready_factory_unavailable"

    def rows(self):
        with self.host.journal.changed:
            return [json.loads(body) for (body,) in self.host.journal.db.execute(
                "SELECT body FROM ready_factories ORDER BY id")]

    def catalog(self, templates, owner=None):
        adapters = [backend.descriptor() for backend in self.backends.values()]
        oss = next(item for item in adapters if item["id"] == OSSBackend.kind)
        if not oss["available"]:
            adapters.remove(oss)
        return {"adapters": adapters, "oss": oss,
                "templates": list(templates), "limit": LIMIT,
                "installations": [row | ({"error": self.unavailable[row["id"]]}
                                         if row["id"] in self.unavailable else {}) for row in self.rows()
                                  if self.host.journal.permits_installation(owner, row["id"])]}

    def save(self, row):
        with self.host.journal.transaction():
            self.host.journal.db.execute("INSERT OR REPLACE INTO ready_factories VALUES (?, ?)", (row["id"], dump(row)))
            self.host.journal.event(row["id"], "ready_factory", row)

    def install(self, parent, args, owner=None):
        with self.lock:
            backend = self.backends.get(key(args.get("adapter")))
            if not backend or parent.name not in self.host.wizard.templates:
                raise Failure("ready_catalog_denied")
            selection = backend.selection(args)
            if len(self.rows()) >= LIMIT:
                raise Failure("ready_capacity")
            name = "ready-" + os.urandom(8).hex()
            row = {"id": name, "adapter": backend.kind, "catalog": backend.catalog,
                   "status": "preparing"} | selection
            self.host.journal.claim_installation(name, owner)
            self.save(row)
            try:
                backend.prepare(row)
                project = backend.open(row)
            except (Failure, OSError):
                self.save(row | {"status": "failed"})
                raise
            row |= {"status": "active"}
            with self.host.journal.changed:
                self.host.journal.save_project(name, {"version": 1, "paused": False, "revoked": False}, CREATE)
                self.save(row)
                self.host.installations[name] = project
            return row
