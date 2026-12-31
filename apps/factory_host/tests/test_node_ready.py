"""Exercise the ready controller through the live loopback owner API."""

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_host as harness


SOURCE = harness.SOURCE
SELF = Path(__file__).resolve()
TOOLS = ("FACTORY_NODE_BASE_BIN", "FACTORY_NODE_TARGET_BIN")
BOOT = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"
RELEASE = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"


def restrict_loopback():
    def audit(event, args):
        if event in ("socket.bind", "socket.connect"):
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):
                raise PermissionError("test sockets are restricted to loopback")
        if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "::1", None):
            raise PermissionError("test name resolution is restricted to loopback")

    sys.addaudithook(audit)


def seed_decline(root, bootstrap, archive):
    sys.path.insert(0, str(SOURCE / "examples/node-migration"))
    from node_migration import register

    with register(root, bootstrap_path=bootstrap, release_path=archive) as service:
        def run(action, **fields):
            return service.dispatch(action, fields, actor="demo-owner" if action == "decide-pair" else "demo-operator")

        run("decide-pair", campaign=run("discover")["id"], decision="approved")
        original_send = service.engine.adapter.send
        source = root / "projects/clean/package.json"
        before = source.read_bytes()

        def drift(intent, artifact):
            source.write_bytes(before.replace(b"A fictional project", b"A test drift"))
            try:
                return original_send(intent, artifact)
            finally:
                source.write_bytes(before)

        service.engine.adapter.send = drift
        pilot, = run("cycle")["projects"]
        assert pilot["status"] == "retry_required"
        print(json.dumps(pilot), flush=True)


def seed_pending(root, bootstrap, archive):
    sys.path.insert(0, str(SOURCE / "examples/node-migration"))
    from node_migration import register

    def lose_receipt():
        raise TimeoutError("fixture lost the acknowledgement after local acceptance")

    with register(root, bootstrap_path=bootstrap, release_path=archive) as service:
        service.inbox.after_accept = lose_receipt
        try:
            service.dispatch("cycle", {}, actor="demo-operator")
        except TimeoutError:
            intent, = service.pending_receipts()
            print(json.dumps(intent), flush=True)
        else:
            raise AssertionError("expected a pending intent")


