from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json
import select
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from apps.factory_sessions.agents import Agent
from apps.factory_sessions.protocols import Chat, Failure
from apps.factory_sessions.service import Address, Installation, Plan, Role, Route, Service


PEER = Path(__file__).with_name("peer.py").resolve()


class Harness(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.journal = self.root / "sessions.sqlite3"
        self.installations = {}
        self.fixture = self.root / "fixture"
        self.fixture.mkdir()

    @contextmanager
    def peer(self, kind, *args):
        with subprocess.Popen([sys.executable, "-IB", str(PEER), kind, *args], cwd=self.fixture, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"HOME": str(self.fixture), "TMPDIR": str(self.fixture), "PATH": "",
                                   "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                                   "NO_PROXY": ""}) as child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=2)

    def http(self):
        proc = self.enterContext(self.peer("http"))
        self.assertTrue(select.select([proc.stdout], [], [], 5)[0], "fixture did not report readiness")
        port = proc.stdout.readline().decode().strip()
        self.assertTrue(port.isdecimal(), "fixture exited before listening")
        return "http://127.0.0.1:" + port

    def install(self, url=None, *, agent=None, name="install"):
        if url:
            connections = {"local": Chat("ollama", url, timeout=8, offline_ollama=True),
                           "compatible": Chat("openai", url + "/v1", timeout=8)}
            routes = {"local": Route("local", "fixture:local"),
                      "compatible": Route("compatible", "fixture-api"),
                      "alternate": Route("compatible", "another-api"),
                      "remote": Route("local", "fixture:remote"),
                      "cloud": Route("local", "fixture:cloud")}
            roles = {"chat": Role(tuple(routes)), "alternate": Role(("alternate",), "alternate")}
            default = "local"
        else:
            model = "fixture-" + agent
            connections = {agent: Agent(agent, self.fixture, lambda cwd: self.peer(agent), timeout=8,
                                        model_provider="fixture-provider" if agent == "codex" else None)}
            routes = {agent: Route(agent, model, "high" if agent == "codex" else "low")}
            default = agent
            roles = {"chat": Role((agent,))}
        self.installations[name] = Installation(connections, routes, default, roles)

    def wait(self, predicate, *, timeout=5):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            result = predicate()
            if result:
                return result
            time.sleep(0.01)
        self.fail("expected event did not arrive")

    def events(self, service, address, kind):
        return [event for event in service.events(address.session, limit=1000) if event["type"] == kind]

    def await_command(self, service, address, command, status):
        return self.wait(lambda: service.command(address.session, command)["status"] == status)

    def address(self, service, original):
        state = service.state(original.session)
        return Address(*(state[k] for k in ("session", "generation", "plan_version", "turn")))


class Sessions(Harness):
    def test_two_tasks_addressing_queue_switch_and_replay(self):
        self.install(self.http())
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("task-a", "p1", "context-a"))
            b = service.open("install", "chat", Plan("task-b", "p1", "context-b"))
            with ThreadPoolExecutor(max_workers=3) as callers:
                duplicate = [callers.submit(service.submit, a, "one", "hold-a") for _ in range(2)]
                second = callers.submit(service.submit, b, "one", "hold-b", route="local")
                first, replay = [item.result(timeout=5) for item in duplicate]
                second.result(timeout=5)
            self.assertEqual(first["turn"], replay["turn"])
            self.await_command(service, a, "one", "delivered")
            self.await_command(service, b, "one", "delivered")
            active = self.address(service, a)
            self.assertEqual(active.turn, first["turn"])
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.submit(a, "stale", "rejected")
            with self.assertRaisesRegex(Failure, "turn_active"):
                service.switch(active, Plan("task-c", "p2"))
            with self.assertRaisesRegex(Failure, "control_unavailable"):
                service.interrupt(active, "interrupt")
            queued = service.submit(active, "next", "second", route="compatible")
            self.assertEqual(queued["status"], "queued")
            self.assertEqual(service.submit(active, "next", "second", route="compatible"), queued)
            with self.assertRaisesRegex(Failure, "command_conflict"):
                service.submit(active, "next", "different")
            (self.fixture / "hold-a").touch()
            (self.fixture / "hold-b").touch()
            self.await_command(service, a, "next", "responded")
            self.await_command(service, b, "one", "responded")
            self.assertEqual([event["data"]["text"] for event in self.events(service, a, "answer")],
                             ["context-a|hold-a", "context-a|second"])
            self.assertEqual([event["data"]["text"] for event in self.events(service, b, "answer")],
                             ["context-b|hold-b"])
            self.assertEqual(service.submit(a, "one", "hold-a")["status"], "responded")
            c = service.switch(self.address(service, a), Plan("task-c", "p2", "new-only"))
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.submit(a, "old", "stale after switch")
            service.submit(c, "fresh", "new")
            self.await_command(service, c, "fresh", "responded")
            row = self.events(service, c, "answer")[-1]
            self.assertEqual((row["task"], row["generation"], row["data"]["text"]), ("task-c", 2, "new-only|new"))
            self.assertEqual(len((self.fixture / "http-requests").read_text().splitlines()), 4)
            self.assertEqual(len(service.session_states("install")), 2)

    def test_report_actual_model_usage_and_plain_text(self):
        self.install(self.http())
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "alternate", Plan("task-a", "p1", "<script>"))
            service.submit(a, "one", "text")
            self.await_command(service, a, "one", "responded")
            self.assertEqual(self.events(service, a, "turn_started")[0]["data"]["model"], "another-api")
            self.assertEqual(self.events(service, a, "confirmed")[0]["data"], {"model": "another-api"})
            self.assertEqual(self.events(service, a, "usage")[0]["data"], {
                "input_tokens": 9, "output_tokens": 3, "cached_input_tokens": 2,
                "tokens_status": "confirmed", "handoffs": 1})
            self.assertIn("<script>|text", json.dumps(service.events(a.session)))
            self.assertNotIn("private reasoning", json.dumps(service.events(a.session)))
            self.assertNotIn("127.0.0.1", json.dumps(service.catalog("install")))

    def test_protocol_failure_is_not_response_or_confirmed_cancel(self):
        self.install(self.http())
        with Service(self.journal, self.installations) as service:
            for index, mode, route, expected in (
                (1, "cut", "local", "delivery_unknown"), (2, "bad-json", "local", "delivery_unknown"),
                (3, "wrong-model", "local", "delivery_unknown"), (4, "cut", "compatible", "delivery_unknown"),
                (5, "", "remote", "failed"), (6, "", "cloud", "failed"),
                (7, "unknown-usage", "local", "responded"), (8, "wrong-id", "compatible", "delivery_unknown"),
                (9, "redirect", "compatible", "delivery_unknown"),
            ):
                with self.subTest(mode=mode, route=route):
                    a = service.open("install", "chat", Plan("task", f"v{index}", route=route))
                    service.submit(a, "one", mode)
                    self.await_command(service, a, "one", expected)
                    self.assertEqual(len(self.events(service, a, "answer")), int(expected == "responded"))
                    sample = self.events(service, a, "usage")[0]["data"]
                    if mode == "cut" and route == "compatible":
                        self.assertEqual(sample, {"tokens_status": "partial", "input_tokens": 9,
                                                  "output_tokens": 3, "cached_input_tokens": 2, "handoffs": 1})
                    else:
                        self.assertEqual(sample["tokens_status"], "not_dispatched" if expected == "failed"
                                         else "unknown")
            self.assertEqual(len((self.fixture / "http-requests").read_text().splitlines()), 7)

    def test_route_policy_and_no_context_from_other_installation(self):
        url = self.http()
        self.install(url)
        self.install(url, name="other")
        conf = self.installations["install"]
        conf.roles["strict"] = Role(("local",), requires=frozenset(
            {"isolation", "restricted_rights", "structured_output", "handoff_budget"}))
        with Service(self.journal, self.installations) as service:
            with self.assertRaisesRegex(Failure, "capability_unavailable"):
                service.open("install", "strict", Plan("task", "v1"))
            a = service.open("install", "alternate", Plan("task", "v1", "installation-a"))
            b = service.open("other", "chat", Plan("task", "v1", "installation-b"))
            with self.assertRaisesRegex(Failure, "route_denied"):
                service.submit(a, "one", "wrong route", route="local")
            service.submit(b, "two", "fresh")
            self.await_command(service, b, "two", "responded")
            self.assertEqual(self.events(service, b, "answer")[0]["data"]["text"], "installation-b|fresh")
            self.assertNotIn("installation-a", json.dumps(service.events(b.session)))

    def test_restart_replays_events_without_reattaching_context(self):
        self.install(self.http())
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("task", "v1", "scoped"))
            with self.assertRaisesRegex(Failure, "journal_in_use"):
                Service(self.journal, self.installations)
            service.submit(a, "one", "text")
            self.await_command(service, a, "one", "responded")
            history = service.events(a.session)
        with Service(self.journal, self.installations) as service:
            self.assertEqual(service.state(a.session)["status"], "detached")
            self.assertEqual(service.events(a.session, limit=len(history)), history)
            self.assertEqual([row["type"] for row in service.events(a.session, after=history[-1]["seq"])],
                             ["session_detached"])
            self.assertEqual(service.submit(a, "one", "text")["status"], "responded")
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.submit(a, "two", "no reattachment")

    def test_recover_crash_discards_queue_and_records_unknown_delivery(self):
        url = self.http()
        self.install(url)
        with self.peer("crash-service", url, str(self.journal)) as child:
            session = child.stdout.readline().decode().strip()
            self.assertEqual(child.wait(timeout=8), 0)
        with Service(self.journal, self.installations) as service:
            self.assertEqual(service.command(session, "running")["status"], "delivery_unknown")
            self.assertEqual(service.command(session, "queued")["status"], "discarded")
            self.assertEqual(service.state(session)["status"], "detached")
            events = service.events(session)
            self.assertEqual([row["data"]["status"] for row in events if row["type"] == "turn_finished"],
                             ["delivery_unknown"])
            self.assertEqual(len((self.fixture / "http-requests").read_text().splitlines()), 1)
            self.assertFalse(any(row["type"] == "answer" for row in events))
        (self.fixture / "hold-crash").touch()

    def test_revoke_discards_queue_and_late_response(self):
        self.install(self.http())
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("old-task", "v1", "old"))
            service.submit(a, "old", "hold-revoke")
            self.await_command(service, a, "old", "delivered")
            active = self.address(service, a)
            service.submit(active, "queued", "must not run")
            service.revoke(active)
            new = service.open("install", "chat", Plan("new-task", "v2", "new"))
            service.submit(new, "new", "target")
            self.await_command(service, new, "new", "responded")
            (self.fixture / "hold-revoke").touch()
            self.await_command(service, a, "old", "discarded")
            self.assertEqual(service.command(a.session, "queued")["status"], "discarded")
            self.assertFalse(self.events(service, a, "answer"))
            self.assertEqual(self.events(service, new, "answer")[0]["data"]["text"], "new|target")
            self.assertEqual(len((self.fixture / "http-requests").read_text().splitlines()), 2)

    def test_one_offline_inventory_for_multiple_authorized_turns(self):
        self.install(self.http())
        config = self.installations["install"]
        local = config.connections["local"]
        snapshot = local.inventory()
        with self.assertRaisesRegex(ValueError, "approved Ollama connection"):
            Service(self.journal, self.installations, inventories={("install", "compatible"): snapshot})
        with Service(self.journal, self.installations, inventories={("install", "local"): snapshot}) as service:
            a = service.open("install", "chat", Plan("a", "v1"))
            b = service.open("install", "chat", Plan("b", "v1"))
            for address in (a, b):
                service.submit(address, "local", "approved")
                self.await_command(service, address, "local", "responded")
            for model in ("remote", "cloud"):
                service.submit(a, model, "denied", route=model)
                self.await_command(service, a, model, "failed")
            self.assertEqual((self.fixture / "http-tags").read_text().splitlines(), ["GET"])
            self.assertEqual((self.fixture / "http-requests").read_text().splitlines(), ["/api/chat"] * 2)

    def test_unsent_steer_cannot_cross_revocation_or_plan_change(self):
        self.install(agent="codex")
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("old", "v1"))
            service.submit(a, "main", "revoke-before-id")
            self.wait((self.fixture / "start-pending").exists)
            active = self.address(service, a)
            service.submit(active, "steer", "follow-up", within_turn="steer")
            with self.assertRaisesRegex(Failure, "turn_active"):
                service.switch(active, Plan("new", "v2"))
            with self.assertRaisesRegex(Failure, "turn_active"):
                service.close(active)
            service.revoke(active)
            (self.fixture / "release-start").touch()
            self.await_command(service, a, "main", "interrupted")
            self.assertFalse((self.fixture / "unexpected-steer").exists())
            history = [event["data"]["status"] for event in self.events(service, a, "command")
                       if event["data"]["id"] == "steer"]
            self.assertEqual(history, ["queued", "discarded"])
            service.close(a)
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.submit(active, "late", "follow-up", within_turn="steer")
            b = service.open("install", "chat", Plan("old", "v1"))
            current = service.switch(b, Plan("new", "v2"))
            with self.assertRaisesRegex(Failure, "stale_address"):
                service.submit(b, "old-binding", "follow-up", within_turn="steer")
            self.assertEqual(current.generation, 2)

    def test_revocation_preserves_prior_steer_delivery(self):
        self.install(agent="codex")
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("old", "v1"))
            service.submit(a, "main", "revoke-after-steer")
            self.await_command(service, a, "main", "accepted")
            active = self.address(service, a)
            service.submit(active, "steer", "follow-up", within_turn="steer")
            self.await_command(service, a, "steer", "accepted")
            service.revoke(active)
            self.await_command(service, a, "main", "interrupted")
            history = [event["data"]["status"] for event in self.events(service, a, "command")
                       if event["data"]["id"] == "steer"]
            self.assertEqual(history, ["queued", "dispatched", "delivered", "accepted"])

    def test_acp_rechecks_all_selected_options_and_invalidates_drift(self):
        self.install(agent="acp")
        with Service(self.journal, self.installations) as service:
            for name, reason in (("acp-pre-drift", "route_not_confirmed"),
                                 ("acp-missing-snapshot", "route_not_advertised")):
                with self.subTest(name=name):
                    flag = self.fixture / name
                    flag.touch()
                    a = service.open("install", "chat", Plan("t", "v1"))
                    service.submit(a, "one", "no prompt")
                    self.await_command(service, a, "one", "failed")
                    self.assertEqual(self.events(service, a, "turn_finished")[0]["data"]["reason"], reason)
                    self.assertFalse(self.events(service, a, "confirmed"))
                    self.assertFalse((self.fixture / "acp-prompt-received").exists())
                    flag.unlink()
            b = service.open("install", "chat", Plan("t", "v1"))
            service.submit(b, "two", "drift")
            self.await_command(service, b, "two", "delivery_unknown")
            self.assertTrue(self.events(service, b, "route_invalidated"))
            self.assertFalse(self.events(service, b, "answer"))

    def test_acp_mode_notifications_do_not_replace_config_snapshots(self):
        self.install(agent="acp")
        with Service(self.journal, self.installations) as service:
            for order in ("mode-first", "config-first"):
                for phase, states in (
                    ("before", ("stable", "model-drift", "missing")),
                    ("during", ("stable", "model-drift", "thought-drift", "missing", "foreign",
                                "mode-only", "wrong-reply")),
                ):
                    for state in states:
                        with self.subTest(order=order, phase=phase, state=state):
                            invalid = state in ("model-drift", "thought-drift", "missing")
                            flag = self.fixture / "acp-pre-batch"
                            received = self.fixture / "acp-prompt-received"
                            received.unlink(missing_ok=True)
                            if phase == "before":
                                flag.write_text(f"{order}:{state}")
                            address = service.open("install", "chat", Plan("t", "v1"))
                            message = "normal" if phase == "before" else f"batch:{order}:{state}"
                            service.submit(address, "one", message)
                            try:
                                before_prompt = phase == "before" and invalid
                                status = "failed" if before_prompt else (
                                    "delivery_unknown" if invalid or state == "wrong-reply" else "responded")
                                self.wait(lambda: self.events(service, address, "turn_finished"))
                                self.assertEqual(service.command(address.session, "one")["status"], status)
                                self.assertEqual(received.exists(), not before_prompt)
                                confirmed = self.events(service, address, "confirmed")
                                self.assertEqual(len(confirmed), int(not before_prompt))
                                if confirmed:
                                    self.assertEqual((confirmed[0]["data"]["model"],
                                                      confirmed[0]["data"]["reasoning"]), ("fixture-acp", "low"))
                                answer = self.events(service, address, "answer")
                                self.assertEqual([event["data"]["text"] for event in answer],
                                                 ["ACP reply"] if status == "responded" else [])
                                invalidations = self.events(service, address, "route_invalidated")
                                self.assertEqual(len(invalidations), int(phase == "during" and invalid))
                                finished = self.events(service, address, "turn_finished")[0]["data"]
                                reason = {"missing": "route_not_advertised", "model-drift": "route_not_confirmed",
                                          "thought-drift": "route_not_confirmed", "wrong-reply": "stream_lost"}
                                self.assertEqual(finished["reason"], reason.get(state))
                            finally:
                                flag.unlink(missing_ok=True)

    def test_codex_counters_survive_disconnect_as_partial(self):
        self.install(agent="codex")
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("t", "v1"))
            service.submit(a, "one", "lost-after-usage")
            self.await_command(service, a, "one", "delivery_unknown")
            self.assertEqual(self.events(service, a, "usage")[0]["data"], {
                "tokens_status": "partial", "input_tokens": 7, "output_tokens": 3,
                "cached_input_tokens": 2, "handoffs": 1})
            self.assertFalse(self.events(service, a, "answer"))

    def test_codex_steer_and_pinned_terminal(self):
        self.install(agent="codex")
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("task", "v1"))
            service.submit(a, "one", "steer")
            self.await_command(service, a, "one", "accepted")
            active = self.address(service, a)
            service.submit(active, "follow", "follow-up", within_turn="steer")
            self.await_command(service, a, "one", "responded")
            self.assertEqual(service.command(a.session, "follow")["status"], "accepted")
            self.assertEqual(self.events(service, a, "answer")[0]["data"]["text"], "first steered")
            self.assertEqual(self.events(service, a, "usage")[0]["data"]["cached_input_tokens"], 2)
            self.assertEqual(self.events(service, a, "confirmed")[0]["data"]["reasoning_advertised"], "high")
            public = json.dumps(service.events(a.session))
            for hidden in ("wrong-thread", "wrong-turn", "private reasoning", "private command"):
                self.assertNotIn(hidden, public)

    def test_codex_interrupt_ack_is_not_terminal(self):
        self.install(agent="codex")
        with Service(self.journal, self.installations) as service:
            for mode, result, control in (("interrupt", "interrupted", "interrupted"),
                                          ("lost-after-interrupt", "delivery_unknown", "delivery_unknown"),
                                          ("interrupt-ineffective", "responded", "ineffective")):
                with self.subTest(mode=mode):
                    a = service.open("install", "chat", Plan("task", "v1"))
                    service.submit(a, "one", mode)
                    self.await_command(service, a, "one", "accepted")
                    service.interrupt(self.address(service, a), "stop")
                    if mode == "interrupt":
                        self.await_command(service, a, "stop", "accepted")
                        self.assertFalse(self.events(service, a, "turn_finished"))
                        (self.fixture / "codex-terminal").touch()
                    self.await_command(service, a, "one", result)
                    self.assertEqual(service.command(a.session, "stop")["status"], control)

    def test_codex_lost_last_delta_and_unadvertised_route(self):
        self.install(agent="codex")
        config = self.installations["install"]
        config.routes["other"] = Route("codex", "fixture-codex", "nonexistent")
        config.roles["chat"] = replace(config.roles["chat"], routes=("codex", "other"))
        with Service(self.journal, self.installations) as service:
            a = service.open("install", "chat", Plan("task", "v1"))
            service.submit(a, "one", "lost-after-delta")
            self.await_command(service, a, "one", "delivery_unknown")
            self.assertTrue(self.events(service, a, "text"))
            self.assertFalse(self.events(service, a, "answer"))
            service.submit(a, "two", "refuse", route="other")
            self.await_command(service, a, "two", "failed")
            self.assertEqual(self.events(service, a, "turn_finished")[-1]["data"]["reason"],
                             "reasoning_unavailable")

    def test_acp_capabilities_permission_and_exact_cancel(self):
        self.install(agent="acp")
        with Service(self.journal, self.installations) as service:
            for mode, result, control in (("cancel", "interrupted", "interrupted"),
                                          ("cancel-lost", "delivery_unknown", "delivery_unknown"),
                                          ("cancel-ignored", "responded", "ineffective")):
                with self.subTest(mode=mode):
                    a = service.open("install", "chat", Plan("task", "v1"))
                    service.submit(a, "one", mode)
                    self.wait(lambda: self.events(service, a, "text"))
                    active = self.address(service, a)
                    with self.assertRaisesRegex(Failure, "control_unavailable"):
                        service.submit(active, "steer", "direct", within_turn="steer")
                    service.interrupt(active, "stop")
                    self.await_command(service, a, "one", result)
                    self.assertEqual(service.command(a.session, "stop")["status"], control)
                    self.assertEqual(self.events(service, a, "confirmed")[0]["data"]["reasoning"], "low")
                    actions = self.events(service, a, "provider_action")
                    self.assertIn({"kind": "permission_request", "state": "denied"},
                                  [event["data"] for event in actions])
                    public = json.dumps(service.events(a.session))
                    for hidden in ("wrong-session", "private reasoning", "private title", "never-read"):
                        self.assertNotIn(hidden, public)


if __name__ == "__main__":
    unittest.main()
