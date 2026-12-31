"""Exercise the operator API against real 5A and the approved Factory archive."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlsplit


SOURCE = Path(__file__).resolve().parents[3]
SELF = Path(__file__).resolve()
RELEASE_SETTINGS = ("FACTORY_BOOTSTRAP", "FACTORY_BOOTSTRAP_SHA256", "FACTORY_RELEASE", "FACTORY_RELEASE_SHA256")


class Peer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        assert self.path == "/api/tags"
        self.log("tags", None)
        until = time.monotonic() + 5
        while Path("hold-tags").exists() and time.monotonic() < until:
            time.sleep(0.01)
        models = [{"name": "starter:local", "size": 42},
                  {"name": "unapproved:cloud", "size": 999, "remote_host": "synthetic"}]
        if Path("dual-model").exists() and not Path("omit-reviewer").exists():
            models.append({"name": "review:local", "size": 43})
        try:
            self.reply({"models": models})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        assert self.path == "/api/chat"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = request["model"]
        assert model == "starter:local" or model == "review:local" and Path("dual-model").exists()
        envelope = json.loads(request["messages"][0]["content"])
        template = envelope.get("response_template")
        label = template["task_id"] if template else envelope["message"]
        self.log("chat", label)
        if Path("dual-model").exists():
            self.log("model", [label, model])
        if label.startswith("route"):
            until = time.monotonic() + 6
            while not Path("release-" + label).exists() and time.monotonic() < until:
                time.sleep(0.01)
        if template:
            assert request["format"] == "json" and envelope["spend_unit"] == "handoffs"
            Path("handoff-" + label).write_text(json.dumps(envelope["handoff"]))
            override = Path("proposal-" + label)
            queue = override.read_text().strip() if override.exists() else "returns"
            handoff = envelope["handoff"]
            if label == "draft-rule":
                operation = (Path("draft-operation").read_text().strip()
                             if Path("draft-operation").exists() else "at_least")
                until = time.monotonic() + 4
                while Path("hold-draft").exists() and time.monotonic() < until:
                    time.sleep(0.01)
                proposal = {"operation": operation, "threshold": handoff["threshold"]}
            elif label in ("classify", "check-rule"):
                proposal = {"result": "review" if handoff["input"] >= handoff["rule"]["threshold"] else "pass"}
            else:
                proposal = handoff["routes"] | {"return": queue}
            answer = json.dumps(template | {"proposal": proposal})
        else:
            answer = "reply " + label
        self.log("answer", label)
        cut = Path("cut-" + label).exists()
        if cut:
            Path("actual-receipt").write_text(answer)
        self.reply({"model": model, "message": {"role": "assistant", "content": answer},
                    "done": not cut, "done_reason": "stop", "prompt_eval_count": 6, "eval_count": 4},
                   "application/x-ndjson")

    def log(self, action, label):
        with Path("wire").open("ab") as log:
            log.write((json.dumps([action, label, time.time_ns() // 1_000_000]) + "\n").encode())

    def reply(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.end_headers()
        self.wfile.write((json.dumps(body) + "\n").encode())


@contextmanager
def process(args, cwd, *, launcher=False):
    argv = [str(SOURCE / "apps/factory_host/launch")] if launcher else [sys.executable, "-IB"]
    path = str(Path(sys.executable).parent) + ":/usr/bin:/bin" if launcher else ""
    with subprocess.Popen([*argv, *map(str, args)], cwd=cwd, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={"HOME": str(cwd), "TMPDIR": str(cwd), "PATH": path}) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.send_signal(2)
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)


def ready(child):
    if not select.select([child.stdout], [], [], 10)[0]:
        raise AssertionError("process did not become ready")
    line = child.stdout.readline()
    if not line:
        raise AssertionError(child.stderr.read().decode())
    return json.loads(line)


class HostTests(unittest.TestCase):
    def setUp(self):
        if not all(os.environ.get(name) for name in RELEASE_SETTINGS):
            self.skipTest("provide the approved Factory bootstrap and release")
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.temp / "instance"
        peer = self.enterContext(process([SELF, "peer"], self.temp))
        endpoint = ready(peer)["url"]
        settings = [os.environ[name] for name in RELEASE_SETTINGS]
        arguments = [self.root, "--bootstrap", settings[0], "--bootstrap-sha", settings[1],
                     "--release", settings[2], "--release-sha", settings[3], "--fixture-url", endpoint]
        with process(["init", *arguments], self.temp, launcher=True) as init:
            self.assertEqual(init.wait(timeout=10), 0)

    @contextmanager
    def run_host(self, *, console=False, previous_token=None):
        with process(["serve", self.root, "--port", "0"], self.temp, launcher=True) as host:
            startup = ready(host)
            self.origin = startup["address"]
            self.token = None
            self.assertEqual(self.http("GET", "/api/v1/state")[0], 401)
            self.assertEqual(self.http("POST", "/api/v1/pair", {"code": startup["pairing_code"]},
                                       headers={"Origin": "http://bad.invalid"})[0], 403)
            card = {"code": startup["pairing_code"]}
            if console:
                card["previous_token"] = previous_token
            status, pair = self.http("POST", "/api/v1/pair", card)
            self.resumed = pair.get("resumed")
            self.assertEqual(status, 201)
            self.token = pair["token"]
            self.assertEqual(self.http("POST", "/api/v1/pair", {"code": startup["pairing_code"]})[0], 401)
            yield host

    def http(self, method, route, body=None, *, headers=None, disconnect=False):
        authority = urlsplit(self.origin)
        connection = http.client.HTTPConnection(authority.hostname, authority.port, timeout=5)
        request_headers = {"Origin": self.origin} if method == "POST" else {}
        if self.token:
            request_headers["Authorization"] = "Bearer " + self.token
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        try:
            connection.request(method, route, json.dumps(body).encode() if body is not None else None,
                               request_headers | (headers or {}))
            if disconnect:
                return None
            with connection.getresponse() as response:
                data = response.read()
                return response.status, json.loads(data) if response.getheader("Content-Type") == "application/json" else data
        finally:
            connection.close()

    def wait(self, getter):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            result = getter()
            if result is not None:
                return result
            time.sleep(0.02)
        self.fail("fixture observation exceeded deadline")

    def state(self, name="routes"):
        status, body = self.http("GET", "/api/v1/state")
        self.assertEqual(status, 200)
        return next(item for item in body["installations"] if item["id"] == name)

    def request(self, cid, action, args, name="routes"):
        return {"id": cid, "installation": name, "action": action, "args": args,
                "version": self.state(name)["control"]["version"], "expires_at": time.time_ns() // 1_000_000 + 20000}

    def result(self, cid, status="succeeded"):
        def terminal():
            code, row = self.http("GET", "/api/v1/commands/" + cid)
            return row if code == 200 and row["status"] != "accepted" else None

        row = self.wait(terminal)
        self.assertEqual(row["status"], status, row)
        return row.get("result") if status == "succeeded" else row["error"]

    def run_op(self, cid, action, args, *, result="succeeded", name="routes"):
        self.assertEqual(self.http("POST", "/api/v1/commands", self.request(cid, action, args, name))[0], 202)
        return self.result(cid, result)

    def opened(self, cid, task, role="author", name="routes"):
        version = next(row["version"] for row in self.state(name)["tasks"] if row["task"] == task)
        return self.run_op(cid, "open", {"role": role, "task": task, "version": version}, name=name)

    def events(self, after=0, wait=40):
        code, feed = self.http("GET", f"/api/v1/events?after={after}&wait={wait}")
        self.assertEqual(code, 200)
        return feed

    def event(self, session, kind, value=None):
        def observe():
            cursor, found = 0, None
            while True:
                page = self.events(cursor, wait=0)
                for row in page["events"]:
                    data = row["data"]
                    if (row["type"] == "session" and data["session"] == session and data["type"] == kind
                            and (value is None or value(data["data"]))):
                        found = data
                if page["cursor"] == page["head"]:
                    return found
                cursor = page["cursor"]

        return self.wait(observe)

    def wire(self, work=None):
        path = (work or self.temp) / "wire"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_console_history_and_draft_scope(self):
        thread = "/api/v1/console/thread"
        drafts = "/api/v1/console/draft"
        with self.run_host(console=True):
            self.assertFalse(self.resumed)
            self.run_op("console-admissions", "resume", {})
            address = self.opened("console-open", "route-return", "conversation")
            binding = {k: address[k] for k in ("session", "generation", "plan_version")} | {"installation": "routes"}
            value = "Synthetic owner question"
            self.assertEqual(self.http("POST", drafts, binding | {"revision": 5, "text": value})[0], 200)
            self.assertEqual(self.http("POST", drafts, binding | {"revision": 4, "text": "older"})[1]["text"], value)
            command = self.request("console-turn", "submit", {"address": address, "text": value, "mode": "queue"})
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[0], 202)
            self.result("console-turn")
            self.event(address["session"], "answer")
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[0], 200)
            self.assertEqual(self.http("POST", thread, binding)[1]["draft"]["text"], "")
            self.http("POST", drafts, binding | {"revision": 6, "text": "next private draft"})
            self.assertEqual(self.http("POST", thread, binding | {"generation": 2})[0], 409)
            self.assertNotIn(value, json.dumps([r for r in self.events()["events"] if r["type"] == "operation"]))
            prior = self.token

        with self.run_host(console=True, previous_token=prior):
            self.assertTrue(self.resumed)
            code, restored = self.http("POST", thread, binding)
            self.assertEqual(code, 200)
            self.assertEqual([(row["id"], row["value"]) for row in restored["messages"]], [("console-turn", value)])
            self.assertEqual(restored["draft"]["text"], "next private draft")
            self.assertEqual(self.http("POST", thread, binding, headers={"Authorization": "Bearer " + prior})[0], 401)

        with self.run_host(console=True, previous_token=prior):
            self.assertFalse(self.resumed)
            self.assertEqual(self.state()["sessions"], [])
            self.assertEqual(self.http("POST", thread, binding)[0], 403)
            self.assertEqual(self.http("POST", drafts, binding | {"revision": 7, "text": "wrong owner"})[0], 403)
            self.assertEqual(self.http("GET", "/api/v1/commands/console-turn")[0], 403)
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[0], 403)
            self.assertNotIn(address["session"], json.dumps(self.events()))
        self.assertEqual(sum(row[0:2] == ["chat", value] for row in self.wire()), 1)

    def test_detached_draft_explicit_destination_after_route_loss(self):
        path = self.root / "host.json"
        config = json.loads(path.read_text())
        config["permissions"].append("continue_draft")
        spec = config["installations"]["routes"]
        spec["routes"]["alternate"] = {"connection": "fixture", "model": "starter:local"}
        spec["roles"]["conversation"]["routes"].append("alternate")
        path.write_text(json.dumps(config))
        commands = "/api/v1/commands"
        thread = "/api/v1/console/thread"

        def binding(address):
            return {name: address[name] for name in ("session", "generation", "plan_version")} | {
                "installation": "routes"}

        with self.run_host(console=True):
            self.run_op("resume", "resume", {})
            source = self.opened("source", "route-return", "conversation")
            catalog = self.http("GET", "/api/v1/routes")[1]
            route = next(row["catalog"]["routes"]["alternate"] for row in catalog["installations"] if row["id"] == "routes")
            choice = {name: route[name] for name in ("connection", "model", "reasoning", "provider")}
            value = "Keep this unsent shipment note."
            saved = binding(source) | {"revision": 1, "text": value, "choice": choice | {"route": "alternate", "once": True}}
            self.assertEqual(self.http("POST", "/api/v1/console/draft", saved)[0], 200)
            previous_token = self.token

        with self.run_host(console=True, previous_token=previous_token):
            detached = self.wait(lambda: next((row for row in self.state()["sessions"]
                                               if row["session"] == source["session"]), None))
            source = {key: detached[key] for key in source}
            destination = self.opened("destination", "route-return", "conversation")
            args = {"source": source, "address": destination, "revision": 1}
            changed = args | {"destination_route": "fixture"}
            self.assertEqual(self.run_op("keep-original-choice", "continue_draft", changed, result="failed"),
                             "draft_model_changed")
            outdated = self.request("stale-copy", "continue_draft", changed)
            self.run_op("block", "settings", {"route_block": {"route": "alternate", "blocked": True}})
            self.assertEqual(self.http("POST", commands, outdated)[0], 409)
            self.assertEqual(self.run_op("no-silent-choice", "continue_draft", args, result="failed"),
                             "draft_model_changed")
            self.assertEqual(self.run_op("wrong-choice", "continue_draft", args | {"destination_route": "alternate"},
                                         result="failed"), "draft_destination_changed")
            attempt = self.request("copy", "continue_draft", changed)
            self.assertEqual(self.http("POST", commands, attempt)[0], 202)
            self.assertEqual(self.result("copy")["session"], destination["session"])
            self.assertEqual(self.http("POST", commands, attempt)[0], 200)
            self.assertEqual(self.run_op("no-overwrite", "continue_draft", changed, result="failed"),
                             "draft_destination_occupied")
            self.assertEqual(self.http("POST", thread, binding(source))[1]["draft"]["choice"]["route"], "alternate")
            result = self.http("POST", thread, binding(destination))[1]
            self.assertEqual(result["draft"]["text"], value)
            self.assertEqual(result["draft"]["choice"]["route"], "fixture")
            self.assertFalse(result["draft"]["choice"]["once"])
            self.assertEqual(result["messages"], [])
        self.assertEqual([row for row in self.wire() if row[0] == "chat"], [])

    def test_console_draft_choice_migrates_and_binds_to_exact_turn(self):
        thread, drafts, commands = "/api/v1/console/thread", "/api/v1/console/draft", "/api/v1/commands"
        config = self.root / "host.json"
        body = json.loads(config.read_text())
        spec = body["installations"]["routes"]
        spec["routes"]["alternate"] = {"connection": "fixture", "model": "review:local"}
        for role in ("conversation", "author"):
            spec["roles"][role]["routes"].append("alternate")
        config.write_text(json.dumps(body))
        (self.temp / "dual-model").touch()
        choice = {"route": "alternate", "once": True, "model": "review:local", "connection": "fixture",
                  "reasoning": None, "provider": "ollama"}
        with self.run_host(console=True):
            self.run_op("resume-drafts", "resume", {})
            old = self.opened("legacy-open", "route-return", "conversation")
            previous = self.token
            binding = {k: old[k] for k in ("session", "generation", "plan_version")} | {"installation": "routes"}
            self.assertEqual(self.http("POST", drafts, binding | {"revision": 5, "text": "Legacy draft"})[0], 200)
        with sqlite3.connect(self.root / "host.sqlite") as db:
            db.execute("ALTER TABLE console_drafts DROP COLUMN choice")

        with self.run_host(console=True, previous_token=previous):
            self.assertTrue(self.resumed)
            old_row = self.http("POST", thread, binding)[1]["draft"]
            self.assertEqual(old_row, {"revision": 5, "text": "Legacy draft", "choice": None})
            address = self.opened("modern-open", "route-return", "conversation")
            active = {k: address[k] for k in ("session", "generation", "plan_version")} | {"installation": "routes"}
            message = "route-delayed-save"
            modern = active | {"revision": 7, "text": message, "choice": choice}
            self.assertEqual(self.http("POST", drafts, modern)[1]["choice"], choice)
            self.assertIsNone(self.http("POST", thread, active | {"session": old["session"]})[1]["draft"]["choice"])
            args = {"address": address, "text": message, "mode": "queue", "draft_revision": 7}
            self.assertEqual(self.run_op("wrong-choice", "submit", args, result="failed"), "draft_changed")
            self.assertEqual(self.run_op("legacy-client-cannot-send-saved-choice", "submit",
                                         {k: v for k, v in args.items() if k != "draft_revision"},
                                         result="failed"), "draft_changed")
            changed_model = choice | {"model": "renamed:local"}
            self.http("POST", drafts, modern | {"revision": 8, "choice": changed_model})
            self.assertEqual(self.run_op("changed-model", "submit", args | {"draft_revision": 8, "route": "alternate"},
                                         result="failed"), "draft_model_changed")
            self.http("POST", drafts, modern | {"revision": 9})
            request = self.request("exact-turn", "submit", args | {"draft_revision": 9, "route": "alternate"})
            self.http("POST", commands, request, disconnect=True)
            self.result("exact-turn")
            self.assertEqual(self.http("POST", commands, request)[0], 200)
            self.assertEqual(self.http("POST", thread, active)[1]["draft"],
                             {"revision": 9, "text": "", "choice": None})
            self.assertEqual(self.run_op("duplicate-revision", "submit", request["args"], result="failed"), "draft_changed")
            self.http("POST", drafts, modern | {"revision": 10, "text": "new draft"})
            self.http("POST", drafts, modern | {"revision": 9, "text": "late write"})
            (self.temp / "release-route-delayed-save").touch()
            self.event(address["session"], "answer")
            self.assertEqual(self.http("POST", thread, active)[1]["draft"],
                             {"revision": 10, "text": "new draft", "choice": choice})

            author = self.opened("empty-check-open", "route-return")
            author_binding = {k: author[k] for k in ("session", "generation", "plan_version")} | {"installation": "routes"}
            self.http("POST", drafts, author_binding | {"revision": 11, "text": "", "choice": choice})
            (self.temp / "release-route-return").touch()
            self.run_op("empty-check", "submit", {"address": author, "text": "", "mode": "queue",
                                                 "route": "alternate", "draft_revision": 11})
            self.event(author["session"], "turn_finished")
            empty = self.http("POST", thread, author_binding)[1]
            self.assertEqual(empty["draft"], {"revision": 11, "text": "", "choice": None})
            self.assertEqual(empty["messages"], [])
            previous = self.token

        with self.run_host(console=True, previous_token=previous):
            self.assertTrue(self.resumed)
            self.assertEqual(self.http("POST", thread, active)[1]["draft"]["choice"], choice)
        with self.run_host(console=True, previous_token=previous):
            self.assertFalse(self.resumed)
            self.assertEqual(self.http("POST", thread, active)[0], 403)
        self.assertEqual([data for kind, data, _ in self.wire() if kind == "model"],
                         [[message, "review:local"], ["route-return", "review:local"]])

    def test_console_wizard_and_managed_installation_scope(self):
        (self.temp / "release-route-return").touch()
        wizard = "/api/v1/wizard"
        with self.run_host(console=True):
            self.run_op("allow-template", "resume", {})
            draft = self.run_op("private-draft", "wizard_create", {
                "adapter": "starter", "release": "accepted", "routes": {"author": "fixture"}, "requirements": {}})
            binding = {"draft": draft["id"], "revision": 1}
            trial = self.run_op("private-trial", "wizard_trial", binding)
            checked = self.check_trial(trial, "private-check")
            approval = binding | {"hash": checked["hash"]}
            self.run_op("private-approval", "wizard_approve", approval)
            installed = self.run_op("private-install", "wizard_activate", approval)["installation"]
            self.assertTrue(self.state(installed)["control"]["paused"])
            self.assertNotIn("console_owner", json.dumps(self.http("GET", wizard)[1]))
            self.assertNotIn("console_owner", json.dumps(self.events()))
            token = self.token

        with self.run_host(console=True, previous_token=token):
            self.assertTrue(self.resumed)
            self.assertEqual(self.http("GET", wizard)[1]["drafts"][0]["id"], draft["id"])
            self.assertTrue(self.state(installed)["control"]["paused"])

        with self.run_host(console=True, previous_token=token):
            self.assertFalse(self.resumed)
            self.assertEqual(self.http("GET", wizard)[1]["drafts"], [])
            for path in ("/api/v1/state", "/api/v1/routes"):
                self.assertNotIn(installed, json.dumps(self.http("GET", path)[1]))
            self.assertEqual(self.run_op("foreign-activation", "wizard_activate", approval, result="failed"),
                             "unknown_draft")
            self.assertEqual(self.http("GET", "/api/v1/commands/private-install")[0], 403)
            page = self.events()["events"]
            self.assertTrue(any(row["type"] == "private" for row in page))
            self.assertNotIn(trial["trial"], json.dumps(page))
            self.assertNotIn(installed, json.dumps(page))
            self.assertNotIn(draft["id"], json.dumps(page))

    def check_trial(self, row, label):
        self.event(row["address"]["session"], "turn_finished")
        return self.run_op(label, "wizard_check", {"draft": row["id"], "revision": row["revision"]})

    def test_wizard_starter_and_generated_rule_with_real_engine(self):
        (self.temp / "release-route-return").touch()
        rule = {"adapter": "amount_rule", "release": "accepted",
                "routes": {"author": "fixture", "reviewer": "fixture", "generator": "fixture"},
                "requirements": {"goal": "Flag expense amounts at or above 200 for review.", "threshold": 200,
                                 "example": {"amount": 200, "result": "review"}}}
        with self.run_host():
            self.run_op("authorize", "resume", {})
            self.assertEqual(self.http("GET", "/api/v1/wizard")[1]["templates"][0]["routes"], ["fixture"])
            denied = rule | {"routes": rule["routes"] | {"reviewer": "unapproved"}}
            self.assertEqual(self.run_op("bad-route", "wizard_create", denied, result="failed"),
                             "wizard_role_route_denied")
            self.assertEqual(self.run_op("bad-intent", "wizard_create", rule | {"requirements": {"goal": "run code"}},
                                         result="failed"), "unsupported_scenario")
            init = self.run_op("starter-draft", "wizard_create", {"adapter": "starter", "release": "accepted",
                               "routes": {"author": "fixture"}, "requirements": {}})
            starter_key = {"draft": init["id"], "revision": 1}
            trial = self.run_op("starter-start", "wizard_trial", starter_key)
            checked = self.check_trial(trial, "starter-check")
            self.assertEqual(checked["proof"]["evidence"]["after"], "returns")
            preview = {row["path"]: row["content"] for row in checked["proof"]["product_files"]}
            self.assertEqual(set(preview), {"product/checks/route-return.json", "product/data/routes.json",
                                           "product/demo.json", "product/factory.json",
                                           "product/tasks/route-return.json", "product/verify.py"})
            self.assertEqual(json.loads(preview["product/data/routes.json"])["return"], "general")
            self.assertEqual(checked["proof"]["confirmed"]["model"], "starter:local")
            self.assertEqual(checked["proof"]["reservation"]["reserved"], 1)
            starter_approval = starter_key | {"hash": checked["hash"]}
            self.run_op("starter-approve", "wizard_approve", starter_approval)
            starter = self.run_op("starter-install", "wizard_activate", starter_approval)
            self.assertTrue(starter["instance"]["control"]["paused"])
            starter_root = self.root / starter["instance"]["locations"]["installation"]
            self.assertEqual({name: (starter_root / name).read_text() for name in preview}, preview)

            new = self.run_op("rule-draft", "wizard_create", rule)
            rule_key = {"draft": new["id"], "revision": 1}
            unknown = rule_key | {"draft": "foreign-draft"}
            self.assertEqual(self.run_op("unknown", "wizard_trial", unknown, result="failed"), "unknown_draft")
            for number, operation in enumerate(("equal", "always"), start=1):
                (self.temp / "draft-operation").write_text(operation)
                trial = self.run_op(f"trial-{number}", "wizard_trial", rule_key)
                failed = self.check_trial(trial, f"check-{number}")
                self.assertEqual(failed["stage"], "failed")
                self.assertEqual(failed["failure"]["evidence"]["positive"], True)
                self.assertEqual(failed["failure"]["evidence"]["hidden"], False)
                self.assertNotIn("hash", failed)
                self.assertEqual(self.run_op(f"no-approve-{number}", "wizard_approve",
                                             rule_key | {"hash": "bad"}, result="failed"),
                                 "draft_approval_required")
                updated = self.run_op(f"edit-{number}", "wizard_edit", rule_key |
                                      {k: rule[k] for k in ("release", "routes", "requirements")})
                rule_key["revision"] = updated["revision"]
            (self.temp / "draft-operation").unlink()
            trial_command = self.request("generated-trial", "wizard_trial", rule_key)
            self.http("POST", "/api/v1/commands", trial_command, disconnect=True)
            trial = self.result("generated-trial")
            self.assertEqual(self.http("POST", "/api/v1/commands", trial_command)[0], 200)
            checked = self.check_trial(trial, "generated-check")
            self.assertEqual(checked["proof"]["source"], {"operation": "at_least", "threshold": 200})
            self.assertEqual(checked["proof"]["product_files"],
                             [{"path": "product/adapter.json", "content": '{"operation":"at_least","threshold":200}\n'}])
            self.assertEqual(checked["proof"]["evidence"]["coverage"], 10_000)
            first_hash = checked["hash"]
            draft_file = self.root / ("managed-" + trial["trial"]) / "product" / "adapter.json"
            original = draft_file.read_bytes()
            draft_file.write_text('{"operation":"at_least","threshold":201}')
            self.assertEqual(self.run_op("tampered-source", "wizard_approve", rule_key | {"hash": first_hash},
                                         result="failed"), "stale_draft_proof")
            draft_file.write_bytes(original)
            self.run_op("first-approval", "wizard_approve", rule_key | {"hash": first_hash})
            changed_requirements = {"goal": "Use 220 as the new review threshold.", "threshold": 220,
                                    "example": {"amount": 219, "result": "pass"}}
            revised = self.run_op("changed-rule", "wizard_edit", rule_key |
                                  {k: rule[k] for k in ("release", "routes")} |
                                  {"requirements": changed_requirements})
            self.assertEqual(self.run_op("old-revision", "wizard_activate", rule_key | {"hash": first_hash},
                                         result="failed"), "stale_draft")
            rule_key["revision"] = revised["revision"]
            self.assertEqual(self.run_op("old-hash", "wizard_activate", rule_key | {"hash": first_hash},
                                         result="failed"), "draft_approval_required")
            final_trial = self.run_op("final-trial", "wizard_trial", rule_key)
            self.event(final_trial["address"]["session"], "turn_finished")
        with self.run_host():
            saved = next(row for row in self.http("GET", "/api/v1/wizard")[1]["drafts"] if row["id"] == new["id"])
            self.assertEqual(saved["stage"], "running")
            result = self.check_trial(saved, "final-check")
            self.assertNotEqual(result["hash"], first_hash)
            self.assertEqual(result["proof"]["source"]["threshold"], 220)
            approval = rule_key | {"hash": result["hash"]}
            self.run_op("final-approve", "wizard_approve", approval)
            entry = self.run_op("rule-install", "wizard_activate", approval)
            name, starter_name = entry["installation"], starter["installation"]
            self.assertNotEqual(entry["instance"]["locations"]["installation"],
                                starter["instance"]["locations"]["installation"])
            self.assertEqual(entry["instance"]["release"]["release"]["archive_hash"],
                             os.environ["FACTORY_RELEASE_SHA256"])
            self.assertEqual(self.run_op("repeat-install", "wizard_activate", approval)["installation"], name)
            self.assertEqual(self.run_op("paused-open", "open", {"role": "author", "task": "classify",
                             "version": self.state(name)["tasks"][0]["version"]}, result="failed", name=name),
                             "factory_paused")
            self.run_op("resume-rule", "resume", {}, name=name)
            self.run_op("resume-starter", "resume", {}, name=starter_name)
            (self.temp / "release-route-return").unlink()
            starter_session = self.opened("starter-author", "route-return", name=starter_name)
            self.run_op("starter-turn", "submit", {"address": starter_session, "text": "", "mode": "queue"},
                        name=starter_name)
            self.run_op("new-input", "input", {"amount": 199, "version": self.state(name)["tasks"][0]["version"]},
                        name=name)
            wrong = {"role": "reviewer", "task": "classify", "version": self.state(name)["tasks"][0]["version"]}
            self.assertEqual(self.run_op("wrong-role", "open", wrong, result="failed", name=name), "role_denied")
            author = self.opened("rule-author", "classify", name=name)
            self.run_op("rule-turn", "submit", {"address": author, "text": "", "mode": "queue"}, name=name)
            proof = self.event(author["session"], "factory_verification")["data"]
            self.event(author["session"], "turn_finished")
            checked = self.run_op("rule-inspect", "inspect", {"address": author, "packet": proof["packet_hash"]},
                                  name=name)
            self.assertEqual(checked["proposal"], {"result": "pass"})
            self.assertTrue(any(session["turn"] for session in self.state(starter_name)["sessions"]))
            (self.temp / "release-route-return").touch()
            self.assertEqual(checked["evidence"]["evidence"]["batch"]["amount"], 199)
            decision = {"address": author, "packet": proof["packet_hash"], "decision": "approved"}
            def independent():
                return next(task["independent_review"] for task in self.state(name)["tasks"] if task["task"] == "classify")

            before = self.wait(lambda: (gate if (gate := independent())["packet"] == proof["packet_hash"] else None))
            self.assertFalse(before["ready"])
            self.assertEqual(self.run_op("early-review", "review", decision, result="failed", name=name),
                             "reviewer_proof_required")
            review_task = self.wait(lambda: next((task for task in self.state(name)["tasks"]
                                                  if task["task"] == "check-rule" and task["admission"] == "allow"),
                                                 None))
            self.assertEqual(before["target"], {"task": "check-rule", "role": "reviewer", "version": review_task["version"]})
            reviewer = self.run_op("rule-reviewer", "open", before["target"], name=name)
            self.run_op("reviewer-turn", "submit", {"address": reviewer, "text": "", "mode": "queue"}, name=name)
            second = self.event(reviewer["session"], "factory_verification")["data"]
            self.event(reviewer["session"], "turn_finished")
            report = self.run_op("reviewer-proof", "inspect", {"address": reviewer, "packet": second["packet_hash"]},
                                 name=name)
            self.assertEqual(report["evidence"]["evidence"]["author_packet"], proof["packet_hash"])
            self.wait(lambda: independent()["ready"] or None)
            self.run_op("decline-independent", "review", {
                "address": reviewer, "packet": second["packet_hash"], "decision": "rejected"}, name=name)
            self.wait(lambda: not independent()["ready"] or None)
            self.assertEqual(self.run_op("after-decline", "review", decision, result="failed", name=name),
                             "reviewer_proof_required")
            retry = self.run_op("retry-independent", "submit",
                                {"address": reviewer, "text": "", "mode": "queue"}, name=name)
            self.assertTrue(retry["turn"])
            self.wait(lambda: independent()["ready"] or None)
            self.run_op("accepted-review", "review", decision, name=name)
            self.event(starter_session["session"], "factory_verification")
            self.run_op("next-input", "input", {"amount": 250, "version": self.state(name)["tasks"][0]["version"]},
                        name=name)
            self.assertEqual(self.run_op("old-review", "review", decision, result="failed", name=name), "stale_task")
            self.run_op("pause-rule", "pause", {}, name=name)
        with self.run_host():
            self.assertTrue(self.state(name)["control"]["paused"])
            self.assertEqual(self.state(name)["tasks"][0]["latest"], "stale")
            self.assertEqual(self.state(name)["tasks"][0]["historical_latest"], "approved")
            self.assertEqual(self.state(starter_name)["tasks"][0]["spent"], 1)
            self.assertEqual([row[1] for row in self.wire() if row[0] == "chat"].count("draft-rule"), 4)
            self.assertEqual([row[1] for row in self.wire() if row[0] == "chat"].count("classify"), 1)
            self.assertEqual([row[1] for row in self.wire() if row[0] == "chat"].count("check-rule"), 2)

    def test_wizard_approval_does_not_follow_a_changed_profile(self):
        (self.temp / "release-route-return").touch()
        with self.run_host():
            self.run_op("authorize", "resume", {})
            created = self.run_op("draft", "wizard_create", {"adapter": "starter", "release": "accepted",
                                  "routes": {"author": "fixture"}, "requirements": {}})
            pointer = {"draft": created["id"], "revision": 1}
            proof = self.check_trial(self.run_op("start", "wizard_trial", pointer), "checked")
            approval = pointer | {"hash": proof["hash"]}
            self.run_op("approve", "wizard_approve", approval)
        config_path = self.root / "host.json"
        config = json.loads(config_path.read_text())
        config["installations"]["routes"]["http"]["fixture"]["timeout"] = 9
        config_path.write_text(json.dumps(config))
        with self.run_host():
            row, = self.http("GET", "/api/v1/wizard")[1]["drafts"]
            self.assertEqual(row["unavailable"], "managed_project_unavailable")
            self.assertEqual(self.run_op("changed-profile", "wizard_activate", approval, result="failed"),
                             "wizard_profile_changed")
            self.assertEqual(len(self.http("GET", "/api/v1/state")[1]["installations"]), 1)
            self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 1)

    def test_wizard_role_routes_share_only_the_installations_own_inventory(self):
        (self.temp / "dual-model").touch()
        config_path = self.root / "host.json"
        config = json.loads(config_path.read_text())
        parent = config["installations"]["routes"]
        parent["roles"]["author"]["routes"].append("review-route")
        parent["routes"]["review-route"] = {"connection": "fixture", "model": "review:local"}
        config_path.write_text(json.dumps(config))
        with self.run_host():
            self.run_op("resume-parent", "resume", {})
            draft = self.run_op("draft", "wizard_create", {"adapter": "amount_rule", "release": "accepted",
                                "routes": {"generator": "fixture", "author": "fixture", "reviewer": "review-route"},
                                "requirements": {"goal": "Synthetic rule.", "threshold": 200,
                                                 "example": {"amount": 200, "result": "review"}}})
            pointer = {"draft": draft["id"], "revision": 1}
            trial = self.run_op("trial", "wizard_trial", pointer)
            proof = self.check_trial(trial, "check")
            approval = pointer | {"hash": proof["hash"]}
            self.run_op("approve", "wizard_approve", approval)
            (self.temp / "omit-reviewer").touch()
            self.assertEqual(self.run_op("absent-reviewer", "wizard_activate", approval, result="failed"),
                             "wizard_reviewer_route_unavailable")
            (self.temp / "omit-reviewer").unlink()
            before = len([row for row in self.wire() if row[0] == "tags"])
            instance = self.run_op("activate", "wizard_activate", approval)["instance"]
            name = instance["id"]
            self.assertEqual(instance["inventory"], {"fixture": {"starter:local": 42, "review:local": 43}})
            self.assertEqual(self.run_op("managed-widen", "settings", {"route_selection":
                             {"scope": "role", "role": "reviewer", "route": "fixture"}}, result="failed", name=name),
                             "route_denied")
            for role, route in (("author", "fixture"), ("reviewer", "review-route")):
                self.assertEqual(instance["catalog"]["roles"][role]["default"], route)
            self.run_op("resume-new", "resume", {}, name=name)
            version = self.state(name)["tasks"][0]["version"]
            self.run_op("new-input", "input", {"version": version, "amount": 195}, name=name)
            a = self.opened("open-a", "classify", name=name)
            self.run_op("send-a", "submit", {"address": a, "text": "", "mode": "queue"}, name=name)
            self.event(a["session"], "turn_finished")
            reviewer = self.wait(lambda: next((task for task in self.state(name)["tasks"]
                                                if task["task"] == "check-rule" and task["admission"] == "allow"),
                                               None))
            b = self.run_op("open-b", "open", {"role": "reviewer", "task": "check-rule",
                                               "version": reviewer["version"]}, name=name)
            self.run_op("send-b", "submit", {"address": b, "text": "", "mode": "queue"}, name=name)
            self.event(b["session"], "turn_finished")
            self.assertEqual([row[1] for row in self.wire() if row[0] == "model"],
                             [["draft-rule", "starter:local"], ["classify", "starter:local"],
                              ["check-rule", "review:local"]])
            self.assertEqual(len([row for row in self.wire() if row[0] == "tags"]), before + 1)

    def test_wizard_activation_retries_the_owned_prepared_directory(self):
        (self.temp / "release-route-return").touch()
        with self.run_host() as host:
            self.run_op("resume-parent", "resume", {})
            draft = self.run_op("draft", "wizard_create", {"adapter": "starter", "release": "accepted",
                                "routes": {"author": "fixture"}, "requirements": {}})
            pointer = {"draft": draft["id"], "revision": 1}
            trial = self.run_op("trial", "wizard_trial", pointer)
            proof = self.check_trial(trial, "check")
            approval = pointer | {"hash": proof["hash"]}
            self.run_op("approve", "wizard_approve", approval)
            hold = self.temp / "hold-tags"
            hold.touch()
            before = len([row for row in self.wire() if row[0] == "tags"])
            command = self.request("activate-before-crash", "wizard_activate", approval)
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[0], 202)
            self.wait(lambda: True if len([row for row in self.wire() if row[0] == "tags"]) == before + 1 else None)
            row, = self.http("GET", "/api/v1/wizard")[1]["drafts"]
            prepared = row["activation"]
            self.assertEqual(prepared["status"], "prepared")
            self.assertEqual(prepared["hash"], approval["hash"])
            product = self.root / prepared["directory"] / "product/factory.json"
            baseline = product.read_bytes()
            host.kill()
            host.wait(timeout=6)
        hold.unlink()
        product.write_bytes(baseline + b" ")
        with self.run_host():
            code, original = self.http("POST", "/api/v1/commands", command)
            self.assertEqual((code, original["status"]), (200, "outcome_unknown"))
            self.assertEqual(self.run_op("reject-changed", "wizard_activate", approval, result="failed"),
                             "activation_directory_changed")
            self.assertEqual(product.read_bytes(), baseline + b" ")
            product.write_bytes(baseline)
            recovered = self.run_op("activate-correct", "wizard_activate", approval)
            self.assertEqual(recovered["installation"], draft["installation"])
            self.assertEqual(recovered["instance"]["locations"]["installation"], prepared["directory"])
            self.assertEqual(recovered["activation"]["status"], "active")
            self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 1)

    def test_wizard_revoke_does_not_claim_provider_cancellation(self):
        rule = {"adapter": "amount_rule", "release": "accepted",
                "routes": {"author": "fixture", "reviewer": "fixture", "generator": "fixture"},
                "requirements": {"goal": "Flag large expenses.", "threshold": 200,
                                 "example": {"amount": 200, "result": "review"}}}
        (self.temp / "hold-draft").touch()
        with self.run_host():
            self.run_op("authorize", "resume", {})
            created = self.run_op("draft", "wizard_create", rule)
            pointer = {"draft": created["id"], "revision": 1}
            trial = self.run_op("start", "wizard_trial", pointer)
            self.wait(lambda: next((row for row in self.wire() if row[:2] == ["chat", "draft-rule"]), None))
            address = trial["address"] | {"turn": trial["submission"]["turn"]}
            control = pointer | {"address": address}
            self.assertEqual(self.run_op("interrupt", "wizard_interrupt", control, result="failed"),
                             "control_unavailable")
            self.assertEqual(self.run_op("revoke", "wizard_revoke", control), {"revoked": True})
            (self.temp / "hold-draft").unlink()
            checked = self.check_trial(trial, "inspect-discarded")
            self.assertEqual(checked["stage"], "failed")
            self.assertEqual(checked["failure"]["transport"]["status"], "discarded")
            self.assertEqual(checked["failure"]["receipt"]["spent"], 1)
            self.assertNotIn("hash", checked)

    def test_starter_revoke_after_route_block(self):
        self.wizard_revoke_after_block(
            {"adapter": "starter", "release": "accepted", "routes": {"author": "fixture"}, "requirements": {}},
            {"route": "fixture"}, "route-return")

    def test_amount_rule_revoke_after_connection_block(self):
        self.wizard_revoke_after_block(
            {"adapter": "amount_rule", "release": "accepted",
             "routes": {"author": "fixture", "reviewer": "fixture", "generator": "fixture"},
             "requirements": {"goal": "Flag large expenses.", "threshold": 200,
                              "example": {"amount": 200, "result": "review"}}},
            {"connection": "fixture"}, "draft-rule")

    def wizard_revoke_after_block(self, requirements, block, label):
        hold = self.temp / "hold-draft"
        if label == "draft-rule":
            hold.touch()
        with self.run_host(console=True):
            self.run_op("authorize", "resume", {})
            created = self.run_op("draft", "wizard_create", requirements)
            pointer = {"draft": created["id"], "revision": 1}
            trial = self.run_op("start", "wizard_trial", pointer)
            self.wait(lambda: next((row for row in self.wire() if row[:2] == ["chat", label]), None))
            self.run_op("block", "settings", {"route_block": block | {"blocked": True}})
            address = trial["address"] | {"turn": trial["submission"]["turn"]}
            control = pointer | {"address": address}
            self.assertEqual(self.run_op("blocked-check", "wizard_check", pointer)["stage"], "running")
            for label_error, payload, code in (
                    ("wrong-generation", control | {"address": address | {"generation": address["generation"] + 1}}, "stale_address"),
                    ("wrong-turn", control | {"address": address | {"turn": "another-turn"}}, "stale_address"),
                    ("wrong-revision", control | {"revision": 2}, "stale_draft")):
                request = self.request(label_error, "wizard_revoke", payload)
                self.assertEqual(self.http("POST", "/api/v1/commands", request), (409, {"error": code}))
                self.assertEqual(self.http("GET", "/api/v1/commands/" + label_error),
                                 (404, {"error": "unknown_command"}))
            expired = self.request("expired", "wizard_revoke", control) | {"expires_at": 1}
            self.assertEqual(self.http("POST", "/api/v1/commands", expired),
                             (409, {"error": "invalid_deadline"}))
            self.assertEqual(self.run_op("interrupt", "wizard_interrupt", control, result="failed"),
                             "control_unavailable")
            command = self.request("revoke", "wizard_revoke", control)
            self.http("POST", "/api/v1/commands", command, disconnect=True)
            self.assertEqual(self.result("revoke"), {"revoked": True})
            status, replay = self.http("POST", "/api/v1/commands", command)
            self.assertEqual((status, replay["result"]), (200, {"revoked": True}))
            if label == "draft-rule":
                hold.unlink()
            else:
                (self.temp / "release-route-return").touch()
            checked = self.check_trial(trial, "finished-blocked")
            self.assertEqual(checked["stage"], "failed")
            self.assertEqual(checked["failure"]["transport"]["status"], "discarded")
            self.assertEqual(checked["failure"]["receipt"]["spent"], 1)
            self.assertIsNone(checked["failure"]["verification"])
            self.assertNotIn("hash", checked)
            previous = self.token
        with self.run_host(console=True):
            self.assertEqual(self.http("POST", "/api/v1/commands", command),
                             (403, {"error": "conversation_denied"}))
        with self.run_host(console=True, previous_token=previous):
            self.assertTrue(self.resumed)
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[0], 200)
            delayed = self.run_op("read-after-restart", "wizard_check", pointer)
            self.assertEqual(delayed["failure"], checked["failure"])
            self.run_op("unblock", "settings", {"route_block": block | {"blocked": False}})
            after = self.run_op("read-unblocked", "wizard_check", pointer)
            self.assertEqual(after["stage"], "failed")
            self.assertEqual(after["failure"], checked["failure"])
            self.assertEqual(self.run_op("reject-promotion", "wizard_approve", pointer | {"hash": "0" * 64},
                                         result="failed"), "draft_approval_required")
            self.assertEqual([row[1] for row in self.wire() if row[0] == "chat"], [label])

    def test_owner_workflow_stale_review_switch_and_replay(self):
        with self.run_host():
            status, html = self.http("GET", "/")
            self.assertEqual(status, 200)
            self.assertIn(b'id="events"', html)
            self.assertEqual(self.http("GET", "/api/v1/state", headers={"Host": "bad.invalid"})[0], 421)
            self.assertEqual(self.http("GET", "/../../host.json")[0], 404)
            self.assertEqual(self.http("GET", "/api/v1/events?after=99999")[0], 409)
            self.assertEqual(self.state()["inventory"], {"fixture": {"starter:local": 42}})
            self.run_op("resume", "resume", {})
            self.run_op("settings", "settings", {"quota_threshold": 4})
            a = self.opened("author-a", "route-return")
            b = self.opened("author-b", "route-control")
            old_command = self.request("one", "submit", {"address": a, "text": "", "mode": "queue"})
            self.http("POST", "/api/v1/commands", old_command, disconnect=True)
            sent = self.result("one")
            self.assertEqual(self.http("POST", "/api/v1/commands", old_command)[0], 200)
            self.assertEqual(self.http("POST", "/api/v1/commands", old_command | {"action": "pause"})[0], 409)
            self.run_op("two", "submit", {"address": b, "text": "", "mode": "queue"})
            self.wait(lambda: True if len([row for row in self.wire() if row[0] == "chat"]) == 2 else None)
            self.event(a["session"], "factory_reserved")
            self.event(b["session"], "factory_reserved")
            self.assertFalse(any(row[0] == "answer" for row in self.wire()))
            self.assertEqual(self.run_op("wrong-turn", "revoke", {"address": a}, result="failed"), "stale_address")
            self.run_op("pause", "pause", {})
            self.assertEqual(self.run_op("busy-release", "release", {
                "release": "accepted", "sha256": os.environ["FACTORY_RELEASE_SHA256"]},
                result="failed"), "release_requires_idle_pause")
            task = next(task for task in self.state()["tasks"] if task["task"] == "route-return")
            edited = self.run_op("edit", "edit", {"task": "route-return", "version": task["version"],
                                                 "criterion": {"kind": "route_queue", "queue": "returns"}})
            (self.temp / "release-route-return").touch()
            (self.temp / "release-route-control").touch()
            self.event(a["session"], "factory_verification", lambda data: data["verdict"] == "stale")
            proof = self.event(b["session"], "factory_verification", lambda data: data["verdict"] == "ready_for_review")
            packet = proof["data"]["packet_hash"]
            self.event(b["session"], "turn_finished")
            inspected = self.run_op("inspect", "inspect", {"address": b, "packet": packet})
            self.assertEqual(inspected["proposal"]["return"], "returns")
            self.run_op("review", "review", {"address": b, "packet": packet, "decision": "approved"})
            self.assertEqual(self.run_op("stale-review", "review", {
                "address": a, "packet": packet, "decision": "approved"}, result="failed"), "stale_task")
            self.run_op("resume-again", "resume", {})
            updated = self.run_op("reroute", "route", {"address": a, "task": "route-return",
                                                       "version": edited["version"]})
            self.assertGreater(updated["generation"], a["generation"])
            self.run_op("new-version", "submit", {"address": updated, "text": "", "mode": "queue"})
            self.event(a["session"], "factory_verification", lambda data: data["verdict"] == "ready_for_review")
            self.event(a["session"], "turn_finished", lambda data: data["status"] == "completed")
            self.run_op("stop", "pause", {})
            self.assertEqual(self.run_op("bad-release", "release", {"release": "accepted", "sha256": "0" * 64},
                                         result="failed"), "release_not_approved")
            selected = self.run_op("select", "release", {"release": "accepted",
                                                         "sha256": os.environ["FACTORY_RELEASE_SHA256"]})
            self.assertEqual(selected["release"]["release"]["version"], "1.0.1")
            self.assertFalse(selected["selection_changed"])
            self.assertEqual(sent["status"], "queued")
        calls = [row for row in self.wire() if row[0] == "chat"]
        self.assertEqual(len(calls), 3)
        with self.run_host():
            self.assertEqual(self.http("POST", "/api/v1/commands", old_command)[0], 200)
            replay = self.events()
            self.assertEqual([item["seq"] for item in replay["events"]],
                             list(range(1, replay["cursor"] + 1)))
        self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 3)

    def test_structured_criterion_controls_review_and_hint_is_turn_only(self):
        (self.temp / "release-route-return").touch()
        with self.run_host():
            self.run_op("resume", "resume", {})
            location = self.state()["locations"]
            self.assertEqual(location["installation"], "routes")
            self.assertEqual(location["product"], "routes/product")
            self.assertEqual(location["state"]["engine"], "routes/engine.sqlite")
            self.assertTrue((self.root / location["product"] / "factory.json").is_file())
            original = self.opened("original", "route-return")

            def submit(cid, address, hint=""):
                submitted = self.run_op(cid, "submit", {"address": address, "text": hint, "mode": "queue"})
                turn = submitted["turn"]

                def verdict():
                    events = [item["data"] for item in self.events()["events"] if item["type"] == "session"
                              and item["data"]["session"] == address["session"] and item["data"]["turn"] == turn]
                    if any(item["type"] == "turn_finished" for item in events):
                        return next((item["data"] for item in events if item["type"] == "factory_verification"), None)
                    return None

                return self.wait(verdict)

            initial = submit("first", original)
            self.assertEqual(initial["verdict"], "ready_for_review")
            packet = initial["packet_hash"]
            self.run_op("approve-original", "review", {"address": original, "packet": packet, "decision": "approved"})
            old_version = original["plan_version"]
            for label, data in (("free-text", {"goal": "Use refunds if appropriate"}),
                                ("unknown-type", {"criterion": {"kind": "free_text", "queue": "refunds"}}),
                                ("unsupported-queue", {"criterion": {"kind": "route_queue", "queue": "refunds"}})):
                self.assertEqual(self.run_op(label, "edit", {"task": "route-return", "version": old_version} | data,
                                             result="failed"), "invalid_criterion")
            current = next(row for row in self.state()["tasks"] if row["task"] == "route-return")
            self.assertEqual((current["version"], current["reserved"]), (old_version, 0))
            self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 1)
            self.assertEqual(current["criterion"]["allowed_queues"], ["billing", "returns"])
            updated = self.run_op("edit", "edit", {"task": "route-return", "version": old_version,
                                                   "criterion": {"kind": "route_queue", "queue": "billing"}})
            self.assertEqual((updated["criterion"]["topic"], updated["criterion"]["queue"]), ("return", "billing"))
            self.assertNotEqual(updated["version"], old_version)
            self.assertEqual(self.run_op("replay-old-review", "review", {
                "address": original, "packet": packet, "decision": "approved"}, result="failed"), "stale_task")
            revised = self.run_op("route", "route", {"address": original, "task": "route-return",
                                                    "version": updated["version"]})
            rejected = submit("old-answer", revised, "Prefer the old returns queue.")
            self.assertEqual(rejected["verdict"], "verification_failed")
            self.assertEqual(self.run_op("review-rejected", "review", {
                "address": revised, "packet": rejected["packet_hash"], "decision": "approved"
            }, result="failed"), "stale_review")
            observation = json.loads((self.temp / "handoff-route-return").read_text())
            self.assertEqual(observation["operator_hint"], "Prefer the old returns queue.")
            self.assertEqual(observation["criterion"]["queue"], "billing")
            self.assertNotIn("Prefer the old returns queue.", json.dumps(self.events()))

            (self.temp / "proposal-route-return").write_text("billing")
            accepted = submit("new-answer", revised)
            self.assertEqual(accepted["verdict"], "ready_for_review")
            inspected = self.run_op("inspect-new", "inspect", {"address": revised, "packet": accepted["packet_hash"]})
            baseline = json.loads((self.root / "routes/product/data/routes.json").read_text())
            candidate = inspected["proposal"]
            self.assertEqual(candidate, baseline | {"return": "billing"})
            data = inspected["evidence"]["evidence"]
            self.assertEqual(data["expected"], "billing")
            self.assertTrue(data["other_routes_preserved"])
            control = {"except_topic": "return", "unknown_topic": "unlisted"}
            original_control = {"routes": {"billing": "billing"}, "fallback": "general", "unknown_queue": "general"}
            for table, query, expected, field in ((baseline, "return", "general", "before"),
                                                   (candidate, "return", "billing", "after"),
                                                   (baseline, control, original_control, "baseline_control"),
                                                   (candidate, control, original_control, "control")):
                with self.subTest(field=field):
                    probe = self.product_probe(table, query)
                    self.assertEqual(probe.returncode, 0, probe.stderr.decode())
                    self.assertEqual(json.loads(probe.stdout), {"observed": expected})
                    self.assertEqual(data[field], expected)
            self.assertNotIn("operator_hint", json.loads((self.temp / "handoff-route-return").read_text()))
            self.assertEqual(self.run_op("approve-new", "review", {"address": revised,
                                                                  "packet": accepted["packet_hash"],
                                                                  "decision": "approved"})["decision"], "approved")
            reviewed = self.run_op("read-approved", "inspect", {"address": revised, "packet": accepted["packet_hash"]})
            self.assertEqual(reviewed["decision"]["value"], "approved")
            self.assertEqual(reviewed["evidence"], inspected["evidence"])

    def product_probe(self, table, query):
        return subprocess.run(
            [sys.executable, "-IB", str(SOURCE / "seed/product/verify.py"), "--probe"], cwd=self.temp,
            input=json.dumps({"input": query, "files": {"product/data/routes.json": json.dumps(table)}}).encode(),
            env={"HOME": str(self.temp), "TMPDIR": str(self.temp), "PATH": ""}, capture_output=True, timeout=5,
        )

    def test_unrunnable_candidate_cannot_be_reviewed(self):
        (self.temp / "release-route-return").touch()
        (self.temp / "proposal-route-return").write_text("refunds")
        with self.run_host():
            self.run_op("resume", "resume", {})
            address = self.opened("author", "route-return")
            self.run_op("invalid-candidate", "submit", {"address": address, "text": "", "mode": "queue"})
            check = self.event(address["session"], "factory_verification")["data"]
            self.event(address["session"], "turn_finished")
            self.assertEqual(check["verdict"], "verification_failed")
            self.assertEqual(self.run_op("approve-invalid", "review", {"address": address,
                             "packet": check["packet_hash"], "decision": "approved"}, result="failed"), "stale_review")
            self.assertEqual(self.run_op("inspect-invalid", "inspect", {"address": address,
                             "packet": check["packet_hash"]}, result="failed"), "stale_review")
        table = json.loads((self.root / "routes/product/data/routes.json").read_text()) | {"return": "refunds"}
        rejected = self.product_probe(table, "return")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(b"invalid topic or routing table", rejected.stderr)

    def test_saved_unsupported_criterion_stays_denied_after_restart(self):
        with sqlite3.connect(self.root / "routes/engine.sqlite") as db:
            db.execute("CREATE TABLE checkpoints (name TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("INSERT INTO checkpoints VALUES (?, ?)", ("@criterion:route-return", json.dumps({
                "number": 1, "queue": "refunds"
            })))
        for launch in (1, 2):
            with self.subTest(launch=launch), self.run_host():
                self.run_op(f"resume-{launch}", "resume", {})
                task = next(row for row in self.state()["tasks"] if row["task"] == "route-return")
                self.assertFalse(task["criterion"]["confirmed"])
                self.assertEqual(task["criterion"]["queue"], "refunds")
                self.assertEqual((task["attempts"], task["reserved"], task["spent"]), (0, 0, 0))
                self.assertEqual(self.run_op(f"denied-open-{launch}", "open", {"task": "route-return",
                    "version": task["version"], "role": "author"}, result="failed"), "admission_deny")
                if launch == 2:
                    corrected = self.run_op("replace", "edit", {"task": "route-return", "version": task["version"],
                                                                 "criterion": {"kind": "route_queue", "queue": "billing"}})
                    self.assertTrue(corrected["criterion"]["confirmed"])
                    self.opened("confirmed-open", task["task"])
        self.assertFalse(any(action == "chat" for action, _, _ in self.wire()))

    def test_existing_free_text_edit_requires_structured_confirmation(self):
        with sqlite3.connect(self.root / "routes/engine.sqlite") as db:
            db.execute("CREATE TABLE checkpoints (name TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("INSERT INTO checkpoints VALUES (?, ?)", ("@goal:route-return", json.dumps({
                "number": 1, "goal": "Choose a different route as needed."
            })))
        with self.run_host():
            self.run_op("resume", "resume", {})
            task = next(row for row in self.state()["tasks"] if row["task"] == "route-return")
            self.assertFalse(task["criterion"]["confirmed"])
            args = {"task": task["task"], "version": task["version"]}
            self.assertEqual(self.run_op("denied-open", "open", args | {"role": "author"}, result="failed"),
                             "admission_deny")
            self.assertFalse(any(action == "chat" for action, _, _ in self.wire()))
            updated = self.run_op("confirm", "edit", args | {"criterion": {"kind": "route_queue", "queue": "billing"}})
            self.assertTrue(updated["criterion"]["confirmed"])
            self.opened("confirmed-open", task["task"])

    def test_command_close_distinguishes_admitted_and_never_sent_operations(self):
        config = self.root / "host.json"
        settings = json.loads(config.read_text())
        asset = self.root / "future-ui.js"
        asset.write_text("export const entry = 'approved fixture';")
        settings["assets"] = {"/assets/future-ui.js": {
            "path": asset.name, "sha256": hashlib.sha256(asset.read_bytes()).hexdigest()}}
        config.write_text(json.dumps(settings))
        with self.run_host():
            self.assertEqual(self.http("GET", "/assets/future-ui.js"), (200, asset.read_bytes()))
            self.assertEqual(self.http("GET", "/operations.js"),
                             (200, (SOURCE / "apps/factory_host/operations.js").read_bytes()))
            self.assertEqual(self.http("GET", "/assets/host.json")[0], 404)
            request = self.request("unseen", "resume", {})
            marker = {"installation": request["installation"], "expires_at": request["expires_at"]}
            self.assertEqual(self.http("GET", "/api/v1/commands/unseen")[0], 404)
            self.assertEqual(self.http("POST", "/api/v1/commands/unseen/close", marker),
                             (409, {"error": "operation_window_open"}))
            marker["expires_at"] = time.time_ns() // 1_000_000 - 1
            code, closed = self.http("POST", "/api/v1/commands/unseen/close", marker)
            self.assertEqual((code, closed["status"]), (200, "not_admitted"))
            self.assertEqual(self.http("GET", "/api/v1/commands/unseen")[1], closed)
            self.assertEqual(self.http("POST", "/api/v1/commands", request), (409, {"error": "command_closed"}))

            admitted = self.request("seen", "resume", {})
            self.assertEqual(self.http("POST", "/api/v1/commands", admitted)[0], 202)
            self.result("seen")
            self.assertEqual(self.http("POST", "/api/v1/commands/seen/close", marker),
                             (409, {"error": "operation_binding_mismatch"}))
            marker["expires_at"] = admitted["expires_at"]
            self.assertEqual(self.http("POST", "/api/v1/commands/seen/close", marker)[1]["status"], "succeeded")

    def test_client_reload_observes_original_address_over_http(self):
        node = os.environ.get("FACTORY_TEST_NODE")
        if not node:
            self.skipTest("provide the approved isolated Node executable")
        with self.run_host():
            self.run_op("resume", "resume", {})
            address = self.opened("chat", "route-return", "conversation")
            draft = self.request("unused", "submit", {"address": address, "text": "private test note", "mode": "queue"})
            with subprocess.Popen([node, str(SELF.with_name("reconnect.mjs"))], cwd=self.temp, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env={"HOME": str(self.temp), "TMPDIR": str(self.temp), "PATH": ""}) as client:
                payload = json.dumps({"origin": self.origin, "token": self.token, "draft": draft}).encode()
                _, diagnostics = client.communicate(payload, timeout=15)
                self.assertEqual(client.returncode, 0, diagnostics.decode())
            self.event(address["session"], "answer")
            self.assertEqual([label for action, label, _ in self.wire() if action == "chat"], ["private test note"])

    def test_restart_reads_original_turn_and_recovers_without_another_call(self):
        (self.temp / "cut-route-return").touch()
        (self.temp / "release-route-return").touch()
        with self.run_host():
            self.run_op("resume", "resume", {})
            address = self.opened("author", "route-return")
            submission = self.run_op("issue", "submit", {"address": address, "text": "", "mode": "queue"})
            original = address | {"turn": submission["turn"]}
            self.event(address["session"], "turn_finished", lambda data: data["status"] == "delivery_unknown")
            self.event(address["session"], "factory_receipt", lambda data: data["spent"] is None)
            proof = json.loads((self.temp / "actual-receipt").read_text())
        with self.run_host():
            old = self.wait(lambda: next((s for s in self.state()["sessions"] if s["session"] == address["session"]),
                                         None))
            self.assertEqual(old["status"], "detached")
            data = {"address": original, "response": proof, "spent": 1, "confirmed": False}
            self.assertEqual(self.run_op("unconfirmed", "recover", data, result="failed"),
                             "confirmed_receipt_required")
            data.update(confirmed=True)
            recovered = self.run_op("recover", "recover", data)
            packet = recovered["verification"]["packet_hash"]
            self.assertEqual(recovered["verification"]["verdict"], "ready_for_review")
            again = self.run_op("recover-again", "recover", data)
            self.assertEqual(again["receipt"]["spent"], 1)
            self.run_op("approve", "review", {"address": address, "packet": packet, "decision": "approved"})
            usage = self.wait(lambda: next((row for row in self.state()["tasks"]
                                           if row["task"] == "route-return" and row["latest"] == "approved"), None))
            self.assertEqual((usage["attempts"], usage["spent"], usage["reserved"]), (1, 1, 0))
        self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 1)

    def test_unattested_token_role_fails_before_generation(self):
        config = self.root / "host.json"
        body = json.loads(config.read_text())
        project = body["installations"]["routes"]
        project["roles"]["author"]["requires"] = ["structured_output", "token_budget"]
        project["policy"]["author"].update(spend_unit="tokens", reserve=10)
        config.write_text(json.dumps(body))
        product = self.root / "routes/product/factory.json"
        spec = json.loads(product.read_text())
        spec["limits"]["spend_unit"] = "tokens"
        product.write_text(json.dumps(spec))
        with self.run_host():
            self.run_op("resume", "resume", {})
            version = self.state()["tasks"][0]["version"]
            error = self.run_op("open", "open", {"role": "author", "task": "route-return", "version": version},
                                result="failed")
            self.assertEqual(error, "capability_unavailable")
        self.assertEqual([row[0] for row in self.wire()], ["tags"])

    def test_two_installations_and_feed_delivery_latency(self):
        import shutil

        config_path = self.root / "host.json"
        settings = json.loads(config_path.read_text())
        shutil.copytree(self.root / "routes", self.root / "second")
        second_work = self.temp / "second-peer"
        second_work.mkdir()
        second_peer = self.enterContext(process([SELF, "peer"], second_work))
        endpoint = ready(second_peer)["url"]
        original = settings["installations"]["routes"]
        settings["installations"]["second"] = dict(original, directory="second",
                                                  http={"fixture": original["http"]["fixture"] | {"url": endpoint}})
        config_path.write_text(json.dumps(settings))
        with self.run_host():
            self.run_op("left-resume", "resume", {})
            self.run_op("right-resume", "resume", {}, name="second")
            a = self.opened("chat-left", "route-return", "conversation")
            b = self.opened("chat-right", "route-return", "conversation", "second")
            self.assertEqual(self.run_op("foreign", "submit", {"address": b, "text": "private", "mode": "queue"},
                                         result="failed"), "unknown_session")
            cutoff = self.request("expired", "pause", {})
            self.assertEqual(self.http("POST", "/api/v1/commands", cutoff | {"expires_at": 1})[0], 409)
            cursor, samples = 0, []
            for i in range(20):
                name, address = ("routes", a) if i % 2 == 0 else ("second", b)
                label = f"message-{i}"
                self.run_op(label, "submit", {"address": address, "text": label, "mode": "queue"}, name=name)
                matched = False
                until = time.monotonic() + 5
                while not matched and time.monotonic() < until:
                    time.sleep(0.15)
                    page = self.events(cursor, wait=500)
                    self.assertEqual([row["seq"] for row in page["events"]], list(range(cursor + 1, page["cursor"] + 1)))
                    cursor = page["cursor"]
                    for row in page["events"]:
                        event = row["data"]
                        if row["type"] == "session" and event["type"] == "answer":
                            self.assertEqual((row["installation"], event["session"], event["data"]["text"]),
                                             (name, address["session"], "reply " + label))
                            completed = next(ts for kind, target, ts in self.wire(second_work if name == "second" else None)
                                             if kind == "answer" and target == label)
                            samples.append(time.time_ns() // 1_000_000 - completed)
                            matched = True
                self.assertTrue(matched)
            p95 = sorted(samples)[18]
            print(f"Fixture answer to screen feed p95: {p95} ms over {len(samples)} turns")
            self.assertLess(p95, 5000)
            for work in (self.temp, second_work):
                self.assertEqual(sum(row[0] == "tags" for row in self.wire(work)), 1)

    def test_route_options_inheritance_receipts_and_restart(self):
        (self.temp / "dual-model").touch()
        config = self.root / "host.json"
        body = json.loads(config.read_text())
        spec = body["installations"]["routes"]
        for route, model in (("alternate", "review:local"), ("missing", "absent:local"),
                             ("cloud", "unapproved:cloud")):
            spec["routes"][route] = {"connection": "fixture", "model": model}
            spec["roles"]["author"]["routes"].append(route)
        spec["roles"]["conversation"]["routes"].append("alternate")
        config.write_text(json.dumps(body))

        def catalog():
            code, body = self.http("GET", "/api/v1/routes")
            self.assertEqual(code, 200)
            return body["installations"][0]

        def select(cid, scope, route, **fields):
            return self.run_op(cid, "settings", {"route_selection": {"scope": scope, "route": route} | fields})

        with self.run_host():
            self.assertEqual(self.http("GET", "/api/v1/routes", headers={"Authorization": ""})[0], 401)
            self.run_op("resume", "resume", {})
            self.assertEqual(catalog()["roles"]["author"]["missing"]["reason"], "ollama_model_unavailable")
            self.assertEqual(catalog()["roles"]["author"]["cloud"]["reason"], "ollama_cloud_model")
            old = self.opened("pinned", "route-return")
            self.assertEqual(catalog()["effective"]["route-return"]["roles"]["author"]["source"], "configured")
            select("install-alt", "installation", "alternate")
            self.assertEqual(catalog()["effective"]["route-return"]["roles"]["author"]["source"], "installation")
            select("role-fixture", "role", "fixture", role="author")
            task = catalog()["effective"]["route-return"]
            self.assertEqual(task["roles"]["author"]["source"], "role")
            select("task-alt", "task", "alternate", role="author", task="route-return", task_version=task["version"])
            self.assertEqual(catalog()["effective"]["route-return"]["roles"]["author"]["source"], "task")
            self.assertEqual(self.run_op("wrong-allowlist", "settings", {"route_selection":
                             {"scope": "role", "role": "conversation", "route": "missing"}}, result="failed"),
                             "route_denied")
            self.assertEqual(self.run_op("deny-missing", "submit",
                             {"address": old, "text": "", "mode": "queue", "route": "missing"}, result="failed"),
                             "ollama_model_unavailable")
            self.assertEqual([row[0] for row in self.wire()], ["tags"])
            stale = self.request("stale-edit-choice", "settings", {"route_selection":
                                 {"scope": "task", "role": "author", "task": "route-return",
                                  "task_version": task["version"], "route": "fixture"}})
            current = self.run_op("edit-goal", "edit", {"task": "route-return", "version": task["version"],
                                  "criterion": {"kind": "route_queue", "queue": "billing"}})
            self.assertEqual(self.http("POST", "/api/v1/commands", stale)[0], 409)
            stale["version"] = self.state()["control"]["version"]
            self.assertEqual(self.http("POST", "/api/v1/commands", stale)[0], 202)
            self.assertEqual(self.result("stale-edit-choice", "failed"), "stale_task")
            self.assertEqual(catalog()["effective"]["route-return"]["roles"]["author"]["source"], "role")
            self.assertNotEqual(current["version"], task["version"])

            a = self.opened("pinned-after-edit", "route-return")
            self.assertEqual(self.wait(lambda: next((s for s in self.state()["sessions"]
                             if s["session"] == a["session"]), None))["route"], "fixture")
            (self.temp / "proposal-route-return").write_text("billing")
            payload = {"address": a, "text": "", "mode": "queue", "route": "alternate"}
            command = self.request("one-shot", "submit", payload)
            self.http("POST", "/api/v1/commands", command, disconnect=True)
            turn = self.result("one-shot")
            self.assertEqual(turn["route"], "alternate")
            self.event(a["session"], "factory_reserved")
            self.assertEqual(self.event(a["session"], "turn_started")["data"]["model"], "review:local")
            select("restore-role-inheritance", "role", None, role="author")
            self.run_op("block-connection", "settings", {"route_block": {"connection": "fixture", "blocked": True}})
            blocked = catalog()
            self.assertEqual(blocked["roles"]["author"]["alternate"]["reason"], "route_revoked")
            (self.temp / "release-route-return").touch()
            self.event(a["session"], "factory_verification", lambda d: d["verdict"] == "ready_for_review")
            self.event(a["session"], "turn_finished")
            self.assertEqual(self.event(a["session"], "confirmed")["data"]["model"], "review:local")
            self.assertEqual(self.event(a["session"], "factory_receipt")["data"]["spent"], 1)
            self.assertEqual(self.run_op("blocked-next", "submit", {"address": a, "text": "", "mode": "queue"},
                                         result="failed"), "route_revoked")
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[1]["result"], turn)
            self.assertEqual(len([row for row in self.wire() if row[0] == "tags"]), 1)
            self.assertEqual(len([row for row in self.wire() if row[0] == "chat"]), 1)
        with self.run_host():
            self.assertEqual(self.http("POST", "/api/v1/commands", command)[1]["result"], turn)
            self.assertEqual(catalog()["blocked_connections"], ["fixture"])
            prior = self.wait(lambda: next((item for item in self.state()["sessions"]
                                            if item["session"] == a["session"]), None))
            self.assertEqual((prior["status"], prior["route"]), ("detached", "fixture"))
            self.run_op("unblock", "settings", {"route_block": {"connection": "fixture", "blocked": False}})
            newer = self.opened("reopen-explicit", "route-return")
            self.assertEqual(self.event(newer["session"], "session_opened")["data"]["route"], "alternate")
            task, = [task for task in self.state()["tasks"] if task["task"] == "route-return"]
            self.assertEqual((task["attempts"], task["spent"]), (1, 1))
            self.assertEqual(len([row for row in self.wire() if row[0] == "tags"]), 2)
            edit = self.request("racing-edit", "edit", {"task": "route-return", "version": task["version"],
                                "criterion": {"kind": "route_queue", "queue": "returns"}})
            choose = self.request("racing-choice", "settings", {"route_selection":
                                  {"scope": "task", "role": "author", "task": "route-return",
                                   "task_version": task["version"], "route": "fixture"}})
            self.assertEqual(edit["version"], choose["version"])
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(self.http, "POST", "/api/v1/commands", request) for request in (edit, choose)]
                responses = [future.result() for future in futures]
            terminal = []
            for status, body in responses:
                if status == 202:
                    command_id = body["id"]
                    body = self.wait(lambda: (lambda row: row if row["status"] != "accepted" else None)(
                        self.http("GET", "/api/v1/commands/" + command_id)[1]))
                    terminal.append(body.get("error", body["status"]))
                else:
                    self.assertEqual(status, 409)
                    terminal.append(body["error"])
            self.assertCountEqual(terminal, ["succeeded", "stale_project"])

    def test_route_options_native_level_and_new_session_boundary(self):
        config, body, spec = self.native_config()
        spec["routes"]["custom-medium"] = {"connection": "native", "model": "fixture/custom@2026",
                                           "reasoning": "medium"}
        spec["routes"]["hidden"] = {"connection": "native", "model": "fixture-hidden"}
        spec["routes"]["custom-low"] = spec["routes"]["custom-medium"] | {"reasoning": "low"}
        spec["roles"]["native"] = {"routes": ["fixture", "native", "custom-medium", "hidden", "custom-low"],
                                   "default": "fixture"}
        config.write_text(json.dumps(body))
        workspace = self.root / "routes"
        (workspace / "route-options").touch()
        with self.run_host():
            self.run_op("resume", "resume", {})
            old = self.opened("original-context", "route-return", role="native")
            self.run_op("local-message", "submit", {"address": old, "text": "previous local context",
                                                   "mode": "queue"})
            self.event(old["session"], "turn_finished")
            self.assertEqual(self.run_op("reject-cross-provider", "submit", {"address": old, "text": "do not share",
                             "mode": "queue", "route": "custom-medium"}, result="failed"), "new_session_required")
            self.assertFalse((workspace / "native-selections").exists())
            catalog = self.http("GET", "/api/v1/routes")[1]["installations"][0]
            self.assertEqual(catalog["roles"]["native"]["custom-medium"]["validation"], "at_dispatch")
            self.assertEqual(catalog["catalog"]["routes"]["custom-medium"]["reasoning"], "medium")
            task = next(row for row in self.state()["tasks"] if row["task"] == "route-return")
            choice = {"role": "native", "task": "route-return", "version": task["version"]}
            native = self.run_op("explicit-native-session", "open", choice | {"route": "native"})
            self.run_op("next-native-level", "submit", {"address": native, "text": "explicit new message",
                                                       "mode": "queue", "route": "custom-medium"})
            self.event(native["session"], "turn_finished", lambda data: data["status"] == "completed")
            self.assertEqual(self.event(native["session"], "confirmed",
                                        lambda d: d.get("model") == "fixture/custom@2026")["data"][
                             "reasoning_advertised"], "medium")
            low = self.run_op("unsupported-level", "open", choice | {"route": "custom-low"})
            self.run_op("low-submit", "submit", {"address": low, "text": "unsupported", "mode": "queue"})
            self.assertEqual(self.event(low["session"], "turn_finished")["data"]["reason"], "reasoning_unavailable")
            denied = self.run_op("hidden-session", "open", choice | {"route": "hidden"})
            self.run_op("hidden-at-dispatch", "submit", {"address": denied, "text": "hidden", "mode": "queue"})
            self.assertEqual(self.event(denied["session"], "turn_finished")["data"]["reason"], "model_unavailable")
            self.assertEqual([json.loads(line) for line in (workspace / "native-selections").read_text().splitlines()],
                             [{"model": "fixture/custom@2026", "effort": "medium",
                               "prompt": {"message": "explicit new message", "context": ""}}])
            self.assertEqual([row[1] for row in self.wire() if row[0] == "chat"], ["previous local context"])
            self.assertEqual(len([row for row in self.wire() if row[0] == "tags"]), 1)

    def native_config(self):
        config = self.root / "host.json"
        body = json.loads(config.read_text())
        spec = body["installations"]["routes"]
        peer_path = repr(str(SOURCE / "apps/factory_sessions/tests/peer.py"))
        source = """from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from apps.factory_host.setup import Starter
