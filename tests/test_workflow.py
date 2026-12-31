from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import fcntl
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
TASK = "shared-task"


class Checkpoints:
    """Test host with a single local SQLite store for transition checkpoints."""

    def __init__(self, root):
        self.root = root
        self.before_save = None
        self.after_save = None
        with closing(sqlite3.connect(root / "host.sqlite3")) as db:
            db.execute("CREATE TABLE checkpoints (key TEXT PRIMARY KEY, value TEXT)")
            db.commit()

    @contextmanager
    def locked(self):
        with (self.root / "host.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(sqlite3.connect(self.root / "host.sqlite3")) as db:
                yield SQLiteCheckpoint(db, self)


class SQLiteCheckpoint:
    def __init__(self, db, host):
        self.db = db
        self.host = host

    def load(self, key, default):
        row = self.db.execute("SELECT value FROM checkpoints WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def save(self, key, value):
        if self.host.before_save:
            self.host.before_save(key, value)
        self.db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?, ?)", (key, json.dumps(value)))
        self.db.commit()
        if self.host.after_save:
            self.host.after_save(key, value)

    def attempts(self, task_id):
        return self.load(task_id, [])

    def save_attempts(self, task_id, entries):
        self.save(task_id, entries)

    def task_ids(self):
        return [row[0] for row in self.db.execute("SELECT key FROM checkpoints WHERE key != '@pin'")]

    def pin(self):
        return self.load("@pin", None)

    def save_pin(self, pin):
        self.save("@pin", pin)


class StagedPackage:
    """Stand-in for an owner adapter reading an already staged package."""

    def __init__(self, root):
        self.root = root
        self.scenario = root / "scenario.json"
        self.scenario.write_text(json.dumps({"expected_version": "1.2.3"}))
        self.admission = "allow"
        self.spend = 5
        self.permit = True
        self.check_calls = 0
        self.authorizations = 0
        self.writes = 0
        self.lookups = 0
        self.check_failure = None
        self.write_failure = None
        self.remote_missing_is_final = False
        self.stage()
        (root / "target").mkdir()

    def stage(self, version="1.2.3"):
        with tarfile.open(self.root / "staged.tgz", "w:gz") as package:
            body = json.dumps({"name": "synthetic-staged-package", "version": version}).encode()
            member = tarfile.TarInfo("package/package.json")
            member.size = len(body)
            package.addfile(member, io.BytesIO(body))

    def plan(self, task):
        return {"input_version": "oss-stage-v1", "admission": self.admission,
                "inputs": {"scenario": self.scenario.read_bytes(), "permission": bytes([self.permit])},
                "limits": {"attempts": 6, "spend": self.spend, "spend_unit": "tokens"},
                "handoff": {"task": task, "goal": "Stage a package with the requested version."}}

    def artifact(self, proposal):
        if proposal != {"staged_package": "fixture"}:
            return b""
        return (self.root / "staged.tgz").read_bytes()

    def verify(self, task, plan, proposal, artifact):
        self.check_calls += 1
        if self.check_failure == "before":
            raise KeyboardInterrupt
        if self.check_failure == "unavailable":
            return {"outcome": "unavailable", "evidence": {"reason": "checker offline"}}
        if not artifact:
            return {"outcome": "rejected", "evidence": {"reason": "unknown staging reference"}}
        with tarfile.open(fileobj=io.BytesIO(artifact), mode="r:gz") as package:
            with package.extractfile("package/package.json") as manifest:
                version = json.load(manifest)["version"]
        expected = json.loads(plan["inputs"]["scenario"])["expected_version"]
        return {"outcome": "passed" if version == expected else "rejected",
                "evidence": {"observed": version, "expected": expected}}

    def authorize(self, plan, intent):
        self.authorizations += 1
        return self.permit and intent["target"] == "synthetic-registry"

    def send(self, intent, artifact):
        if self.write_failure == "before":
            raise TimeoutError("interrupted before the external write")
        with (self.root / "target" / intent["operation_id"]).open("xb") as file:
            file.write(artifact)
        self.writes += 1
        if self.write_failure == "after":
            raise TimeoutError("the external write happened and its response was lost")
        return self.lookup(intent)

    def lookup(self, intent):
        import hashlib

        self.lookups += 1
        file = self.root / "target" / intent["operation_id"]
        if not file.exists() and not self.remote_missing_is_final:
            return None
        observed = hashlib.sha256(file.read_bytes()).hexdigest() if file.exists() else intent["artifact_hash"]
        return {"operation_id": intent["operation_id"], "target": intent["target"],
                "artifact_hash": observed, "outcome": "applied" if file.exists() else "not_applied",
                "evidence": {"lookup": "synthetic-registry"}}


class NodeMigration:
    """A second adapter with different inputs and a plain JSON artifact."""

    def __init__(self, root):
        self.root = root
        self.plan_file = root / "plan.json"
        self.plan_file.write_text('{"from": 20, "to": 22}')

    def plan(self, task):
        return {"input_version": "node-plan-v1", "admission": "allow",
                "inputs": {"plan": self.plan_file.read_bytes()},
                "limits": {"attempts": 2, "spend": 2, "spend_unit": "handoffs"},
                "handoff": {"goal": "Propose the target engine version."}}

    def artifact(self, proposal):
        return json.dumps(proposal, sort_keys=True).encode()

    def verify(self, task, plan, proposal, artifact):
        target = json.loads(plan["inputs"]["plan"])["to"]
        return {"outcome": "passed" if json.loads(artifact) == {"engines": {"node": target}} else "rejected",
                "evidence": {"target": target}}


def stage_response(request, proposal=None):
    return request["response_template"] | {"proposal": {"staged_package": "fixture"} if proposal is None else proposal}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        from factory_engine.engine import Engine, Runtime
        from factory_engine.state import Problem

        self.Problem = Problem
        temp = tempfile.TemporaryDirectory(prefix="factory-callback-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = Checkpoints(self.root)
        self.adapter = StagedPackage(self.root)
        self.engine = Engine(Runtime(), self.host.locked, self.adapter)

    def fails(self, code, fn, *args, **kwargs):
        with self.assertRaises(self.Problem) as context:
            fn(*args, **kwargs)
        self.assertEqual(context.exception.code, code)

    def ready(self):
        request = self.engine.issue(TASK, 3)
        self.engine.record(stage_response(request), 2)
        packet = self.engine.verify(TASK)
        self.assertEqual(packet["verdict"], "ready_for_review")
        return packet["packet_hash"]

    def test_reserve_before_work_and_keep_bound_until_usage_recovers(self):
        self.adapter.admission = "deny"
        self.fails("admission_deny", self.engine.run, TASK, 2, lambda request: self.fail("worker started"))
        self.adapter.admission = "allow"
        self.adapter.spend = 0
        self.fails("budget_exceeded", self.engine.run, TASK, 1, lambda request: self.fail("worker started"))
        self.adapter.spend = 5

        def worker(request):
            with closing(sqlite3.connect(self.root / "host.sqlite3")) as db:
                checkpoint, = db.execute("SELECT value FROM checkpoints WHERE key = ?", (TASK,)).fetchone()
            row = json.loads(checkpoint)[0]
            self.assertEqual((row["reserved"], row["spent"]), (3, None))
            self.assertEqual(request["reserved"], row["reserved"])
            self.response = stage_response(request)
            return self.response, None

        self.fails("usage_unknown", self.engine.run, TASK, 3, worker)
        self.fails("pending_request", self.engine.run, TASK, 1, lambda request: self.fail("worker repeated"))
        self.fails("not_checkable", self.engine.verify, TASK)
        self.fails("replay_mismatch", self.engine.record, self.response | {"proposal": []}, 2)
        self.assertEqual(self.engine.record(self.response, 2), {"status": "received", "spent": 2})
        self.assertEqual(self.engine.record(self.response, 2), {"status": "received", "spent": 2})
        self.fails("replay_mismatch", self.engine.record, self.response, 3)
        self.assertEqual(len(self.engine.status(TASK)), 1)
        self.assertEqual(self.adapter.check_calls, 0)

    def test_charge_on_exception_and_over_bound_before_verification(self):
        def worker(request):
            raise TimeoutError("lost statistics")

        with self.assertRaises(TimeoutError):
            self.engine.run(TASK, 2, worker)
        row, = self.engine.status(TASK)
        self.assertEqual((row["status"], row["reserved"], row["spent"]), ("awaiting_usage", 2, None))
        recovered = {key: row[key] for key in ("request_id", "revision")}
        recovered.update(schema=1, task_id=TASK, proposal=None)
        self.assertEqual(self.engine.record(recovered, 3)["status"], "budget_exceeded")
        self.assertEqual(self.engine.record(recovered, 3)["spent"], 3)
        self.fails("not_checkable", self.engine.verify, TASK)
        self.fails("budget_exceeded", self.engine.issue, TASK, 3)
        self.assertEqual(self.adapter.check_calls, 0)
        self.assertEqual(self.engine.issue(TASK, 2)["reserved"], 2)

    def test_plan_change_after_reserve_prevents_dispatch(self):
        def change_plan(key, entries):
            if entries[-1]["status"] == "awaiting_usage":
                self.adapter.admission = "deny"

        self.host.after_save = change_plan
        self.fails("admission_deny", self.engine.run, TASK, 1, lambda request: self.fail("worker started"))
        self.assertEqual(self.engine.status(TASK)[-1]["spent"], 0)

    def test_concurrent_reservations_and_foreign_response(self):
        def contender():
            try:
                return self.engine.issue(TASK, 4)
            except self.Problem as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: contender(), range(2)))
        self.assertEqual(results.count("pending_request"), 1)
        self.assertEqual(len(self.engine.status(TASK)), 1)
        request = next(value for value in results if isinstance(value, dict))
        self.fails("foreign_response", self.engine.record, stage_response(request) | {"revision": "0" * 64}, 1)
        self.adapter.scenario.write_text('{"expected_version": "2.0.0"}')
        self.engine.record(stage_response(request), 1)
        self.assertEqual(self.engine.verify(TASK)["verdict"], "stale")
        self.assertEqual(self.adapter.check_calls, 0)

    def test_unavailable_check_and_candidate_rejection_have_different_outcomes(self):
        request = self.engine.issue(TASK, 2)
        self.adapter.stage("0.0.0")
        response = stage_response(request)
        self.engine.record(response, 1)
        self.adapter.check_failure = "unavailable"
        unavailable = self.engine.verify(TASK)
        self.assertEqual(unavailable["verdict"], "verification_error")
        self.fails("not_ready", self.engine.review, TASK)
        self.adapter.check_failure = None
        rejected = self.engine.verify(TASK)
        self.assertEqual(rejected["verdict"], "verification_failed")
        self.assertEqual(rejected["report"]["evidence"]["observed"], "0.0.0")
        self.assertEqual(self.engine.record(response, 1)["spent"], 1)
        self.fails("not_ready", self.engine.review, TASK)
        self.assertEqual([run["status"] for run in self.engine.status(TASK)[0]["runs"]],
                         ["verification_error", "verification_failed"])

    def test_interruption_before_and_after_check_preserves_one_charge(self):
        request = self.engine.issue(TASK, 3)
        self.engine.record(stage_response(request), 2)
        self.adapter.check_failure = "before"
        with self.assertRaises(KeyboardInterrupt):
            self.engine.verify(TASK)
        self.assertEqual(self.engine.status(TASK)[0]["runs"], [{"status": "running"}])
        self.adapter.check_failure = None

        def lose_ack(key, entries):
            if entries[-1]["status"] == "ready_for_review":
                raise TimeoutError("checkpoint committed")

        self.host.after_save = lose_ack
        with self.assertRaises(TimeoutError):
            self.engine.verify(TASK)
        self.host.after_save = None
        self.assertEqual(self.engine.review(TASK)["verdict"], "ready_for_review")
        self.assertEqual(self.engine.status(TASK)[0]["spent"], 2)
        self.fails("not_checkable", self.engine.verify, TASK)

    def test_missing_evidence_is_not_run_and_can_be_retried_without_worker(self):
        for index, (outcome, evidence) in enumerate((
            ("passed", None), ("passed", {"checks": [None, {}, " "]}), ("not_run", None),
        )):
            with self.subTest(outcome=outcome, evidence=evidence):
                task = f"proof-{index}"
                worker_calls = []

                def worker(request):
                    worker_calls.append(request)
                    return stage_response(request), 1

                self.adapter.verify = lambda *args: {"outcome": outcome, "evidence": evidence}
                self.engine.run(task, 1, worker)
                packet = self.engine.verify(task)
                self.assertEqual(packet["verdict"], "verification_not_run")
                self.assertNotIn("verification_hash", packet)
                self.fails("not_ready", self.engine.review, task)
                self.fails("not_ready", self.engine.send, task, packet["packet_hash"], "synthetic-registry")
                self.assertEqual(self.engine.status(task)[0]["verification_freshness"], "historical")
                self.adapter.verify = lambda *args: {"outcome": "passed", "evidence": {"empty": False, "count": 0}}
                recovered = self.engine.verify(task)
                self.assertEqual(recovered["verdict"], "ready_for_review")
                self.assertNotEqual(recovered["packet_hash"], packet["packet_hash"])
                self.assertEqual(self.engine.review(task)["report"]["evidence"], {"empty": False, "count": 0})
                self.assertEqual(self.engine.status(task)[0]["spent"], 1)
                self.assertEqual(len(worker_calls), 1)
        self.assertEqual(self.adapter.writes, 0)

    def test_review_and_send_revalidate_exact_evidence(self):
        packet_hash = self.ready()
        self.adapter.check_failure = "unavailable"
        self.fails("review_mismatch", self.engine.review, TASK, decision="approved", packet_hash=packet_hash)
        self.assertNotIn("decision", self.engine.status(TASK)[0])
        self.adapter.check_failure = None
        with self.host.locked() as checkpoint:
            rows = checkpoint.attempts(TASK)
            original_evidence = rows[0]["packet"]["report"]["evidence"]
            rows[0]["packet"]["report"]["evidence"] = {"observed": "substituted in storage"}
            checkpoint.save_attempts(TASK, rows)
        self.fails("review_mismatch", self.engine.review, TASK)
        with self.host.locked() as checkpoint:
            rows[0]["packet"]["report"]["evidence"] = original_evidence
            checkpoint.save_attempts(TASK, rows)
        approved = self.engine.review(TASK, decision="approved", packet_hash=packet_hash)
        self.assertEqual(approved, self.engine.review(TASK))
        self.adapter.check_failure = "unavailable"
        self.fails("review_mismatch", self.engine.send, TASK, packet_hash, "synthetic-registry")
        self.assertNotIn("effect", self.engine.status(TASK)[0])

        self.adapter.check_failure = None
        original = self.adapter.verify

        def other_report(task, plan, proposal, artifact):
            return original(task, plan, proposal, artifact) | {"evidence": {"observation": "substituted"}}

        self.adapter.verify = other_report
        self.fails("review_mismatch", self.engine.review, TASK)
        self.fails("review_mismatch", self.engine.send, TASK, packet_hash, "synthetic-registry")
        self.assertEqual(self.adapter.writes, 0)
        self.adapter.verify = original
        self.assertEqual(self.engine.send(TASK, packet_hash, "synthetic-registry")["receipt"]["outcome"], "applied")
        self.fails("effect_recorded", self.engine.send, TASK, packet_hash, "synthetic-registry")
        record, = self.engine.status(TASK)
        self.assertEqual((record["spent"], len(record["runs"]), self.adapter.check_calls, self.adapter.writes),
                         (2, 1, 8, 1))

    def test_lost_receipt_lookup_does_not_require_current_evidence(self):
        packet_hash = self.ready()
        self.engine.review(TASK, decision="approved", packet_hash=packet_hash)
        self.adapter.write_failure = "after"
        with self.assertRaises(TimeoutError):
            self.engine.send(TASK, packet_hash, "synthetic-registry")
        operation_id = self.engine.status(TASK)[0]["effect"]["intent"]["operation_id"]
        checks = self.adapter.check_calls
        self.adapter.check_failure = "unavailable"
        self.fails("effect_recorded", self.engine.send, TASK, packet_hash, "synthetic-registry")
        effect = self.engine.reconcile(TASK, operation_id)
        self.assertEqual(effect["receipt"]["outcome"], "applied")
        self.assertEqual((self.adapter.check_calls, self.adapter.writes), (checks, 1))

    def test_review_exact_packet_permission_and_artifact(self):
        packet_hash = self.ready()
        self.fails("approval_required", self.engine.send, TASK, packet_hash, "synthetic-registry")
        self.fails("review_hash", self.engine.review, TASK, decision="approved", packet_hash="0" * 64)
        self.engine.review(TASK, decision="approved", packet_hash=packet_hash)
        self.fails("permission_denied", self.engine.send, TASK, packet_hash, "a-different-target")
        self.adapter.permit = False
        self.fails("stale_request", self.engine.send, TASK, packet_hash, "synthetic-registry")
        self.adapter.permit = True
        original = (self.root / "staged.tgz").read_bytes()
        self.adapter.stage("9.0.0")
        self.fails("artifact_changed", self.engine.send, TASK, packet_hash, "synthetic-registry")
        self.fails("artifact_changed", self.engine.review, TASK)
        self.assertEqual((self.adapter.writes, self.adapter.authorizations), (0, 1))
        (self.root / "staged.tgz").write_bytes(original)
        lost = self.adapter.send
        self.adapter.send = lambda intent, artifact: lost(intent, artifact) | {"operation_id": "other"}
        self.fails("foreign_receipt", self.engine.send, TASK, packet_hash, "synthetic-registry")
        effect = self.engine.status(TASK)[0]["effect"]
        self.assertIsNone(effect["receipt"])
        self.fails("effect_recorded", self.engine.send, TASK, packet_hash, "synthetic-registry")
        confirmed = self.engine.reconcile(TASK, effect["intent"]["operation_id"])
        self.assertEqual(confirmed["receipt"]["outcome"], "applied")
        self.assertEqual(self.adapter.writes, 1)

    def test_external_callback_is_blocked_until_intent_is_durable(self):
        packet_hash = self.ready()
        self.engine.review(TASK, decision="approved", packet_hash=packet_hash)

        def fail_intent(key, entries):
            if "effect" in entries[-1]:
                raise OSError("checkpoint could not be stored")

        self.host.before_save = fail_intent
        with self.assertRaises(OSError):
            self.engine.send(TASK, packet_hash, "synthetic-registry")
        self.assertEqual(self.adapter.writes, 0)
        self.assertNotIn("effect", self.engine.status(TASK)[0])
        self.host.before_save = None
        self.assertEqual(self.engine.send(TASK, packet_hash, "synthetic-registry")["receipt"]["outcome"], "applied")
        self.assertEqual(self.adapter.writes, 1)

    def test_lost_effect_reconciles_without_write_even_after_plan_change(self):
        packet_hash = self.ready()
        self.engine.review(TASK, decision="approved", packet_hash=packet_hash)
        self.adapter.write_failure = "before"
        with self.assertRaises(TimeoutError):
            self.engine.send(TASK, packet_hash, "synthetic-registry")
        effect = self.engine.status(TASK)[0]["effect"]
        key = effect["intent"]["operation_id"]
        self.adapter.scenario.write_text('{"expected_version": "9.0.0"}')
        self.fails("pending_request", self.engine.issue, TASK, 2)
        self.fails("foreign_effect", self.engine.reconcile, TASK, "0" * 32)
        self.assertIsNone(self.engine.reconcile(TASK, key)["receipt"])
        self.adapter.remote_missing_is_final = True
        self.assertEqual(self.engine.reconcile(TASK, key)["receipt"]["outcome"], "not_applied")
        self.assertEqual(self.adapter.writes, 0)
        self.assertEqual(self.engine.issue(TASK, 2)["reserved"], 2)

    def test_reconciliation_is_bound_to_the_original_adapter_bytes(self):
        from factory_engine.engine import Engine, Runtime

        source = self.root / "lookup.py"
        original = b"lookup_version = 1\n"
        source.write_bytes(original)
        self.engine = Engine(Runtime(), self.host.locked, self.adapter, adapter_sources=(source,))
        packet_hash = self.ready()
        self.engine.review(TASK, decision="approved", packet_hash=packet_hash)
        self.adapter.write_failure = "after"
        with self.assertRaises(TimeoutError):
            self.engine.send(TASK, packet_hash, "synthetic-registry")
        operation = self.engine.status(TASK)[0]["effect"]["intent"]["operation_id"]
        source.write_text("lookup_version = 2\n")
        changed = Engine(Runtime(), self.host.locked, self.adapter, adapter_sources=(source,))
        self.fails("adapter_changed", changed.reconcile, TASK, operation)
        source.write_bytes(original)
        self.assertEqual(self.engine.reconcile(TASK, operation)["receipt"]["outcome"], "applied")
        self.assertEqual((self.adapter.writes, self.adapter.lookups), (1, 1))

    def test_node_adapter_uses_same_transitions(self):
        from factory_engine.engine import Engine, Runtime

        adapter = NodeMigration(self.root)
        engine = Engine(Runtime(), self.host.locked, adapter)
        handoff = engine.issue(TASK, 1)
        engine.record(stage_response(handoff, {"engines": {"node": 22}}), 1)
        packet = engine.verify(TASK)
        self.assertEqual(packet["report"]["evidence"], {"target": 22})
        adapter.plan_file.write_text('{"from": 20, "to": 23}')
        self.fails("stale_request", engine.review, TASK, decision="approved", packet_hash=packet["packet_hash"])

    def test_adapter_source_bytes_change_the_revision(self):
        from factory_engine.engine import Engine, Runtime

        module = self.root / "checks.py"
        module.write_text("expected = 1\n")
        engine = Engine(Runtime(), self.host.locked, self.adapter, adapter_sources=(module,))
        request = engine.issue(TASK, 1)
        engine.record(stage_response(request), 1)
        module.write_text("expected = 2\n")
        self.assertEqual(engine.verify(TASK)["reason"], "adapter_changed")
        new = Engine(Runtime(), self.host.locked, self.adapter, adapter_sources=(module,))
        self.assertNotEqual(new.issue(TASK, 1)["response_template"]["revision"], request["response_template"]["revision"])


