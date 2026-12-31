"""Private, approved Engine worker and its host-side client."""

from contextlib import contextmanager, redirect_stdout
import os
from pathlib import Path
import select
import subprocess
import sys
import time
from threading import RLock

from apps.factory_sessions.protocols import Failure, json_read
from apps.factory_sessions.release import factory_release
from apps.factory_sessions.service import error_code
from .rules import AUTHOR, REVIEWER, Rules
from .setup import SOURCE, Starter, Store, bridge, dump, entry, load


MAX_RPC = 512 * 1024
ENTRY = "import sys; sys.path.insert(0, sys.argv.pop(1)); from apps.factory_host.worker import child; child()"


def child():
    root, name, release_name, config_digest, managed = sys.argv[1:]
    root = Path(root).resolve(strict=True)
    config, _ = load(root, config_digest)
    spec = json_read(sys.stdin.buffer.readline(MAX_RPC + 1)) if managed == "1" else config["installations"][name]
    directory = entry(root, spec["directory"])
    store = Store(directory / "engine.sqlite")
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        module = bridge(root, name, spec)
        if "rule" in spec:
            if spec["rule"]["phase"] == "active":
                if (directory / "product" / "adapter.json").read_text() != dump(spec["rule"]["source"]) + "\n":
                    raise Failure("draft_artifact_changed")
            adapter = Rules(spec["rule"], store)
        else:
            adapter = module.adapter(directory, store) if module else Starter(directory, store)
        starter = isinstance(adapter, Starter)
        tasks = tuple(adapter.tasks)
        if not tasks or len(set(tasks)) != len(tasks):
            raise ValueError("invalid trusted task registry")
        sources = tuple(getattr(adapter, "sources", ()))
        approved, release = config["bootstrap"], config["releases"][release_name]
        with factory_release(approved["path"], approved["sha256"], release["path"], release["sha256"]) as build:
            expected = None

            @contextmanager
            def locked():
                with store.locked() as state:
                    if expected is not None and adapter.plan(expected[0])["input_version"] != expected[1]:
                        raise Failure("stale_task")
                    yield state

            engine = build(locked, adapter, adapter_sources=sources)

            def reviewer_matches(packet):
                try:
                    reviewed = engine.review(REVIEWER)
                except Exception:
                    return False
                return ((reviewed.get("decision") or {}).get("value") != "rejected"
                        and reviewed["report"]["evidence"]["author_packet"] == packet)

            def describe(task):
                with store.locked():
                    plan = adapter.plan(task)
                    entries = store.attempts(task)
                    limit = plan["limits"]
                    spent = sum(row["spent"] for row in entries if row["spent"] is not None)
                    reserved = sum(row["reserved"] for row in entries if row["spent"] is None)
                    last = entries[-1] if entries else {}
                    historical_latest = last.get("status")
                    latest = historical_latest
                    if latest in ("ready_for_review", "approved", "rejected"):
                        # Compare the same revision the pinned Engine checks before review.
                        stale = (last.get("adapter_hash") != engine.adapter_hash or plan["admission"] != "allow"
                                 or last["revision"] != engine._snapshot(engine.runtime.active(store), task)["revision"])
                        if stale:
                            latest = "stale"
                    info = {"task": task, "version": plan["input_version"], "admission": plan["admission"],
                            "editable": starter,
                            "criterion": plan["handoff"]["criterion"] if starter else None,
                            "unit": limit["spend_unit"],
                            "limit": limit["spend"], "spent": spent, "reserved": reserved,
                            "remaining": limit["spend"] - spent - reserved, "attempt_limit": limit["attempts"],
                            "attempts": len(entries), "latest": latest, "historical_latest": historical_latest}
                    if task != AUTHOR or not isinstance(adapter, Rules):
                        return info
                    candidate = (last.get("packet") or {}).get("packet_hash") if latest == "ready_for_review" else None
                    target = adapter.plan(REVIEWER)
                    review = {"packet": candidate}
                    if candidate and target["admission"] == "allow":
                        review["target"] = {"role": "reviewer", "task": REVIEWER, "version": target["input_version"]}
                # Engine review acquires the store lock itself. RPCs are serialized.
                review["ready"] = bool(candidate and reviewer_matches(candidate))
                return info | {"independent_review": review}


            def dispatch(method, args):
                nonlocal expected
                if method == "select":
                    return engine.select()
                if method == "catalog":
                    return [describe(task) for task in tasks]
                if method == "record":
                    if args[0]["task_id"] not in tasks:
                        raise Failure("unknown_task")
                    return engine.record(*args)
                task, *values = args
                if task not in tasks:
                    raise Failure("unknown_task")
                if method == "issue":
                    bound, version, expires_at = values
                    if expires_at <= time.time_ns() // 1_000_000:
                        raise Failure("expired_operation")
                    expected = (task, version)
                    try:
                        return engine.issue(task, bound)
                    finally:
                        expected = None
                if method == "edit":
                    if not starter:
                        raise Failure("edit_unavailable")
                    with store.locked():
                        if adapter.plan(task)["input_version"] != values[0]:
                            raise Failure("stale_task")
                        adapter.edit(task, values[1])
                    return describe(task)
                if method == "trial_failure":
                    with store.locked():
                        entries = store.attempts(task)
                        packet = entries[-1].get("packet") if entries else None
                        if not packet or packet.get("packet_hash") != values[0]:
                            return None
                        return packet.get("report", {}).get("evidence")
                if method == "input":
                    if not isinstance(adapter, Rules) or AUTHOR not in tasks:
                        raise Failure("input_unavailable")
                    with store.locked():
                        adapter.input(*values)
                    return describe(task)
                if method == "verify":
                    return engine.verify(task)
                if method == "review":
                    if not values:
                        return engine.review(task)
                    decision, packet = values
                    if (task == AUTHOR and isinstance(adapter, Rules) and decision == "approved"
                            and not reviewer_matches(packet)):
                        raise Failure("reviewer_proof_required")
                    return engine.review(task, decision=decision, packet_hash=packet)
                raise Failure("worker_method")

            print('{"ready":true}', file=output, flush=True)
            while line := sys.stdin.buffer.readline(MAX_RPC + 1):
                try:
                    if len(line) > MAX_RPC:
                        raise Failure("worker_request_too_large")
                    method, args = json_read(line)
                    result = {"result": dispatch(method, args)}
                    encoded = dump(result)
                    if len(encoded.encode()) > MAX_RPC:
                        raise Failure("worker_response_too_large")
                except Exception as error:
                    encoded = dump({"error": error_code(error, "trusted_adapter_error")})
                print(encoded, file=output, flush=True)