from apps.factory_sessions.agents import Agent

adapter = Starter

def connections(directory):
    @contextmanager
    def fixture(workspace):
        with subprocess.Popen([sys.executable, "-IB", PEER_PATH, "codex"], cwd=workspace,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"HOME": str(workspace), "TMPDIR": str(workspace), "PATH": ""}) as child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=2)

    return {"native": Agent("codex", directory, fixture, timeout=8, model_provider="fixture-provider")}
""".replace("PEER_PATH", peer_path)
        bridge = self.root / "native-fixture.py"
        bridge.write_text(source)
        spec["bridge"] = {"path": bridge.name, "sha256": hashlib.sha256(bridge.read_bytes()).hexdigest()}
        spec["routes"]["native"] = {"connection": "native", "model": "fixture-codex", "reasoning": "high"}
        spec["roles"]["native"] = {"routes": ["native"], "default": "native"}
        spec["policy"]["native"] = {"submit": True, "factory": False}
        return config, body, spec

    def test_approved_native_fixture_has_addressed_interrupt(self):
        config, body, _ = self.native_config()
        config.write_text(json.dumps(body))
        with self.run_host():
            self.run_op("resume", "resume", {})
            a = self.opened("native", "route-return", role="native")
            turn = self.run_op("turn", "submit", {"address": a, "text": "interrupt", "mode": "queue"})
            active = a | {"turn": turn["turn"]}
            self.event(a["session"], "text")
            self.run_op("interrupt", "interrupt", {"address": active})
            self.event(a["session"], "command", lambda data: data["id"] == "interrupt"
                       and data["status"] == "accepted")
            (self.root / "routes/codex-terminal").touch()
            self.event(a["session"], "turn_finished", lambda data: data["status"] == "interrupted")


if __name__ == "__main__" and sys.argv[-1] == "peer":
    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), flush=True)
        server.serve_forever()
