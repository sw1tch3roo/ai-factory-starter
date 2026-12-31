from contextlib import contextmanager
from dataclasses import replace
import json
import os
from threading import RLock

from apps.factory_sessions.release import factory_release
from apps.factory_sessions.service import Address, Failure, Plan, Role, Service
from test_sessions import Harness


class Checkpoints:
    """Synthetic durable host implementing the public release store interface."""

    def __init__(self, work):
        self.path = work / "checkpoints.json"
        self.lock = RLock()

    @contextmanager
    def locked(self):
        with self.lock:
            yield self

    def read(self):
        return json.loads(self.path.read_bytes()) if self.path.exists() else {}

    def save(self, key, value):
        body = self.read() | {key: value}
        staging = self.path.with_suffix(".next")
        with staging.open("wb") as stream:
            stream.write(json.dumps(body).encode())
            stream.flush()
            os.fsync(stream.fileno())
        staging.replace(self.path)

    def attempts(self, task):
        return self.read().get(task, [])

    def save_attempts(self, task, entries):
        self.save(task, entries)

    def task_ids(self):
        return [task for task in self.read() if task != "@pin"]

    def pin(self):
        return self.read().get("@pin")

    def save_pin(self, pin):
        self.save("@pin", pin)


class ExampleAdapter:
    def __init__(self, unit="tokens"):
        self.version = "v1"
        self.unit = unit
        self.goal = "candidate"
        self.checks = 0

    def plan(self, task):
        return {"input_version": self.version, "admission": "allow", "inputs": {"goal": self.goal.encode()},
                "handoff": {"goal": self.goal}, "limits": {"attempts": 4, "spend": 40, "spend_unit": self.unit}}

    def artifact(self, proposal):
        return json.dumps(proposal, sort_keys=True).encode()

    def verify(self, task, plan, proposal, artifact):
        self.checks += 1
        return {"outcome": "passed" if json.loads(artifact) == {"value": "candidate"} else "rejected",
                "evidence": {"matches": proposal == {"value": "candidate"}}}


