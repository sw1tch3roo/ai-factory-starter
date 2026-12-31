import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch

from factory_engine import starter as factory


SOURCE = Path(__file__).resolve().parents[1]
TASK = "route-return"
DATA = "product/data/routes.json"
ROUTING_CONTROL = {"routes": {"billing": "billing"}, "fallback": "general", "unknown_queue": "general"}


class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="factory-test-")
        self.addCleanup(self.scratch.cleanup)
        self.sandbox = Path(self.scratch.name)
        self.root = self.copy_template("starter")

    def copy_template(self, name):
        root = self.sandbox / name
        root.mkdir()
        for file in (".gitignore", "README.md", "AGENTS.md", "tests/test_factory.py",
                     "docs/lessons.md"):
            if (SOURCE / file).is_file():
                (root / file).parent.mkdir(exist_ok=True)
                shutil.copyfile(SOURCE / file, root / file)
        shutil.copytree(SOURCE / "seed", root / "seed", ignore=shutil.ignore_patterns("__pycache__"))
        return root

    def cli(self, *args, root=None, error=None, verdict=None):
        root = self.root if root is None else root
        result = subprocess.run(
            [sys.executable, "-IB", str(SOURCE / "factory.py"), "--root", str(root), *args],
            cwd=root, env={"TMPDIR": str(self.sandbox), "HOME": str(self.sandbox)}, capture_output=True,
            text=True, timeout=15,
        )
        self.assertEqual(result.returncode, int(error is not None or verdict is not None),
                         result.stderr or result.stdout)
        if error:
            value = json.loads(result.stderr)
            self.assertEqual(value["error"], error)
        else:
            value = json.loads(result.stdout)
            if verdict:
                self.assertEqual(value["verdict"], verdict)
        return value

    def override(self):
        shutil.copytree(self.root / "seed/product", self.root / "product")

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value) + "\n", encoding="utf-8")

    def change_json(self, name, **values):
        path = self.root / name
        self.write_json(path, json.loads(path.read_bytes()) | values)

    def response(self, request, replacements=None):
        if replacements is None:
            replacements = json.loads((self.root / "seed/product/demo.json").read_bytes())["replacements"]
        return {key: request[key] for key in ("schema", "task_id", "revision", "request_id")} | {
            "replacements": replacements,
        }

    def send(self, response, spent="1", **expected):
        path = self.sandbox / "response.json"
        self.write_json(path, response)
        args = () if spent is None else ("--spent", spent)
        return self.cli("submit", str(path), *args, **expected)

    def test_demo_diff_control_and_review(self):
        before = (self.root / "seed" / DATA).read_bytes()
        first = self.cli("demo")
        self.assertEqual(first, self.cli("demo"))
        self.assertEqual(first["source"], "deterministic_demo")
        self.assertEqual(first["spent"], 0)
        self.assertEqual(first["spend_unit"], "handoffs")
        self.assertEqual([check["observed"] for check in first["checks"]],
                         ["general", ROUTING_CONTROL, "returns", ROUTING_CONTROL])
        self.assertEqual(first["verdict"], "ready_for_review")
        self.assertIn('+  "return": "returns",', first["diff"])
        self.assertEqual(sum(line.startswith("+ ") for line in first["diff"].splitlines()), 1)
        packet = first["packet_hash"]
        self.cli("review", TASK, "--approve", "0" * 64, error="review_hash")
        reviewed = self.cli("review", TASK, "--approve", packet)
        self.assertEqual(reviewed["decision"], {"value": "approved", "packet_hash": packet})
        self.assertEqual(self.cli("review", TASK, "--approve", packet), reviewed)
        self.cli("review", TASK, "--reject", packet, error="already_decided")
        self.assertEqual((self.root / "seed" / DATA).read_bytes(), before)
        self.assertEqual(self.cli("status", TASK)["tasks"][TASK]["status"], "approved")

    def test_changed_demo_fixture_uses_new_revision_and_verdict(self):
        self.override()
        first = self.cli("demo")
        routes = {"return": "returns", "billing": "general", "default": "general"}
        self.change_json("product/demo.json", replacements={DATA: json.dumps(routes)})
        self.cli("review", TASK, "--approve", first["packet_hash"], error="review_mismatch")
        failed = self.cli("demo", verdict="verification_failed")
        self.assertNotEqual(failed["revision"], first["revision"])
        self.assertEqual(failed["stage"], "candidate_control")
        self.assertEqual(self.cli("demo", verdict="verification_failed"), failed)
        self.assertEqual(len(self.cli("status", TASK)["tasks"][TASK]["attempts"]), 2)
        fresh = self.copy_template("fresh")
        shutil.copytree(self.root / "product", fresh / "product")
        cold = self.cli("demo", root=fresh, verdict="verification_failed")
        self.assertEqual(cold["checks"], failed["checks"])

    def test_invalid_demo_fixture_does_not_open_request(self):
        self.override()
        self.change_json("product/demo.json", replacements=[])
        self.cli("demo", error="invalid_demo")
        self.change_json("product/demo.json", replacements={"product/verify.py": "malicious"})
        self.cli("demo", error="write_scope")
        task = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(task["status"], "unrequested")
        self.assertEqual(task["attempts"], [])
        self.assertEqual(self.cli("request", TASK)["limits"]["attempt"], 1)

    def test_interrupted_demo_can_only_be_finished_by_demo(self):
        with factory.locked_state(self.root) as directory:
            request = factory.issue(directory, factory.demo_snapshot(self.root), "deterministic_demo")
        journal = self.root / ".factory" / f"{TASK}.json"
        for phase in ("awaiting_response", "received"):
            self.assertEqual(self.cli("status", TASK)["tasks"][TASK]["status"], phase)
            before = journal.read_bytes()
            self.send(self.response(request), "12", error="submit_source")
            self.send(self.response(request, {}), "12", error="submit_source")
            self.send(self.response(request, {}), None, error="submit_source")
            self.assertEqual(journal.read_bytes(), before)
            self.assertEqual(list((self.root / ".factory").glob("packet-*.json")), [])
            if phase == "awaiting_response":
                with factory.locked_state(self.root) as directory, patch.object(
                    factory, "verify", side_effect=KeyboardInterrupt
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        factory.demo(self.root, directory)
        result = self.cli("demo")
        self.assertEqual(result["request_id"], request["request_id"])
        self.assertEqual(result["source"], "deterministic_demo")
        self.assertEqual(result["spent"], 0)
        state = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(len(state["attempts"]), 1)
        self.assertEqual([run["status"] for run in state["attempts"][0]["runs"]],
                         ["running", "ready_for_review"])

    def test_demo_replaces_its_stale_open_request(self):
        self.override()
        with factory.locked_state(self.root) as directory:
            old = factory.issue(directory, factory.demo_snapshot(self.root), "deterministic_demo")
        fixture = self.root / "product/demo.json"
        fixture.write_bytes(fixture.read_bytes() + b"\n")
        self.assertEqual(self.cli("status", TASK)["tasks"][TASK]["status"], "stale")
        result = self.cli("demo")
        self.assertNotEqual(result["request_id"], old["request_id"])
        self.assertNotEqual(result["revision"], old["revision"])
        attempts = self.cli("status", TASK)["tasks"][TASK]["attempts"]
        self.assertEqual([attempt["status"] for attempt in attempts], ["stale", "ready_for_review"])
        self.assertEqual([attempt["spent"] for attempt in attempts], [0, 0])
        self.assertEqual(attempts[0]["runs"], [])

    def test_demo_does_not_replace_external_request_with_unknown_spend(self):
        request = self.cli("request", TASK)
        self.send(self.response(request), None, error="usage_unknown")
        journal = self.root / ".factory" / f"{TASK}.json"
        before = journal.read_bytes()
        self.cli("demo", error="stale_request")
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual(self.cli("request", TASK), request)

    def test_external_handoff_unknown_spend_and_replay(self):
        request = self.cli("request", TASK)
        self.assertEqual(request, self.cli("request", TASK))
        self.assertEqual(set(request["context"]), {DATA})
        self.assertEqual(set(request), {"schema", "request_id", "task_id", "revision", "mission",
                                        "goal", "format", "writable", "context", "limits",
                                        "response_template", "response_instructions"})
        self.assertEqual(request["response_template"], self.response(request, {}))
        self.assertIn("full new file contents as strings", request["response_instructions"])
        self.assertIn("value types", request["response_instructions"])
        self.assertIn("Topics and queue names must stay strings.", request["goal"])
        self.assertEqual(request["limits"]["spend_unit"], "handoffs")
        response = self.response(request)
        self.send(response, None, error="usage_unknown")
        task = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(task["status"], "awaiting_response")
        self.assertIsNone(task["attempts"][0]["spent"])
        self.assertIn("usage_unknown", task["reason"])
        self.assertEqual(request, self.cli("request", TASK))
        self.send(self.response(request, {}), "12", error="replay_mismatch")
        packet = self.send(response, "12")
        self.assertEqual(packet["source"], "external")
        self.assertEqual(packet["spent"], 12)
        self.assertEqual(packet["spend_unit"], "handoffs")
        self.send(response, "12", error="duplicate_response")
        self.cli("request", TASK, error="already_verified")

    def test_spend_unit_is_fixed_before_request_and_never_converted(self):
        self.override()
        config_path = self.root / "product/factory.json"
        limits = json.loads(config_path.read_bytes())["limits"]
        self.change_json("product/factory.json", limits=limits | {"spend_unit": "tokens"})
        self.assertEqual(self.cli("doctor")["spend_unit"], "tokens")
        request = self.cli("request", TASK)
        self.assertEqual(request["limits"]["spend_unit"], "tokens")
        response = self.response(request)
        self.send(response, None, error="usage_unknown")
        self.change_json("product/factory.json", limits=limits)
        stale = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(stale["status"], "stale")
        self.assertNotEqual(stale["revision"], request["revision"])
        self.assertEqual(stale["attempts"][0]["spend_unit"], "tokens")
        self.assertIsNone(stale["attempts"][0]["spent"])
        self.cli("request", TASK, error="spend_unit_changed")
        packet = self.send(response, "12", verdict="stale")
        self.assertEqual((packet["spent"], packet["spend_unit"]), (12, "tokens"))
        self.assertEqual(packet["checks"], [])
        self.cli("request", TASK, error="spend_unit_changed")
        self.change_json("product/factory.json", limits=limits | {"spend_unit": "tokens"})
        followup = self.cli("request", TASK)
        self.assertEqual(followup["limits"]["remaining_spend"], 88)
        self.assertEqual(followup["limits"]["spend_unit"], "tokens")

    def test_absent_denied_unknown_and_empty_queue(self):
        self.override()
        self.assertEqual(self.cli("status")["tasks"][TASK]["status"], "unrequested")
        self.cli("request", "absent", error="no_work")
        self.assertEqual(self.cli("status", "absent")["tasks"]["absent"]["status"], "no_work")
        for admission, code in (("deny", "admission_deny"), ("pending", "admission_unknown")):
            self.change_json(f"product/tasks/{TASK}.json", admission=admission)
            self.cli("request", TASK, error=code)
            self.assertEqual(self.cli("status")["tasks"][TASK]["status"], code)
        self.change_json("product/factory.json", tasks=[])
        self.assertEqual(self.cli("status")["tasks"], {})
        self.cli("request", TASK, error="no_work")

    def test_stale_and_foreign_proposals(self):
        self.override()
        request = self.cli("request", TASK)
        response = self.response(request)
        other = self.copy_template("other")
        other_request = self.cli("request", TASK, root=other)
        self.send(self.response(other_request), error="foreign_response")
        self.send(response | {"revision": "0" * 64}, error="foreign_response")
        path = self.root / DATA
        path.write_bytes(path.read_bytes() + b"\n")
        self.cli("request", TASK, error="stale_request")
        packet = self.send(response, "9", verdict="stale")
        self.assertEqual(packet["checks"], [])
        followup = self.cli("request", TASK)
        self.assertNotEqual(request["revision"], followup["revision"])
        self.assertEqual(followup["limits"]["remaining_spend"], 91)
        self.send(response, "9", error="foreign_response")

    def test_review_rechecks_unavailable_observation_with_unchanged_inputs(self):
        self.override()
        marker = self.sandbox / "probe-available"
        marker.touch()
        checker = self.root / "product/verify.py"
        guard = f"from pathlib import Path\nif not Path({str(marker)!r}).exists():\n    raise SystemExit(9)\n"
        checker.write_text(guard + checker.read_text())
        packet = self.cli("demo")
        marker.unlink()
        status = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(status["verification_freshness"], "historical")
        self.assertEqual(status["revision"], packet["revision"])
        self.cli("review", TASK, "--approve", packet["packet_hash"], error="review_mismatch")
        marker.touch()
        reviewed = self.cli("review", TASK, "--approve", packet["packet_hash"])
        self.assertEqual(reviewed["packet_hash"], packet["packet_hash"])
        self.assertEqual(reviewed["decision"]["value"], "approved")

    def test_review_fails_after_base_change(self):
        self.override()
        first = self.cli("demo")
        self.change_json(DATA, extra="general")
        self.cli("review", TASK, "--approve", first["packet_hash"], error="review_mismatch")

    def test_write_scope_formats_and_attempt_limit(self):
        for name, text in (("product/data/../data/routes.json", "{}"),
                           ("product/data/extra.json", "{}"), (DATA, '{"x":1,"x":2}')):
            handoff = self.cli("request", TASK)
            packet = self.send(self.response(handoff, {name: text}), verdict="invalid_proposal")
            self.assertEqual(packet["checks"], [])
            self.assertEqual(packet["diff"], "")
        self.cli("request", TASK, error="attempts_exhausted")

    def test_agent_cannot_define_a_check_and_input_json_is_strict(self):
        handoff = self.cli("request", TASK)
        response = self.response(handoff)
        self.send(response | {"checks": ["pass"]}, error="invalid_fields")
        path = self.sandbox / "bad-response.json"
        path.write_text('{"schema":1,"schema":1}', encoding="utf-8")
        self.cli("submit", str(path), "--spent", "0", error="invalid_json")
        self.assertEqual(self.cli("request", TASK), handoff)

    def test_linked_context_and_response_are_refused(self):
        self.override()
        response = self.response(self.cli("request", TASK))
        file = self.sandbox / "real.json"
        self.write_json(file, response)
        sym = self.sandbox / "sym.json"
        sym.symlink_to(file)
        self.cli("submit", str(sym), "--spent", "1", error="filesystem")
        hard = self.sandbox / "hard.json"
        os.link(file, hard)
        self.cli("submit", str(file), "--spent", "1", error="unsafe_file")
        (self.root / DATA).unlink()
        (self.root / DATA).symlink_to(self.root / "seed" / DATA)
        self.cli("doctor", error="project_file")
        target = self.sandbox / "target"
        target.mkdir()
        (self.root / "already-here").symlink_to(target, target_is_directory=True)
        self.cli("init", "already-here", error="filesystem")
        self.assertEqual(list(target.iterdir()), [])

    def test_cost_limit_and_no_change(self):
        self.send(self.response(self.cli("request", TASK), {}), "20", verdict="no_changes")
        next_request = self.cli("request", TASK)
        self.assertEqual(next_request["limits"]["remaining_spend"], 80)
        packet = self.send(self.response(next_request), "81", verdict="budget_exceeded")
        self.assertEqual(packet["checks"], [])
        self.cli("request", TASK, error="budget_exceeded")

    def test_empty_proposals_close_and_account_for_both_attempts(self):
        first = self.cli("request", TASK)
        self.send(self.response(first, {}), "1", verdict="no_changes")
        second = self.cli("request", TASK)
        self.send(self.response(second, {}), "2", verdict="duplicate_proposal")
        last = self.cli("request", TASK)
        self.assertEqual(last["limits"]["remaining_spend"], 97)

    def test_duplicate_proposal_stops_before_checks(self):
        replacements = {DATA: '{"billing":"general","return":"returns","default":"general"}'}
        first = self.response(self.cli("request", TASK), replacements)
        self.send(first, "3", verdict="verification_failed")
        second = self.response(self.cli("request", TASK), replacements)
        self.assertNotEqual(first["request_id"], second["request_id"])
        packet = self.send(second, "2", verdict="duplicate_proposal")
        self.assertEqual(packet["checks"], [])
        self.assertEqual(self.cli("request", TASK)["limits"]["remaining_spend"], 95)

    def test_status_preserves_verdict_when_configuration_breaks(self):
        self.override()
        packet = self.cli("demo")
        (self.root / "product/factory.json").write_text("{", encoding="utf-8")
        status = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(status["status"], "configuration_error")
        self.assertEqual(status["attempts"][-1]["packet"]["packet_hash"], packet["packet_hash"])

    def test_no_baseline_defect_or_control_regression(self):
        self.override()
        checks_path = f"product/checks/{TASK}.json"
        self.change_json(checks_path, defect={"input": "return", "before": "billing", "after": "returns"})
        failed = self.send(self.response(self.cli("request", TASK)), verdict="verification_failed")
        self.assertEqual(failed["stage"], "baseline_defect")
        self.change_json(checks_path, defect={"input": "return", "before": "general", "after": "returns"})
        broken_control = json.dumps({"return": "returns", "billing": "general", "default": "general"})
        failed = self.send(self.response(self.cli("request", TASK), {DATA: broken_control}),
                           verdict="verification_failed")
        self.assertEqual(failed["stage"], "candidate_control")
        self.assertEqual(failed["checks"][2]["status"], "passed")
        self.cli("review", TASK, error="not_ready")

    def test_routing_control_rejects_changed_fallback_and_route_set(self):
        correct = {"return": "returns", "billing": "billing", "default": "general"}
        cases = (
            (correct | {"default": "billing"}, ROUTING_CONTROL | {"fallback": "billing", "unknown_queue": "billing"}),
            (correct | {"extra": "general"}, ROUTING_CONTROL | {"routes": {"billing": "billing", "extra": "general"}}),
            ({"return": "returns", "default": "general"}, ROUTING_CONTROL | {"routes": {}}),
        )
        for routes, observed in cases:
            with self.subTest(routes=routes):
                response = self.response(self.cli("request", TASK), {DATA: json.dumps(routes)})
                failed = self.send(response, verdict="verification_failed")
                self.assertEqual(failed["stage"], "candidate_control")
                self.assertEqual(failed["checks"][2]["status"], "passed")
                self.assertEqual(failed["checks"][3]["expected"], ROUTING_CONTROL)
                self.assertEqual(failed["checks"][3]["observed"], observed)
                self.cli("review", TASK, error="not_ready")

    def test_routing_control_accepts_equivalent_key_order_and_formatting(self):
        replacement = '{"default": "general", "return": "returns", "billing": "billing"}\n'
        response = self.response(self.cli("request", TASK), {DATA: replacement})
        packet = self.send(response)
        self.assertEqual(packet["checks"][3]["observed"], ROUTING_CONTROL)
        self.assertEqual(self.cli("review", TASK)["packet_hash"], packet["packet_hash"])

    def test_identical_scenarios_are_configuration_errors(self):
        self.override()
        self.change_json(f"product/checks/{TASK}.json", control={"input": "return", "expected": "general"})
        self.cli("doctor", error="invalid_checks")
        self.cli("request", TASK, error="invalid_checks")

    def test_empty_outputs_exits_and_timeout_are_errors(self):
        self.override()
        self.change_json("product/factory.json",
                         limits={"attempts": 3, "spend": 10, "spend_unit": "handoffs", "timeout_seconds": 1})
        checker = self.root / "product/verify.py"
        cases = (("pass", "verifier_output"), ("raise SystemExit(9)", "verifier_exit"),
                 ("import time; time.sleep(5)", "timeout"))
        for source, expected in cases:
            checker.write_text(source, encoding="utf-8")
            packet = self.send(self.response(self.cli("request", TASK)), verdict="verification_error")
            self.assertEqual(packet["checks"][0]["reason"], expected)
            self.assertEqual(packet["stage"], "baseline_defect")

    def test_interruption_is_journaled_and_retry_is_bounded(self):
        self.override()
        response = self.response(self.cli("request", TASK))
        with factory.locked_state(self.root) as directory, patch.object(factory, "verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                factory.submit(self.root, directory, response, 1)
        state = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(state["status"], "received")
        self.assertEqual(state["attempts"][0]["runs"], [{"status": "running"}])
        self.cli("request", TASK, error="pending_verification")
        self.send(response, "2", error="replay_mismatch")
        self.send(response)
        state = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(len(state["attempts"]), 1)
        self.assertEqual([item["status"] for item in state["attempts"][0]["runs"]],
                         ["running", "ready_for_review"])

    def test_infrastructure_retry_budget(self):
        self.override()
        (self.root / "product/verify.py").write_text("print('{}')", encoding="utf-8")
        response = self.response(self.cli("request", TASK))
        self.send(response, verdict="verification_error")
        self.send(response, verdict="verification_error")
        self.send(response, error="verification_retry_limit")
        state = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual(len(state["attempts"][0]["runs"]), 2)
        self.assertEqual(state["attempts"][0]["spent"], 1)

    def test_same_replacements_can_be_checked_after_infrastructure_recovers(self):
        self.override()
        ready = self.sandbox / "ready"
        checker = self.root / "product/verify.py"
        guard = f"from pathlib import Path\nif not Path({str(ready)!r}).exists():\n    raise SystemExit(9)\n"
        checker.write_text(guard + checker.read_text(encoding="utf-8"), encoding="utf-8")
        request = self.cli("request", TASK)
        response = self.response(request)
        self.send(response, "7", verdict="verification_error")
        self.send(response, "7", verdict="verification_error")
        self.send(response, "7", error="verification_retry_limit")
        ready.touch()
        second_request = self.cli("request", TASK)
        self.assertEqual(second_request["revision"], request["revision"])
        self.assertEqual(second_request["limits"]["remaining_spend"], 93)
        self.send(self.response(second_request), "3")
        state = self.cli("status", TASK)["tasks"][TASK]
        self.assertEqual([item["spent"] for item in state["attempts"]], [7, 3])
        self.assertEqual(state["status"], "ready_for_review")

    def test_demo_starts_new_attempt_after_infrastructure_recovers(self):
        self.override()
        ready = self.sandbox / "ready"
        checker = self.root / "product/verify.py"
        guard = f"from pathlib import Path\nif not Path({str(ready)!r}).exists():\n    raise SystemExit(9)\n"
        checker.write_text(guard + checker.read_text(encoding="utf-8"), encoding="utf-8")
        first = self.cli("demo", verdict="verification_error")
        retry = self.cli("demo", verdict="verification_error")
        self.assertEqual(first["request_id"], retry["request_id"])
        ready.touch()
        packet = self.cli("demo")
        self.assertNotEqual(packet["request_id"], first["request_id"])
        self.assertEqual(packet["revision"], first["revision"])
        attempts = self.cli("status", TASK)["tasks"][TASK]["attempts"]
        self.assertEqual([attempt["spent"] for attempt in attempts], [0, 0])
        self.assertEqual([len(attempt["runs"]) for attempt in attempts], [2, 1])

    def test_demo_stays_within_attempt_limit_after_two_interruptions(self):
        self.override()
        limits = {"attempts": 1, "spend": 100, "spend_unit": "handoffs", "timeout_seconds": 2}
        self.change_json("product/factory.json", limits=limits)
        for _ in range(2):
            with factory.locked_state(self.root) as directory, patch.object(
                factory, "verify", side_effect=KeyboardInterrupt
            ):
                with self.assertRaises(KeyboardInterrupt):
                    factory.demo(self.root, directory)
        self.cli("demo", error="attempts_exhausted")
        attempts = self.cli("status", TASK)["tasks"][TASK]["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["status"], "verification_error")
        self.assertEqual(attempts[0]["spent"], 0)
        self.assertEqual(len(attempts[0]["runs"]), 2)

    def test_ten_large_proposals_keep_journal_and_packets_readable(self):
        self.override()
        self.change_json("product/factory.json",
                         limits={"attempts": 10, "spend": 100, "spend_unit": "handoffs", "timeout_seconds": 2})
        padding = [f"product/data/padding-{index}.txt" for index in range(4)]
        for name in padding:
            (self.root / name).write_bytes(b"\x7f" * factory.FILE_LIMIT)
        paths = [DATA, *padding]
        self.change_json(f"product/tasks/{TASK}.json", context=paths, writes=paths, format="text")
        response_path = self.sandbox / "large-response.json"
        for attempt in range(1, 11):
            request = self.cli("request", TASK)
            outcome = "verification_failed" if attempt < 10 else None
            routes = {"billing": "general" if outcome else "billing", "return": "returns", "default": "general"}
            replacements = {DATA: json.dumps(routes)}
            for path in padding[:-1]:
                replacements[path] = "\x7f" * (factory.FILE_LIMIT - 16) + str(attempt)
            replacements[padding[-1]] = ""
            response = self.response(request, replacements)
            size = len(json.dumps(response, ensure_ascii=False).encode("utf-8"))
            replacements[padding[-1]] = "\x7f" * (65_355 - size)
            self.assertLessEqual(len(replacements[padding[-1]]), factory.FILE_LIMIT)
            raw = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.assertEqual(len(raw), 65_355)
            response_path.write_bytes(raw)
            packet = self.cli("submit", str(response_path), "--spent", "1", verdict=outcome)
            status = self.cli("status", TASK)["tasks"][TASK]
            self.assertEqual(len(status["attempts"]), attempt)
            self.assertEqual(status["attempts"][-1]["packet"]["packet_hash"], packet["packet_hash"])
        journal = self.root / ".factory" / f"{TASK}.json"
        self.assertLess(journal.stat().st_size, 100_000)
        recorded = json.loads(journal.read_bytes())
        self.assertTrue(all("packet" not in entry for entry in recorded))
        self.assertTrue(all("response" not in entry for entry in recorded[:-1]))
        for attempt in status["attempts"]:
            archived = self.root / attempt["packet_file"]
            archived_packet = json.loads(archived.read_bytes())
            self.assertEqual(archived_packet["packet_hash"], attempt["packet_hash"])
            self.assertGreater(len(archived_packet["diff"]), 100_000)
        self.assertNotIn("packet", self.cli("status")["tasks"][TASK]["attempts"][-1])
        self.assertEqual(self.cli("review", TASK)["packet_hash"], packet["packet_hash"])
        self.cli("submit", str(response_path), "--spent", "1", error="duplicate_response")
        self.cli("request", TASK, error="already_verified")

    def test_oversized_record_does_not_replace_readable_file(self):
        with factory.locked_state(self.root) as directory:
            factory.save_record(directory, "test.json", {"text": "previous"}, 32)
            with self.assertRaisesRegex(factory.Problem, "would exceed"):
                factory.save_record(directory, "test.json", {"text": "x" * 64}, 32)
            old = factory.decode(factory.read_at(directory, "test.json", 32), "test")
        self.assertEqual(old, {"text": "previous"})

    def test_init_is_clean_repeatable_and_keeps_existing_files(self):
        self.override()
        self.change_json(DATA, private="synthetic-local-value")
        (self.root / ".env").write_text("SYNTHETIC_SECRET=never-copy", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / "__pycache__").mkdir()
        (self.root / "examples").mkdir()
        self.cli("request", TASK)
        target = self.sandbox / "generated"
        self.cli("init", str(target))
        for name in (".env", ".git", ".factory", "__pycache__", "product", "examples"):
            self.assertFalse((target / name).exists(), name)
        self.assertEqual((target / "seed" / DATA).read_bytes(), (SOURCE / "seed" / DATA).read_bytes())
        if (SOURCE / "docs/lessons.md").is_file():
            self.assertTrue((target / "docs/lessons.md").is_file())
        (target / "README.md").write_text("owner text", encoding="utf-8")
        self.cli("init", str(target), error="filesystem")
        self.assertEqual((target / "README.md").read_text(encoding="utf-8"), "owner text")
        self.assertEqual(self.cli("doctor", root=target)["status"], "ok")
        first = self.cli("demo", root=target)
        second = self.cli("demo", root=target)
        self.assertEqual(first["packet_hash"], second["packet_hash"])
        (self.root / "seed" / DATA).write_text("changed", encoding="utf-8")
        refused = self.sandbox / "refused"
        self.cli("init", str(refused), error="seed_modified")
        self.assertFalse(refused.exists())

    def test_text_product_with_independent_file_handoff(self):
        self.override()
        task_id = "rewrite-route"
        source = "product/src/rules.py"
        (self.root / "product/src").mkdir()
        original = 'ROUTES = {"hot": "wrong", "cold": "still"}\n'
        (self.root / source).write_text(original, encoding="utf-8")
        self.change_json("product/factory.json", tasks=[task_id])
        self.write_json(self.root / f"product/tasks/{task_id}.json",
                        {"id": task_id, "goal": "Route hot to right.", "admission": "allow",
                         "format": "text", "context": [source], "writes": [source]})
        self.write_json(self.root / f"product/checks/{task_id}.json",
                        {"defect": {"input": "hot", "before": "wrong", "after": "right"},
                         "control": {"input": "cold", "expected": "still"}})
        (self.root / "product/verify.py").write_text(dedent("""\
            import ast
            import json
            import sys

            request = json.load(sys.stdin)
            tree = ast.parse(request["files"]["product/src/rules.py"])
            statement, = tree.body
            if not isinstance(statement, ast.Assign) or ast.unparse(statement.targets[0]) != "ROUTES":
                raise ValueError("expected a single table assignment")
            table = ast.literal_eval(statement.value)
            print(json.dumps({"observed": table[request["input"]]}))
            """), encoding="utf-8")
        request = self.cli("request", task_id)
        malicious = f"from pathlib import Path\nPath({str(self.sandbox / 'executed')!r}).touch()\n"
        failed = self.send(self.response(request, {source: malicious}), verdict="verification_error")
        self.assertEqual(failed["stage"], "candidate_fix")
        self.assertFalse((self.sandbox / "executed").exists())
        request = self.cli("request", task_id)
        exchange = self.sandbox / "agent"
        exchange.mkdir()
        self.write_json(exchange / "request.json", request)
        agent = dedent("""\
            import json
            from pathlib import Path

            assert list(Path.cwd().iterdir()) == [Path.cwd() / "request.json"]
            request = json.loads(Path("request.json").read_bytes())
            assert list(request["context"]) == ["product/src/rules.py"]
            result = request["response_template"]
            result["replacements"] = {
                "product/src/rules.py": request["context"]["product/src/rules.py"].replace("wrong", "right")
            }
            Path("response.json").write_text(json.dumps(result), encoding="utf-8")
            """)
        subprocess.run([sys.executable, "-IB", "-c", agent], check=True, cwd=exchange, env={"HOME": str(exchange)}, timeout=5)
        response = str(exchange / "response.json")
        self.cli("submit", response, error="usage_unknown")
        result = self.cli("submit", response, "--spent", "2")
        self.assertEqual([check["observed"] for check in result["checks"]], ["wrong", "still", "right", "still"])
        self.assertEqual((self.root / source).read_text(encoding="utf-8"), original)
        decision = self.cli("review", task_id, "--reject", result["packet_hash"])
        self.assertEqual(decision["decision"]["value"], "rejected")


if __name__ == "__main__":
    unittest.main()