def node_worker_child(parent, matches):
    def children(pid):
        result = subprocess.run(["/usr/bin/pgrep", "-P", str(pid)], capture_output=True)
        return [int(value) for value in result.stdout.split()]

    def args(pid):
        return subprocess.run(["/bin/ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True).stdout

    for worker in children(parent):
        if "node_native.py" in args(worker):
            for child in children(worker):
                if matches(args(child)):
                    return child
    return None


def replay_ci(path, scratch, base_bin, target_bin):
    sys.path.insert(0, str(SOURCE / "examples/node-migration"))
    from fixtures import project
    from migration import check, declarations, revision
    from support import Runner, Tool

    runner = Runner(scratch)
    base = Tool(base_bin.parent, "22.24.0", "10.9.9")
    target = Tool(target_bin.parent, "24.24.0", "11.21.3")
    packages = json.loads(path.read_text())
    results = {}
    for package in packages:
        fixture = package["plan"]["project"]["fixture"]
        original = project(fixture)
        proposal = package["proposal"]
        assert revision(original) == proposal["source_revision"]
        updated = original | {name: body.encode() for name, body in proposal["replacements"].items()}
        assert updated["test.cjs"] == original["test.cjs"]
        switched = declarations(original, fixture, (base.node, base.npm), (target.node, target.npm))
        results[fixture] = [check(runner, base, original, fixture), check(runner, target, switched, fixture),
                            check(runner, target, updated, fixture)]
    print(json.dumps(results), flush=True)


class ReadyTests(unittest.TestCase):
    http = harness.HostTests.http
    state = harness.HostTests.state
    request = harness.HostTests.request

    def setUp(self):
        if not all(os.environ.get(name) for name in harness.RELEASE_SETTINGS):
            self.skipTest("provide the approved Factory bootstrap and release")
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.temp / "instance"
        peer = self.enterContext(harness.process([SELF, "peer-fixture"], self.temp))
        self.endpoint = harness.ready(peer)["url"]
        self.ids = 0

    def initialize(self, tools=()):
        bootstrap = os.environ["FACTORY_BOOTSTRAP"]
        archive = os.environ["FACTORY_RELEASE"]
        args = ["init", self.root, "--bootstrap", bootstrap, "--bootstrap-sha", BOOT,
                "--release", archive, "--release-sha", RELEASE, "--fixture-url", self.endpoint]
        if tools:
            args += ["--node-base-bin", tools[0], "--node-target-bin", tools[1]]
        with harness.process(args, self.temp, launcher=True) as child:
            self.assertEqual(child.wait(timeout=15), 0, child.stderr.read().decode())

    @contextmanager
    def host(self, *, gate_cycles=False):
        mode = "serve-cycle-fixture" if gate_cycles else "serve-fixture"
        with harness.process([SELF, mode, self.root], self.temp) as host:
            startup = harness.ready(host)
            self.origin = startup["address"]
            self.token = None
            self.assertEqual(self.http("GET", "/api/v1/state")[0], 401)
            self.assertEqual(self.http("POST", "/api/v1/pair", {"code": startup["pairing_code"]},
                                       headers={"Origin": "http://bad.invalid"})[0], 403)
            status, pair = self.http("POST", "/api/v1/pair", {"code": startup["pairing_code"]})
            self.assertEqual(status, 201)
            self.token = pair["token"]
            try:
                yield host
            finally:
                if gate_cycles:
                    host.stdin.close()

    def wait(self, getter, timeout=100):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = getter()
            if value:
                return value
            time.sleep(0.1)
        self.fail("observation timed out")

    def command(self, action, args, installation="routes", *, outcome="succeeded", cid=None, disconnect=False):
        self.ids += 1
        cid = cid or "ready-test-" + str(self.ids)
        request = self.request(cid, action, args, installation)
        response = self.http("POST", "/api/v1/commands", request, disconnect=disconnect)
        if disconnect:
            return cid
        self.assertEqual(response[0], 202, response)
        result = self.wait(lambda: self.terminal(cid))
        self.assertEqual(result["status"], outcome, result)
        return result.get("result") if outcome == "succeeded" else result["error"]

    def terminal(self, cid):
        code, result = self.http("GET", "/api/v1/commands/" + cid)
        return result if code == 200 and result["status"] != "accepted" else None

    def install(self, projects):
        row = self.command("wizard_install_ready", {"adapter": "node_migration", "catalog": "offline-node-fixtures",
                                                   "projects": projects})
        name = row["id"]
        self.wait(lambda: self.status(name))
        return name

    def status(self, name):
        return self.state(name)["status"]

    def catalogue(self):
        code, wizard = self.http("GET", "/api/v1/wizard")
        self.assertEqual(code, 200)
        self.assertEqual(wizard["templates"][0]["adapters"], ["starter", "amount_rule"])
        ready, = wizard["ready"]["adapters"]
        return ready

    def native(self):
        if not all(os.environ.get(key) for key in TOOLS):
            self.skipTest("provide both verified Node bin directories")
        self.initialize([os.environ[key] for key in TOOLS])

    def operations_on_disk(self, name, count):
        db = self.root / name / "team-inbox.sqlite3"
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as local:
            rows = local.execute("SELECT operation FROM inbox").fetchall()
        return rows if len(rows) == count else None

    def assert_no_model(self):
        entries = [json.loads(line) for line in (self.temp / "wire").read_text().splitlines()]
        self.assertTrue(entries)
        self.assertTrue(all(event[0] == "tags" for event in entries))

    def journal_value(self, root, key):
        with sqlite3.connect((root / "journal.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT value FROM journal WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def replay_handoffs(self, delivered):
        path = self.temp / "delivered.json"
        path.write_text(json.dumps(delivered))
        with harness.process([SELF, "replay-ci", path, self.temp, *(os.environ[name] for name in TOOLS)],
                             self.temp) as check:
            self.assertEqual(check.wait(timeout=90), 0, check.stderr.read().decode())
            rows = json.loads(check.stdout.read())
        self.assertEqual(set(rows), {"clean", "boolean"})
        for checks in rows.values():
            self.assertEqual([(item["actual"]["node"], item["actual"]["npm"]) for item in checks],
                             [("22.24.0", "10.9.9"), ("24.24.0", "11.21.3"), ("24.24.0", "11.21.3")])
            self.assertEqual([item["npm_ci"] for item in checks], ["passed"] * 3)
            self.assertEqual(checks[2]["cases"], {"primary behavior": True, "neighboring behavior": True})
        self.assertEqual([item["result"] for item in rows["clean"]], ["passed"] * 3)
        self.assertEqual([item["result"] for item in rows["boolean"]], ["passed", "failed", "passed"])
        self.assertEqual(rows["boolean"][1]["failure"], "util-is-boolean")

    def publish(self, root, sequence):
        with harness.process([SOURCE / "examples/node-migration/mirror.py", "--root", root,
                              "--source", root / "catalog", "--provider", "fixture-release-publisher",
                              "--sequence", sequence, "--observed-on", time.strftime("%Y-%m-%d")],
                             self.temp) as publication:
            self.assertEqual(publication.wait(timeout=10), 0, publication.stderr.read().decode())

    def publication(self, name, sequence):
        item = self.status(name)
        return item if item and item["campaign"].get("mirror", {}).get("sequence") == sequence else None

    def test_catalogue_without_native_registration_keeps_starter_available(self):
        self.initialize()
        with self.host():
            entry = self.catalogue()
            self.assertFalse(entry["available"])
            self.assertIn(entry["reason"], ("approved_node_bundles_required", "macos_arm64_seatbelt_required"))
            self.assertEqual(self.state()["id"], "routes")
            request = self.request("unregistered", "wizard_install_ready",
                                   {"adapter": "node_migration", "catalog": "offline-node-fixtures", "projects": ["clean"]})
            self.assertEqual(self.http("POST", "/api/v1/commands", request)[0], 403)

    def test_http_one_approval_continues_after_disconnect_and_rechecks_scope(self):
        self.native()
        with self.host():
            self.assertTrue(self.catalogue()["available"], self.catalogue())
            denied = self.command("wizard_install_ready", {"adapter": "node_migration", "catalog": "offline-node-fixtures",
                                                           "projects": ["clean", "number"]}, outcome="failed")
            self.assertEqual(denied, "node_scope_denied")
            first = self.install(["clean", "baseline", "dependency", "boolean", "current"])
            second = self.install(["clean", "current"])
            root = self.root / first
            initial = self.status(first)
            self.assertEqual(initial["campaign"]["mirror"]["provider"], "fixture-release-publisher")
            self.assertEqual(initial["campaign"]["releases"]["target"]["actual"]["npm"], "11.21.3")
            self.assertEqual(initial["campaign"]["scope"][0]["base"]["node"], "22.24.0")
            self.assertIsNone(initial["campaign"]["decision"])
            (root / "projects/dependency/.github/workflows/ci.yml").unlink()
            self.assertEqual(self.command("node_approve", {"campaign": "old"}, first, outcome="failed"), "stale_campaign")
            self.assertEqual(self.http("POST", "/api/v1/commands",
                                      self.request("fake-review", "review", {"decision": "approved"}, first))[0], 202)
            self.assertEqual(self.result_for_failure("fake-review"), "operation_denied")
            approval_id = "one-pair-approval"
            approval = self.request(approval_id, "node_approve", {"campaign": initial["campaign"]["id"]}, first)
            self.http("POST", "/api/v1/commands", approval, disconnect=True)
            # With every HTTP connection closed, inspect the real inbox until the later wave arrives.
            self.wait(lambda: self.operations_on_disk(first, 2))
            self.assertEqual(self.terminal(approval_id)["status"], "succeeded")
            self.assertEqual(self.http("POST", "/api/v1/commands", approval)[0], 200)
            done = self.wait(lambda: self.state(first) if self.state(first)["phase"] == "complete" else None)
            self.assertEqual([[item["status"] for item in wave] for wave in done["status"]["waves"]],
                             [["delivered"], ["baseline_failed", "isolated_scope_refused"], ["delivered", "already_current"]])
            self.assertEqual(self.status(second)["local_operations"], [])
            self.assertIsNone(self.status(second)["campaign"]["decision"])
            operations = set(done["status"]["local_operations"])
            delivered = [self.command("node_handoff", {"operation": op}, first) for op in operations]
            self.assertEqual({p["reviewer"]["reviewer"] for p in delivered}, {"fixture-independent-reviewer"})
            self.assertTrue(all(p["verification"]["outcome"] == "passed" for p in delivered))
            self.assertEqual(self.command("node_handoff", {"operation": next(iter(operations))}, second,
                                          outcome="failed"), "local_operation_not_found")
            self.assertEqual(self.http("POST", "/api/v1/commands", self.request(
                "skip-pilot", "deliver", {"task": "forged", "packet_hash": "forged"}, first))[0], 403)
            self.assertEqual([row["id"] for row in self.http("GET", "/api/v1/routes")[1]["installations"]], ["routes"])
            self.replay_handoffs(delivered)

        # Edit the trusted fixture input while the host is stopped. The old receipt stays in history.
        config = root / "instance.json"
        data = json.loads(config.read_text())
        data["projects"][0]["team"] = "demo-replacement-team"
        config.write_text(json.dumps(data))
        with self.host():
            landed = self.wait(lambda: self.status(first))
            self.assertIsNone(landed["campaign"]["decision"])
            self.assertEqual(landed["waves"][0][0]["status"], "queued")
            self.assertEqual(set(landed["local_operations"]), operations)
            self.command("node_approve", {"campaign": landed["campaign"]["id"]}, first)
            self.wait(lambda: self.operations_on_disk(first, 3))
            self.publish(root, 2)
            refreshed = self.wait(lambda: self.publication(first, 2))
            self.assertEqual(refreshed["campaign"]["id"], landed["campaign"]["id"])
            self.assertEqual(refreshed["campaign"]["decision"]["value"], "approved")
            self.assertEqual(len(refreshed["local_operations"]), 3)
            # Use the trusted product publisher to replace the mirror with a different catalogue.
            index = root / "catalog/node-index.json"
            records = json.loads(index.read_text())
            index.write_text(json.dumps([records[1] | {"version": "v24.24.1"}, *records]))
            self.publish(root, 3)
            changed = self.wait(lambda: self.publication(first, 3))
            self.assertIsNone(changed["campaign"]["decision"])
            self.assertIn("24.24.1", changed["campaign"]["releases"]["latest_catalog_lts_without_tool"])
            self.assertEqual(len(changed["local_operations"]), 3)
            metadata = root / "catalog/npm-metadata.json"
            registry = json.loads(metadata.read_text())
            registry["dist-tags"]["latest"] = "99.1.0"
            metadata.write_text(json.dumps(registry))
            self.publish(root, 4)
            blocked = self.wait(lambda: self.publication(first, 4))
            self.assertTrue(blocked["campaign"]["blockers"])
            self.assertEqual(self.state(first)["last_usable_publication"]["sequence"], 3)
            self.command("node_revoke", {"campaign": blocked["campaign"]["id"]}, first)
            self.assertTrue(self.state(first)["control"]["revoked"])
            self.assertEqual(self.command("node_approve", {"campaign": blocked["campaign"]["id"]}, first,
                                          outcome="failed"), "node_exercise_revoked")
        with self.host():
            self.wait(lambda: self.publication(first, 4))
            self.assertEqual(self.state(first)["phase"], "revoked")
            self.assertEqual(self.state(first)["last_usable_publication"]["sequence"], 3)
            self.assertEqual(len(self.status(first)["local_operations"]), 3)
            self.assert_no_model()

    def result_for_failure(self, cid):
        result = self.wait(lambda: self.terminal(cid))
        self.assertEqual(result["status"], "failed")
        return result["error"]

    def test_authoritative_decline_can_be_retried_after_host_restart(self):
        self.native()
        with self.host():
            name = self.install(["clean", "current"])
        root = self.root / name
        with harness.process([SELF, "seed-decline", root, os.environ["FACTORY_BOOTSTRAP"],
                              os.environ["FACTORY_RELEASE"]], self.temp) as probe:
            self.assertTrue(select.select([probe.stdout], [], [], 100)[0], "decline fixture did not finish")
            line = probe.stdout.readline()
            self.assertTrue(line, probe.stderr.read().decode() if not line else "")
            decline = json.loads(line)
            self.assertEqual(probe.wait(timeout=10), 0)
        effect = decline["effect"]["intent"]
        with self.host():
            old = self.wait(lambda: self.status(name))
            self.assertEqual(old["waves"][0][0]["status"], "retry_required")
            self.assertEqual(old["waves"][1][0]["status"], "queued")
            self.assertEqual(old["local_operations"], [])
            fields = {"campaign": old["campaign"]["id"], "task": decline["task"]}
            self.assertEqual(self.command("node_retry", fields | {"operation": "unknown"}, name,
                                          outcome="failed"), "unconfirmed_decline")
            self.command("node_retry", fields | {"operation": effect["operation_id"]}, name, disconnect=True)
            self.wait(lambda: self.operations_on_disk(name, 1))
            final = self.wait(lambda: self.status(name) if self.state(name)["phase"] == "complete" else None)
            self.assertEqual(final["campaign"]["id"], old["campaign"]["id"])
            operation, = final["local_operations"]
            self.assertNotEqual(operation, effect["operation_id"])
            package = self.command("node_handoff", {"operation": operation}, name)
            self.assertNotEqual(package["packet"]["packet_hash"], effect["packet_hash"])
            self.assertEqual(package["reviewer"]["reviewer"], "fixture-independent-reviewer")
            self.assert_no_model()

    def test_revoke_degraded_campaign_and_reconcile_without_profile(self):
        self.native()
        with self.host():
            target = self.install(["clean", "boolean"])
            with_pending = self.install(["clean", "boolean"])
            bindings = {}
            held = {}
            for name in (target, with_pending):
                root = self.root / name
                bindings[name] = self.status(name)["campaign"]["id"]
                workflow = root / "projects/clean/.github/workflows/ci.yml"
                held[name] = (workflow, workflow.read_bytes())
                workflow.unlink()
                self.command("node_approve", {"campaign": bindings[name]}, name)
                self.wait(lambda: self.state(name)["phase"] == "pilot_blocked")

        workflow, body = held[with_pending]
        workflow.write_bytes(body)
        with harness.process([SELF, "seed-pending", self.root / with_pending, os.environ["FACTORY_BOOTSTRAP"],
                              os.environ["FACTORY_RELEASE"]], self.temp) as fixture:
            self.assertTrue(select.select([fixture.stdout], [], [], 120)[0])
            line = fixture.stdout.readline()
            self.assertTrue(line, fixture.stderr.read().decode() if not line else "")
            pending = json.loads(line)
            self.assertEqual(fixture.wait(timeout=10), 0)

        profiles = {}
        for name in bindings:
            config = self.root / name / "instance.json"
            profiles[name] = config.read_bytes()
            config.write_bytes(profiles[name].replace(b'"automatic"', b'"manual"'))
        with self.host():
            for name in bindings:
                self.wait(lambda: self.state(name)["diagnostic"] == "node_profile_changed")
                self.assertEqual(self.state(name)["campaign_binding"], bindings[name])
                other = with_pending if name == target else target
                denied = self.command("node_revoke", {"campaign": bindings[other]}, name, outcome="failed")
                self.assertEqual(denied, "stale_campaign")
                command = self.request("stale-revoke-" + name, "node_revoke", {"campaign": bindings[name]}, name)
                self.assertEqual(self.http("POST", "/api/v1/commands", command | {"version": 0})[0], 409)
                result = self.command("node_revoke", {"campaign": bindings[name]}, name)
                self.assertEqual(result["revocation"], {"campaign": bindings[name], "in_flight": None})
                self.assertEqual(result["version"], 2)
                self.assertEqual(self.state(name)["phase"], "revoked")
            self.assertEqual(self.state(target)["operations"]["local_operations"], [])
            self.assertEqual(self.state(with_pending)["operations"]["pending_receipts"], [pending])
            fields = {"task": pending["task_id"], "operation": pending["operation_id"]}
            self.assertEqual(self.command("node_reconcile", fields | {"operation": "unrelated"}, with_pending,
                                          outcome="failed"), "pending_operation_required")
            receipt = self.command("node_reconcile", fields, with_pending)
            self.assertEqual(receipt["receipt"]["outcome"], "applied")
            self.assertEqual(self.command("node_handoff", {"operation": fields["operation"]},
                                          with_pending)["intent"], pending)
        for name, profile in profiles.items():
            (self.root / name / "instance.json").write_bytes(profile)
        workflow, body = held[target]
        workflow.write_bytes(body)
        with self.host():
            for name, count in ((target, 0), (with_pending, 1)):
                status = self.wait(lambda: self.status(name) if self.state(name)["phase"] == "revoked" else None)
                self.assertEqual(status["campaign"]["id"], bindings[name])
                self.assertEqual(len(status["local_operations"]), count)
                self.assertEqual(status["waves"][1][0]["status"], "queued")
                self.assertEqual(self.command("node_approve", {"campaign": bindings[name]}, name,
                                              outcome="failed"), "node_exercise_revoked")

    def wait_for_cycle(self, host, name):
        self.assertTrue(select.select([host.stdout], [], [], 100)[0], "cycle did not reach the test barrier")
        line = host.stdout.readline()
        self.assertTrue(line, "host exited before reaching the cycle barrier")
        self.assertEqual(json.loads(line), {"node_cycle": name})
        self.assertEqual(self.state(name)["phase"], "running")

    def accepted_handoffs(self, name):
        db = self.root / name / "team-inbox.sqlite3"
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as local:
            rows = local.execute("SELECT operation, packet FROM inbox ORDER BY operation").fetchall()
        return {operation: json.loads(packet) for operation, packet in rows}

    def test_revocation_reports_delivery_during_an_in_flight_pass(self):
        self.native()
        projects = ["clean", "boolean"]
        for prior_count in (0, 1):
            with self.subTest(prior_count=prior_count), self.host(gate_cycles=True) as host:
                name = self.install(projects)
                campaign = self.status(name)["campaign"]["id"]
                self.command("node_approve", {"campaign": campaign}, name)
                self.wait_for_cycle(host, name)
                if prior_count:
                    host.stdin.write(b"continue\n")
                    host.stdin.flush()
                    self.wait_for_cycle(host, name)
                earlier = self.accepted_handoffs(name)
                self.assertEqual(len(earlier), prior_count)
                self.assertEqual(self.status(name)["local_operations"], sorted(earlier))
                self.assertEqual([entry["plan"]["project"]["id"] for entry in earlier.values()],
                                 projects[:prior_count])

                request = self.request(f"running-revoke-{prior_count}", "node_revoke", {"campaign": campaign}, name)
                request["expires_at"] = time.time_ns() // 1_000_000 + 115_000
                self.assertEqual(self.http("POST", "/api/v1/commands", request)[0], 202)
                command_url = "/api/v1/commands/" + request["id"]
                self.assertEqual(self.http("GET", command_url)[1]["status"], "accepted")
                self.assertFalse(self.state(name)["control"]["revoked"])
                host.stdin.write(b"continue\n")
                host.stdin.flush()

                command = self.wait(lambda: self.terminal(request["id"]))
                self.assertEqual(command["status"], "succeeded")
                revocation = command["result"]["revocation"]
                self.assertEqual(revocation["campaign"], campaign)
                final = self.state(name)
                history = self.accepted_handoffs(name)
                self.assertEqual(len(history), prior_count + 1)
                self.assertEqual({operation: history[operation] for operation in earlier}, earlier)
                self.assertEqual(revocation["in_flight"], {
                    "status": "finished_before_revocation",
                    "accepted_operations": sorted(history.keys() - earlier.keys()),
                    "pending_operations": [],
                }, "revocation receipt must describe only the held pass")
                self.assertEqual(final["control"], command["result"])
                self.assertTrue(final["control"]["revoked"])
                self.assertEqual(final["phase"], "revoked")
                self.assertEqual(final["status"]["local_operations"], sorted(history))
                self.assertEqual(final["operations"]["local_operations"], sorted(history))
                self.assertEqual(final["status"]["pending_receipts"], [])
                for index, (entry,) in enumerate(final["status"]["waves"]):
                    self.assertEqual(entry["project"], projects[index])
                    if index > prior_count:
                        self.assertEqual(entry["status"], "queued")
                        self.assertNotIn("effect", entry)
                        continue
                    self.assertEqual(entry["status"], "delivered")
                    effect = entry["effect"]
                    operation = effect["intent"]["operation_id"]
                    self.assertEqual(operation in earlier, index < prior_count)
                    self.assertEqual(effect["receipt"]["outcome"], "applied")
                    self.assertEqual(effect["receipt"]["operation_id"], operation)
                    packet = self.command("node_handoff", {"operation": operation}, name)
                    self.assertEqual(packet, history[operation])
                    self.assertEqual(packet["intent"], effect["intent"])
                    self.assertEqual(packet["plan"]["project"]["id"], entry["project"])
                    self.assertEqual(packet["verification"]["outcome"], "passed")

    def test_review_drift_requires_an_addressed_fresh_review_after_restart(self):
        self.native()
        with self.host() as host:
            name = self.install(["clean", "dependency", "current", "boolean"])
            root = self.root / name
            campaign = self.status(name)["campaign"]["id"]
            task = self.status(name)["waves"][1][0]["task"]
            slot = "slot:" + campaign + ":" + task
            source = root / "projects/dependency/package.json"
            original = source.read_bytes()
            drift = original.replace(b"A fictional project", b"A brief local drift")
            self.assertNotEqual(original, drift)
            self.command("node_approve", {"campaign": campaign}, name)
            reviewer = self.wait(lambda: node_worker_child(host.pid, lambda args: "/reviewer.py " in args)
                                 if (self.journal_value(root, slot) or {}).get("status") == "review" else None, timeout=165)
            os.kill(reviewer, signal.SIGSTOP)
            try:
                source.write_bytes(drift)
                os.kill(reviewer, signal.SIGCONT)
                self.wait(lambda: (self.journal_value(root, slot) or {}).get("status") == "review_required")
            finally:
                source.write_bytes(original)
                try:
                    os.kill(reviewer, signal.SIGCONT)
                except ProcessLookupError:
                    pass
            waiting = self.wait(lambda: self.status(name) if self.state(name)["phase"] == "waiting" else None)
            packet = waiting["waves"][1][0]["packet_hash"]
            fields = {"campaign": campaign, "task": task, "packet_hash": packet}
            self.assertTrue(waiting["waves"][1][0]["recheckable"])
            self.assertEqual(waiting["waves"][2][0]["status"], "queued")
            self.assertEqual(len(waiting["local_operations"]), 1)
            self.assertEqual(self.command("review", {"packet": packet, "decision": "approved"}, name,
                                          outcome="failed"), "operation_denied")
            history = self.journal_value(root, "task:" + task)

        pilot = root / "projects/clean/.github/workflows/ci.yml"
        workflow = pilot.read_bytes()
        pilot.unlink()
        source.write_bytes(drift)
        with self.host():
            self.wait(lambda: self.status(name))
            self.assertEqual(self.command("node_retry", fields, name, outcome="failed"), "node_recheck_unavailable")
            self.assertEqual(self.journal_value(root, "task:" + task), history)
            source.write_bytes(original)
            pilot.write_bytes(workflow)
        with self.host():
            self.wait(lambda: self.state(name)["phase"] == "waiting")
            self.assertEqual(self.command("node_retry", fields | {"packet_hash": "unknown"}, name,
                                          outcome="failed"), "node_recheck_unavailable")
            self.assertEqual(self.command("node_retry", fields, name)["prior_packet_hash"], packet)
            self.wait(lambda: self.operations_on_disk(name, 3), timeout=155)
            done = self.wait(lambda: self.status(name) if self.state(name)["phase"] == "complete" else None)
            self.assertEqual(done["campaign"]["id"], campaign)
            self.assertEqual(done["waves"][2][0]["status"], "delivered")
            prior, fresh = self.journal_value(root, "task:" + task)
            self.assertEqual([prior], history)
            self.assertIsNone(prior.get("decision"))
            self.assertNotEqual(fresh["packet_hash"], packet)
            self.assertEqual(fresh["decision"]["value"], "approved")
            self.assertEqual(self.journal_value(root, "review:" + fresh["packet_hash"])["reviewer"],
                             "fixture-independent-reviewer")
            self.assertEqual(self.journal_value(root, "review-refusal:" + packet)["packet_hash"], packet)
            self.assertEqual(self.command("node_retry", fields, name, outcome="failed"), "node_recheck_unavailable")
        config = root / "instance.json"
        profile = json.loads(config.read_text())
        profile["projects"][1]["team"] = "fixture-new-team"
        config.write_text(json.dumps(profile))
        with self.host():
            updated = self.wait(lambda: self.status(name))
            self.assertNotEqual(updated["campaign"]["id"], campaign)
            self.assertEqual(self.command("node_retry", fields, name, outcome="failed"), "stale_campaign")
            self.assertEqual(set(updated["local_operations"]), set(done["local_operations"]))
            self.assert_no_model()


if __name__ == "__main__":
    restrict_loopback()
    if sys.argv[1:2] == ["seed-decline"]:
        seed_decline(*map(Path, sys.argv[2:]))
    elif sys.argv[1:2] == ["seed-pending"]:
        seed_pending(*map(Path, sys.argv[2:]))
    elif sys.argv[1:2] == ["replay-ci"]:
        replay_ci(*map(Path, sys.argv[2:]))
    elif sys.argv[1:2] == ["peer-fixture"]:
        with ThreadingHTTPServer(("127.0.0.1", 0), harness.Peer) as server:
            print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), flush=True)
            server.serve_forever()
    elif sys.argv[1:2] in (["serve-fixture"], ["serve-cycle-fixture"]):
        sys.path.insert(0, str(SOURCE))
        from apps.factory_host.__main__ import main

        if sys.argv[1] == "serve-cycle-fixture":
            from apps.factory_host.ready import NodeProject
            from apps.factory_sessions.protocols import Failure

            call = NodeProject.call

            def call_at_barrier(project, action, **payload):
                if action == "cycle":
                    print(json.dumps({"node_cycle": project.name}), flush=True)
                    # Closing the pipe on teardown releases the controller without starting another cycle.
                    if sys.stdin.buffer.readline() != b"continue\n":
                        raise Failure("test_cycle_cancelled")
                return call(project, action, **payload)

            NodeProject.call = call_at_barrier
        sys.argv[1:] = ["serve", sys.argv[2], "--port", "0"]
        main()
    else:
        unittest.main()