class AdapterReleaseTests(unittest.TestCase):
    def test_two_sqlite_installations_keep_effect_across_release_switch(self):
        with tempfile.TemporaryDirectory(prefix="factory-adapter-release-") as name:
            root = Path(name)
            env = {"HOME": name, "TMPDIR": name}
            tree = root / "source-b"
            tree.mkdir()
            for folder in ("factory_engine", "seed"):
                shutil.copytree(SOURCE / folder, tree / folder, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copyfile(SOURCE / "build_release.py", tree / "build_release.py")
            (tree / "factory_engine/__init__.py").write_text('CODE_VERSION = "1.0.2"\n')
            archives = []
            for source, filename in ((SOURCE, "a.pyz"), (tree, "b.pyz")):
                archive = root / filename
                result = subprocess.run([sys.executable, "-B", str(source / "build_release.py"), str(archive)],
                                        cwd=root, env=env, check=True, capture_output=True, text=True)
                archives += [str(archive), result.stdout.strip()]
            result = subprocess.run([sys.executable, "-IB", __file__, str(root), *archives],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


def upgrade_smoke(root, archive_a, hash_a, archive_b, hash_b):
    sys.path.insert(0, str(SOURCE))
    from factory import load_release

    one, two = (root / name for name in ("one", "two"))
    one.mkdir()
    two.mkdir()
    host_one, host_two = Checkpoints(one), Checkpoints(two)
    first, second = StagedPackage(one), StagedPackage(two)
    with load_release(archive_a, hash_a) as engine:
        a_one, a_two = engine(host_one.locked, first), engine(host_two.locked, second)
        pin_a1, pin_a2 = a_one.select(), a_two.select()
        request_a1, request_a2 = a_one.issue(TASK, 3), a_two.issue(TASK, 2)
        assert request_a1["response_template"]["request_id"] != request_a2["response_template"]["request_id"]
        a_one.record(stage_response(request_a1), 2)
        packet = a_one.verify(TASK)
        a_one.review(TASK, decision="approved", packet_hash=packet["packet_hash"])
        first.write_failure = "after"
        try:
            a_one.send(TASK, packet["packet_hash"], "synthetic-registry")
        except TimeoutError:
            pass
        else:
            raise AssertionError("expected a lost response after the write")
        record, = a_one.status(TASK)
        intent = record["effect"]["intent"]
        assert record["effect"]["receipt"] is None
        assert len(list((one / "target").iterdir())) == first.writes == 1
    with load_release(archive_b, hash_b) as engine:
        b_one = engine(host_one.locked, first)
        for host, adapter in ((host_one, first), (host_two, second)):
            try:
                engine(host.locked, adapter).select()
            except Exception as error:
                assert error.code == "release_busy"
            else:
                raise AssertionError("the release changed with pending work")
    with load_release(archive_a, hash_a) as engine:
        a_one, a_two = engine(host_one.locked, first), engine(host_two.locked, second)
        a_one.reconcile(TASK, intent["operation_id"])
        a_two.record(request_a2["response_template"], 1)
    with load_release(archive_b, hash_b) as engine:
        for host, adapter, pin in ((host_one, first, pin_a1), (host_two, second, pin_a2)):
            instance = engine(host.locked, adapter)
            assert instance.select()["generation"] != pin["generation"]
            assert instance.select()["release"]["version"] == "1.0.2"
            assert instance.status(TASK)[-1]["spent"] in (1, 2)
    with load_release(archive_a, hash_a) as engine:
        a_one = engine(host_one.locked, first)
        pin = a_one.select()
        assert pin["generation"] != pin_a1["generation"]
        record, = a_one.status(TASK)
        assert record["effect"]["receipt"]["outcome"] == "applied"
        assert record["spent"] == 2 and first.writes == 1
        assert not second.writes and not list((two / "target").iterdir())


if __name__ == "__main__":
    upgrade_smoke(Path(sys.argv[1]), *sys.argv[2:])