class ReleaseTests(Harness):
    def setUp(self):
        names = ("FACTORY_BOOTSTRAP", "FACTORY_BOOTSTRAP_SHA256", "FACTORY_RELEASE", "FACTORY_RELEASE_SHA256")
        values = [os.environ.get(name) for name in names]
        if not all(values):
            self.skipTest("provide the four approved Factory delivery settings")
        self.Engine = self.enterContext(factory_release(*values))
        super().setUp()
        self.install(self.http())

    def engine(self, adapter):
        store = Checkpoints(self.root)
        engine = self.Engine(store.locked, adapter)
        pin = engine.select()
        self.assertEqual(pin["release"]["version"], "1.0.1")
        self.assertEqual(pin["release"]["archive_hash"], os.environ["FACTORY_RELEASE_SHA256"])
        return engine, store

    def test_release_integrity_rejects_changed_approval(self):
        bootstrap = os.environ["FACTORY_BOOTSTRAP"]
        archive = os.environ["FACTORY_RELEASE"]
        bootstrap_sha = os.environ["FACTORY_BOOTSTRAP_SHA256"]
        archive_sha = os.environ["FACTORY_RELEASE_SHA256"]
        with self.assertRaisesRegex(ValueError, "bootstrap bytes differ"):
            with factory_release(bootstrap, "0" * 64, archive, archive_sha):
                self.fail("unexpected bootstrap release")
        with self.assertRaisesRegex(ValueError, "release bytes differ"):
            with factory_release(bootstrap, bootstrap_sha, archive, "0" * 64):
                self.fail("unexpected archive release")

    def test_verified_factory_reservation_charges_one_request(self):
        adapter = ExampleAdapter()
        adapter.goal = "hold-factory"
        engine, store = self.engine(adapter)
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            a = service.open("install", "chat", Plan("task", "v1", reserve=20, spend_unit="tokens"))
            with self.assertRaisesRegex(Failure, "factory_input_denied"):
                service.submit(a, "chat", "host context must stay with the host")
            one = service.submit(a, "one")
            self.await_command(service, a, "one", "delivered")
            reservation = engine.status("task")
            self.assertEqual(len(reservation), 1)
            self.assertEqual(reservation[0]["status"], "awaiting_usage")
            self.assertEqual(reservation[0]["reserved"], 20)
            self.assertIsNone(reservation[0]["spent"])
            (self.fixture / "hold-factory").touch()
            self.await_command(service, a, "one", "responded")
            packet = self.events(service, a, "factory_verification")[0]["data"]
            self.assertEqual(packet["verdict"], "ready_for_review")
            self.assertEqual(len(packet["packet_hash"]), 64)
            service.review(a, packet["packet_hash"], "approved")
            self.assertEqual(service.submit(a, "one"), {"id": "one", "status": "responded", "turn": one["turn"]})
            entry = store.attempts("task")[0]
            self.assertEqual(engine.record(entry["response"], 10), {"status": "approved", "spent": 10})
            self.assertEqual([(item["status"], item["spent"]) for item in engine.status("task")], [("approved", 10)])
            self.assertEqual((self.fixture / "http-requests").read_text().splitlines(), ["/api/chat"])
            journal = service.events(a.session)
            self.assertLess(next(row["seq"] for row in journal if row["type"] == "factory_reserved"),
                            next(row["seq"] for row in journal if row["data"].get("status") == "dispatched"))
            self.assertEqual(adapter.checks, 2)
            self.assertNotIn(entry["response"]["proposal"], [row["data"] for row in journal])

    def test_unknown_usage_holds_reserve_until_trusted_recovery(self):
        adapter = ExampleAdapter()
        adapter.goal = "unknown-usage"
        engine, store = self.engine(adapter)
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            a = service.open("install", "chat", Plan("task", "v1", reserve=20, spend_unit="tokens"))
            service.submit(a, "one")
            self.await_command(service, a, "one", "responded")
            receipt = self.events(service, a, "factory_receipt")[0]["data"]
            self.assertEqual((receipt["status"], receipt["spent"]), ("usage_unknown", None))
            self.assertEqual(engine.status("task")[0]["reserved"], 20)
            self.assertFalse(self.events(service, a, "factory_verification"))
            service.submit(a, "retry")
            self.await_command(service, a, "retry", "failed")
            self.assertEqual(self.events(service, a, "turn_finished")[-1]["data"]["reason"], "pending_request")
            response = store.attempts("task")[0]["response"]
            self.assertEqual(engine.record(response, 10), engine.record(response, 10))
            self.assertEqual(len(engine.status("task")), 1)
            self.assertEqual(len((self.fixture / "http-requests").read_text().splitlines()), 1)

    def test_review_rejects_changed_owner_plan_and_stale_binding(self):
        engine, _ = self.engine(ExampleAdapter())
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            a = service.open("install", "chat", Plan("task", "v1", reserve=20, spend_unit="tokens"))
            service.submit(a, "one")
            self.await_command(service, a, "one", "responded")
            packet = self.events(service, a, "factory_verification")[0]["data"]
            engine.adapter.version = "v2"
            with self.assertRaisesRegex(Failure, "stale_request"):
                service.review(a, packet["packet_hash"], "approved")
            newer = service.switch(a, Plan("another", "v2", reserve=20, spend_unit="tokens"))
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.review(a, packet["packet_hash"], "approved")
            with self.assertRaisesRegex(Failure, "stale_review"):
                service.review(newer, packet["packet_hash"], "approved")
            self.assertFalse(self.events(service, a, "factory_review"))

    def test_hard_handoff_role_requires_all_capabilities(self):
        adapter = ExampleAdapter("handoffs")
        engine, _ = self.engine(adapter)
        config = self.installations["install"]
        config.connections["local"] = replace(config.connections["local"], confined=True)
        config.roles["strict"] = Role(("local",), requires=frozenset({
            "isolation", "restricted_rights", "structured_output", "handoff_budget"}))
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            with self.assertRaisesRegex(Failure, "capability_unavailable"):
                service.open("install", "strict", Plan("task", "v1", reserve=1, spend_unit="tokens"))
            a = service.open("install", "strict", Plan("task", "v1", reserve=1, spend_unit="handoffs"))
            service.submit(a, "one")
            self.await_command(service, a, "one", "responded")
            self.assertEqual(engine.status("task")[0]["spent"], 1)

    def test_lost_response_recovers_exact_receipt_through_host_api(self):
        adapter = ExampleAdapter()
        adapter.goal = "cut"
        engine, store = self.engine(adapter)
        for restart, task in ((False, "live"), (True, "restart")):
            with self.subTest(restart=restart):
                def recover(service):
                    with self.assertRaisesRegex(Failure, "foreign_response"):
                        service.recover_factory(original, response | {"request_id": "foreign"}, 10)
                    recovery = service.recover_factory(original, response, 10)
                    self.assertEqual(recovery["receipt"], {"status": "received", "spent": 10})
                    self.assertEqual(recovery["verification"]["verdict"], "ready_for_review")
                    replay = service.recover_factory(original, response, 10)
                    self.assertEqual(replay["receipt"]["status"], "ready_for_review")
                    self.assertEqual(replay["verification"], recovery["verification"])
                    receipts = [item["data"] for item in service.events(original.session)
                                if item["type"] == "factory_receipt" and item["data"].get("spent") is not None]
                    self.assertEqual([item["spent"] for item in receipts], [10])
                    with self.assertRaisesRegex(Failure, "replay_mismatch"):
                        service.recover_factory(original, response | {"proposal": {"value": "replaced"}}, 10)
                    self.assertEqual([(entry["status"], entry["spent"]) for entry in engine.status(task)],
                                     [("ready_for_review", 10)])

                with Service(self.journal, self.installations, engines={"install": engine}) as service:
                    a = service.open("install", "chat", Plan(task, "v1", reserve=20, spend_unit="tokens"))
                    job = service.submit(a, "one")
                    self.await_command(service, a, "one", "delivery_unknown")
                    self.assertNotIn("response", store.attempts(task)[0])
                    self.assertIsNone(engine.status(task)[0]["spent"])
                    self.assertEqual(engine.status(task)[0]["reserved"], 20)
                    response = json.loads((self.fixture / "provider-result.json").read_text())
                    original = Address(a.session, a.generation, a.plan_version, job["turn"])
                    if not restart:
                        recover(service)
                if restart:
                    restarted_engine = self.Engine(store.locked, adapter)
                    with Service(self.journal, self.installations, engines={"install": restarted_engine}) as service:
                        self.assertEqual(service.state(a.session)["status"], "detached")
                        recover(service)
        self.assertEqual((self.fixture / "http-requests").read_text().splitlines(), ["/api/chat"] * 2)
        self.assertEqual(adapter.checks, 2)

    def test_hard_token_budget_checks_entire_approved_request_before_post(self):
        adapter = ExampleAdapter()
        engine, _ = self.engine(adapter)
        config = self.installations["install"]
        config.roles["bounded"] = Role(("local",), requires=frozenset({"token_budget"}))
        plan = Plan("denied", "v1", output_tokens=4, reserve=9, spend_unit="tokens")
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            with self.assertRaisesRegex(Failure, "capability_unavailable"):
                service.open("install", "bounded", plan)

        def certify(payload):
            body = json.loads(payload)
            request = json.loads(body["messages"][0]["content"])
            self.assertEqual((body["model"], body["options"], body["format"]),
                             ("fixture:local", {"num_predict": 4}, "json"))
            self.assertEqual(request["spend_unit"], "tokens")
            if request["response_template"]["task_id"] == "unavailable":
                return None
            (self.fixture / "certified-request").write_bytes(payload)
            # This synthetic peer uses six input tokens including its template overhead.
            return 6

        config.connections["local"] = replace(config.connections["local"], token_input_ceiling=certify)
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            for task, reason in (("denied", "token_budget_exceeded"), ("unavailable", "token_bound_unavailable")):
                a = service.open("install", "bounded", replace(plan, task=task))
                service.submit(a, "first")
                self.await_command(service, a, "first", "failed")
                self.assertEqual(self.events(service, a, "turn_finished")[0]["data"]["reason"], reason)
                self.assertEqual(engine.status(task)[0]["spent"], 0)
            self.assertFalse((self.fixture / "http-requests").exists())
            self.assertFalse((self.fixture / "http-tags").exists())
            a = service.open("install", "bounded", replace(plan, task="allowed", reserve=10))
            service.submit(a, "first")
            self.await_command(service, a, "first", "responded")
            self.assertEqual(engine.status("allowed")[0]["spent"], 10)
            self.assertEqual((self.fixture / "http-requests").read_text().splitlines(), ["/api/chat"])

    def test_sse_refusal_unsupported_empty_and_cut_never_verify(self):
        adapter = ExampleAdapter()
        engine, store = self.engine(adapter)
        with Service(self.journal, self.installations, engines={"install": engine}) as service:
            for goal, status in (("refused", "failed"), ("empty", "failed"),
                                 ("unsupported", "delivery_unknown"), ("cut", "delivery_unknown")):
                with self.subTest(goal=goal):
                    adapter.goal = goal
                    a = service.open("install", "chat", Plan(goal, "v1", route="compatible",
                                                             reserve=20, spend_unit="tokens"))
                    service.submit(a, "one")
                    self.await_command(service, a, "one", status)
                    self.assertFalse(self.events(service, a, "answer"))
                    self.assertFalse(self.events(service, a, "factory_verification"))
                    self.assertNotIn("Private refusal text", json.dumps(service.events(a.session)))
                    if status == "delivery_unknown":
                        entry = store.attempts(goal)[0]
                        self.assertIsNone(entry["spent"])
                        self.assertNotIn("response", entry)
                        if goal == "cut":
                            self.assertEqual(self.events(service, a, "usage")[0]["data"]["tokens_status"], "partial")
                    else:
                        self.assertEqual(engine.status(goal)[0]["spent"], 12)
            self.assertEqual(adapter.checks, 0)