class Worker:
    def __init__(self, root, name, release, config_digest, spec=None):
        scratch = root / "worker-scratch" / name
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            [sys.executable, "-IB", "-c", ENTRY, str(SOURCE), str(root), name, release, config_digest, "1" if spec is not None else "0"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=root, env={"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": os.defpath},
        )
        self.lock = RLock()
        try:
            if spec is not None:
                self.process.stdin.write(dump(spec).encode() + b"\n")
                self.process.stdin.flush()
            if self.read() != {"ready": True}:
                raise Failure("worker_start_failed")
        except BaseException:
            self.close()
            raise

    def read(self):
        output = self.process.stdout
        if not select.select([output], [], [], 60)[0]:
            raise Failure("worker_timeout")
        line = output.readline(MAX_RPC + 1)
        if not line or len(line) > MAX_RPC:
            raise Failure("worker_channel_lost")
        return json_read(line)

    def call(self, method, *args):
        with self.lock:
            try:
                payload = dump([method, args]).encode()
                if len(payload) > MAX_RPC:
                    raise Failure("worker_request_too_large")
                self.process.stdin.write(payload + b"\n")
                self.process.stdin.flush()
                result = self.read()
            except (OSError, ValueError, Failure) as error:
                self.close()
                raise Failure(error_code(error, "worker_channel_lost")) from None
            if "error" in result:
                raise Failure(result["error"])
            return result["result"]

    def close(self):
        with self.lock:
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()


class EngineBridge:
    """Expose only the operations used by 5A."""

    def __init__(self, worker):
        self.worker = worker
        self.versions = {}
        self.lock = RLock()

    def arm(self, task, version, expires_at, hint):
        with self.lock:
            self.versions[task] = (version, expires_at, hint)

    def disarm(self, task):
        with self.lock:
            self.versions.pop(task, None)

    def issue(self, task, bound):
        with self.lock:
            permission = self.versions.pop(task, None)
        if permission is None:
            raise Failure("stale_task")
        version, expires_at, hint = permission
        request = self.worker.call("issue", task, bound, version, expires_at)
        if hint:
            # This input belongs to the addressed handoff, outside its verified criterion.
            request["handoff"]["operator_hint"] = hint
        return request

    def record(self, response, spent):
        return self.worker.call("record", response, spent)

    def verify(self, task):
        return self.worker.call("verify", task)

    def review(self, task, *, decision=None, packet_hash=None):
        if decision is None:
            return self.worker.call("review", task)
        return self.worker.call("review", task, decision, packet_hash)
