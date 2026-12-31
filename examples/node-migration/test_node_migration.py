"""Exercise the approved release and both real local Node bundles."""

from contextlib import contextmanager
from datetime import date, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cli import demo
import fixtures
import migration
import mirror
from node_migration import RELEASE_SHA, register
from store import Inbox
from support import Refusal, decode, encode, fingerprint, sha

START = date(2026, 12, 15)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=os.environ["NODE_MIGRATION_TEST_ROOT"])).resolve()
        self.addCleanup(shutil.rmtree, self.work)
        self.base = Path(os.environ["NODE_MIGRATION_BASE_BIN"])
        self.target = Path(os.environ["NODE_MIGRATION_TARGET_BIN"])
        self.now = START

    def install(self, name, *projects, mode="manual"):
        root = self.work / name
        demo(root, self.base, self.target, name, projects, review_mode=mode, observed_on=self.now)
        return root

    def publish(self, root, sequence):
        return mirror.publish(root, "fixture-release-publisher", sequence, self.now, root / "catalog")

    @contextmanager
    def app(self, root):
        with register(root, bootstrap_path=Path(os.environ["NODE_MIGRATION_BOOTSTRAP"]),
                      release_path=Path(os.environ["NODE_MIGRATION_RELEASE"]), today=lambda: self.now) as service:
            yield service

    def run_action(self, app, action, role="operator", **payload):
        return app.dispatch(action, payload, actor="demo-" + role)

    def approve(self, app):
        campaign = self.run_action(app, "discover")
        self.assertFalse(campaign["blockers"])
        return self.run_action(app, "decide-pair", "owner", campaign=campaign["id"], decision="approved")

    def select(self, app):
        pin = self.run_action(app, "select", "owner")
        self.assertEqual(pin["release"]["archive_hash"], RELEASE_SHA)
        self.assertEqual(pin["release"]["version"], "1.0.1")
        return pin

    def reviewer_approval(self, app, item):
        task, packet = item["task"], item["packet_hash"]
        read = self.run_action(app, "review", "reviewer", task=task)
        self.assertEqual(read["packet"]["packet_hash"], packet)
        self.assertEqual(sha(encode(read["artifact"])), read["packet"]["artifact_hash"])
        result = self.run_action(app, "review", "reviewer", task=task, packet_hash=packet, decision="approved")
        self.assertEqual(result["decision"], {"value": "approved", "packet_hash": packet})
        return read

    def test_campaign_restart_actual_results_independent_review_and_lost_receipt(self):
        corporate = self.install("fictional-work", *fixtures.NAMES)
        personal = self.install("fictional-personal", "clean")
        source_before = {name: migration.snapshot(corporate / "projects" / name) for name in fixtures.NAMES}
        with self.app(personal) as app:
            personal_pin = self.select(app)
            self.assertIsNone(self.run_action(app, "discover")["decision"])
            self.assertEqual(app.store.tasks(), [])
        personal_db = (personal / "journal.sqlite3").read_bytes()

        with self.app(corporate) as app:
            work_pin = self.select(app)
            self.assertNotEqual(personal_pin["generation"], work_pin["generation"])
            waiting = self.run_action(app, "cycle")
            self.assertEqual(waiting["state"], "awaiting_pair_decision")
            self.assertEqual(app.store.tasks(), [])
            campaign = self.approve(app)
            self.assertEqual(campaign["releases"]["target"]["actual"],
                             {"node": "24.24.0", "npm": "11.21.3", "platform": "darwin-arm64"})
            pilot = self.run_action(app, "cycle")
            self.assertEqual(pilot["wave"], 0)
            clean, = pilot["projects"]
            self.assertEqual(clean["status"], "review")
            self.assertEqual(len(app.store.tasks()), 1)
            with self.assertRaisesRegex(Refusal, "reviewer principal"):
                self.run_action(app, "review", task=clean["task"])
            with self.assertRaises(app.Problem) as failure:
                self.run_action(app, "deliver", task=clean["task"], packet_hash=clean["packet_hash"])
            self.assertEqual(failure.exception.code, "approval_required")
            reviewed = self.reviewer_approval(app, clean)
            self.assertEqual(set(reviewed["artifact"]["replacements"]),
                             {"package.json", "package-lock.json", ".node-version", ".github/workflows/ci.yml"})
            self.assertNotIn("index.cjs", reviewed["artifact"]["diff"])
            packet = reviewed["packet"]
            self.assertEqual(packet["spent"], 0)
            self.assertEqual(len(app.latest(clean["task"])["runs"]), 1)

        self.now += timedelta(days=1)
        with self.app(corporate) as app:
            read = self.run_action(app, "review", "reviewer", task=clean["task"])
            self.assertEqual(read["packet"]["report"], packet["report"])
            self.assertEqual(read["packet"]["verification_hash"], packet["verification_hash"])
            self.assertEqual(read["packet"]["packet_hash"], packet["packet_hash"])
            stage = "stage:" + fingerprint(packet["proposal"])
            original = app.store.load(stage)
            app.store.save(stage, original | {"diff": "unreviewed"})
            with self.assertRaises(app.Problem) as failure:
                self.run_action(app, "deliver", task=clean["task"], packet_hash=clean["packet_hash"])
            self.assertEqual(failure.exception.code, "artifact_changed")
            app.store.save(stage, original)

            def lost():
                raise TimeoutError("synthetic response lost after receipt commit")

            app.inbox.after_accept = lost
            with self.assertRaisesRegex(TimeoutError, "response lost"):
                self.run_action(app, "deliver", task=clean["task"], packet_hash=clean["packet_hash"])
            pending, = app.pending_receipts()
            self.assertEqual(app.inbox.operations(), [pending["operation_id"]])
            with self.assertRaises(app.Problem) as failure:
                self.run_action(app, "deliver", task=clean["task"], packet_hash=clean["packet_hash"])
            self.assertEqual(failure.exception.code, "effect_recorded")
            self.assertEqual(len(app.store.tasks()), 1)

        with self.app(corporate) as app:
            # Reconciliation needs the accepted receipt even if the live plan is unavailable.
            config = corporate / "instance.json"
            saved = config.read_bytes()
            config.unlink()
            effect = self.run_action(app, "reconcile", task=clean["task"], operation=pending["operation_id"])
            again = self.run_action(app, "reconcile", task=clean["task"], operation=pending["operation_id"])
            self.assertEqual(effect, again)
            self.assertEqual(effect["receipt"]["outcome"], "applied")
            config.write_bytes(saved)
            handoff = self.run_action(app, "handoff", operation=pending["operation_id"])
            self.assertEqual(handoff["verification"], packet["report"])
            self.assertEqual(handoff["intent"]["target"], "fixture-team-one")
            self.assertEqual(handoff["plan"]["target"]["support_ends"], "2028-04-30")
            self.assertEqual(handoff["links"]["artifact_sha256"], sha(encode(handoff["proposal"])))
            self.assertEqual(handoff["reviewer"]["reviewer"], "demo-reviewer")
            with app.runner.workspace(source_before["clean"]) as scratch:
                applied = subprocess.run(["/usr/bin/patch", "-p1", "--batch", "--forward"],
                                         input=handoff["proposal"]["diff"].encode(), cwd=scratch / "project",
                                         env={"PATH": "/usr/bin:/bin", "HOME": str(scratch / "home"),
                                              "TMPDIR": str(scratch / "tmp"), "LC_ALL": "C"},
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                self.assertEqual(applied.returncode, 0, applied.stdout.decode())
                self.assertEqual(migration.snapshot(scratch / "project"), source_before["clean"] |
                                 {name: body.encode() for name, body in handoff["proposal"]["replacements"].items()})
            self.assertEqual(len(app.inbox.operations()), 1)
            wave = self.run_action(app, "cycle")
            self.assertEqual(wave["wave"], 1)
            boolean, baseline = wave["projects"]
            self.assertEqual(baseline["status"], "baseline_failed")
            self.assertNotIn("target_metadata_only", baseline["observations"])
            self.assertEqual(baseline["observations"]["base"]["cases"],
                             {"primary behavior": False, "neighboring behavior": True})
            verified = self.reviewer_approval(app, boolean)
            evidence = verified["packet"]["report"]["evidence"]
            self.assertTrue(evidence["base"]["dep0045_warning"])
            self.assertEqual(evidence["target_metadata_only"]["failure"], "util-is-boolean")
            self.assertEqual(evidence["target_after_fix"]["cases"],
                             {"primary behavior": True, "neighboring behavior": True})
            self.assertNotIn("dependencies", decode(verified["artifact"]["replacements"]["package.json"].encode()))
            self.assertEqual(self.run_action(app, "cycle")["wave"], 1)

        with self.app(corporate) as app:
            wave = self.run_action(app, "cycle")
            self.assertEqual(wave["wave"], 2)
            current, dep = wave["projects"]
            self.assertEqual(current["status"], "already_current")
            self.assertIsNone(app.latest(current["task"]))
            verified = self.reviewer_approval(app, dep)
            evidence = verified["packet"]["report"]["evidence"]
            self.assertEqual(evidence["target_metadata_only"]["failure"], "local-dependency")
            self.assertEqual(evidence["target_after_fix"]["result"], "passed")
            changed = verified["artifact"]["replacements"]
            self.assertNotIn("index.cjs", changed)
            self.assertEqual(decode(changed["package.json"].encode())["dependencies"],
                             {"compat-fixture": "file:vendor/compat-v2"})
            self.assertEqual(self.run_action(app, "cycle")["wave"], 2)
            wave = self.run_action(app, "cycle")
            self.assertEqual(wave["wave"], 3)
            number, empty = wave["projects"]
            self.assertEqual(empty["status"], "empty_check")
            self.assertEqual(number["status"], "needs_proposal")
            request = self.run_action(app, "issue-proposal", "executor", task=number["task"])
            self.assertEqual(request["reserved"], 1)
            with self.assertRaises(Refusal):
                self.run_action(app, "issue-proposal", "executor", task=number["task"])

        with self.app(corporate) as app:
            proposal = request["response_template"] | {"proposal": {
                "task": number["task"], "campaign": campaign["id"], "strategy": "executor",
                "edit": migration.source_patch("util-is-number")}}
            wrong = proposal | {"proposal": proposal["proposal"] | {"edit": {
                "path": "package.json", "old": "1.0.0", "new": "2.0.0"}}}
            with self.assertRaisesRegex(Refusal, "outside the reviewed surface"):
                self.run_action(app, "record-proposal", "executor", response=wrong)
            result = self.run_action(app, "record-proposal", "executor", response=proposal)
            self.assertEqual(result["spent"], 1)
            self.assertEqual(self.run_action(app, "record-proposal", "executor", response=proposal), result)
            self.assertEqual(result["report"]["evidence"]["target_after_fix"]["result"], "passed")
            self.reviewer_approval(app, number | {"packet_hash": result["packet_hash"]})
            self.assertEqual(self.run_action(app, "cycle")["wave"], 3)
            complete = self.run_action(app, "cycle")
            self.assertEqual(complete["state"], "complete")
            self.assertEqual(len(complete["operations"]), 4)
            self.assertEqual(self.run_action(app, "cycle"), complete)
            snapshot = self.run_action(app, "status")
            self.assertEqual(snapshot["usage"], {"unit": "handoffs", "spent": 1, "pending": 0})
            self.assertEqual(len(app.store.tasks()), 4)
            self.assertTrue(all(len(app.store.load("task:" + task)) == 1 for task in app.store.tasks()))
        self.assertEqual((personal / "journal.sqlite3").read_bytes(), personal_db)
        self.assertEqual({name: migration.snapshot(corporate / "projects" / name) for name in fixtures.NAMES},
                         source_before)

    def test_catalog_scope_policy_expiry_and_source_drift(self):
        root = self.install("drift", "clean", "boolean")
        with self.app(root) as app:
            self.select(app)
            prior = self.approve(app)
            original, = self.run_action(app, "cycle")["projects"]
            manifest = root / "projects/clean/package.json"
            manifest.write_bytes(manifest.read_bytes().replace(b"A fictional project", b"A revised fictional project"))
            with self.assertRaisesRegex(Refusal, "stale"):
                self.run_action(app, "review", "reviewer", task=original["task"], packet_hash=original["packet_hash"],
                                decision="approved")
            current, = self.run_action(app, "cycle")["projects"]
            self.assertNotEqual(current["task"], original["task"])
            self.assertEqual(len(app.store.tasks()), 2)

            catalog = root / "catalog/node-index.json"
            rows = decode(catalog.read_bytes())
            catalog.write_bytes(encode(rows + [rows[1] | {"version": "v24.24.1"}]))
            self.publish(root, 2)
            changed = self.run_action(app, "discover")
            self.assertIn("24.24.1", changed["releases"]["latest_catalog_lts_without_tool"])
            self.assertIsNone(changed["decision"])
            self.assertNotEqual(changed["id"], prior["id"])
            with self.assertRaisesRegex(Refusal, "matching actionable"):
                self.run_action(app, "decide-pair", "owner", campaign=prior["id"], decision="approved")
            self.approve(app)
            revised, = self.run_action(app, "cycle")["projects"]
            self.assertEqual(revised["task"], current["task"])
            self.assertEqual(revised["status"], "review")
            self.assertNotEqual(revised["packet_hash"], current["packet_hash"])
            self.assertEqual(len(app.engine.status(current["task"])), 2)
            cfg = root / "instance.json"
            data = decode(cfg.read_bytes())
            data["projects"] = data["projects"][:1]
            cfg.write_bytes(encode(data))
            self.assertIsNone(self.run_action(app, "discover")["decision"])
            self.approve(app)
            data["policy"]["wave_size"] = 1
            cfg.write_bytes(encode(data))
            self.assertIsNone(self.run_action(app, "discover")["decision"])
            live = self.approve(app)
            self.now += timedelta(days=8)
            self.assertEqual(self.run_action(app, "discover")["mirror"]["freshness"], "stale")
            self.publish(root, 3)
            next_plan = self.run_action(app, "discover")
            self.assertIsNone(next_plan["decision"])
            self.assertNotEqual(live["id"], next_plan["id"])
            self.assertEqual(self.run_action(app, "cycle")["state"], "awaiting_pair_decision")

    def test_adapter_empty_check_refuses_readiness(self):
        root = self.install("empty-evidence", "clean", "empty")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            project = app.campaign["scope"][1]
            files = app.files(project)
            context = app.context(project, files)
            task = context["task"]
            app.store.save("context:" + task, context)
            proposal = {"task": task, "campaign": context["campaign"], "strategy": "metadata", "edit": None}
            app.stage(context, files, proposal)
            request = app.engine.issue(task, 1)
            app.engine.record(request["response_template"] | {"proposal": proposal}, 0)
            packet = app.engine.verify(task)
            self.assertEqual(packet["verdict"], "verification_not_run")
            self.assertEqual(packet["report"]["outcome"], "not_run")
            with self.assertRaises(app.Problem) as failure:
                app.engine.review(task, decision="approved", packet_hash=packet["packet_hash"])
            self.assertEqual(failure.exception.code, "not_ready")
            self.assertFalse(app.inbox.operations())

    def test_sandbox_refuses_outside_read_write_execution_and_local_bind(self):
        root = self.install("isolation", "clean")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            outside = self.work / "outside-sentinel"
            outside.write_text("outside", encoding="utf-8")
            script = """
const fs = require("node:fs");
const cp = require("node:child_process");
const net = require("node:net");
const outside = process.argv[1];
const rejected = (action) => {
  try { action(); return false; } catch (err) { return ["EACCES", "EPERM"].includes(err.code); }
};
const evidence = {
  outsideRead: rejected(() => fs.readFileSync(outside)),
  outsideWrite: rejected(() => fs.writeFileSync(outside, "changed")),
  otherExecutable: cp.spawnSync("/usr/bin/true").error?.code === "EPERM",
};
fs.writeFileSync("inside", "allowed");
evidence.insideWrite = fs.readFileSync("inside", "utf8") === "allowed";
const listener = net.createServer();
listener.on("error", err => console.log(JSON.stringify({...evidence, bindDenied: err.code === "EPERM" || err.code === "EACCES"})));
listener.listen(0, "127.0.0.1", () => listener.close(() => console.log(JSON.stringify({...evidence, bindDenied: false}))));
"""
            for tool in app.tools.values():
                with app.runner.workspace({}) as work:
                    rc, result = app.runner.command(work, tool, ["-e", script, str(outside)])
                self.assertEqual(rc, 0, result)
                self.assertEqual(json.loads(result), {"outsideRead": True, "outsideWrite": True,
                                                     "otherExecutable": True, "insideWrite": True, "bindDenied": True})
            self.assertEqual(outside.read_bytes(), b"outside")

    def test_shared_stop_and_resume_with_unsupported_executor(self):
        root = self.install("stop-resume", "clean", "number", "boolean")
        cfg = root / "instance.json"
        data = decode(cfg.read_bytes())
        data["projects"][1]["executor"] = False
        cfg.write_bytes(encode(data))
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            clean, = self.run_action(app, "cycle")["projects"]
            self.reviewer_approval(app, clean)
            self.run_action(app, "cycle")
            real_command = app.runner.command

            def storage_error(work, tool, args):
                if args[1:2] == ["ci"] and decode((work / "project/package.json").read_bytes())["name"] == "synthetic-number":
                    return 1, "npm error code ENOSPC\n"
                return real_command(work, tool, args)

            app.runner.command = storage_error
            failed, queued = self.run_action(app, "cycle")["projects"]
            self.assertEqual(failed["status"], "blocked_shared")
            self.assertEqual(failed["observations"]["base"]["code"], "ENOSPC")
            self.assertEqual(queued["status"], "queued")
            self.assertEqual(len(app.store.tasks()), 1)
        with self.app(root) as app:
            self.assertEqual(self.run_action(app, "cycle")["state"], "shared_failure")
            self.run_action(app, "retry", task=failed["task"])
            wave = self.run_action(app, "cycle")
            self.assertEqual([item["status"] for item in wave["projects"]], ["blocked_no_executor", "review"])
            self.assertEqual(self.run_action(app, "cycle")["state"], "waiting")

    def test_release_selection_constraints(self):
        root = self.install("release-data", "clean")
        with self.app(root) as app:
            self.select(app)
            self.assertFalse(self.run_action(app, "discover")["blockers"])
            metadata = root / "catalog/npm-metadata.json"
            initial = decode(metadata.read_bytes())
            wrong = json.loads(json.dumps(initial))
            wrong["versions"][fixtures.TARGET[1]]["engines"]["node"] = "<24"
            metadata.write_bytes(encode(wrong))
            self.publish(root, 2)
            campaign = self.run_action(app, "discover")
            self.assertTrue(campaign["blockers"])
            self.assertIsNone(campaign["releases"]["target"])
            self.assertIn("npm does not support", campaign["releases"]["excluded"][0]["reason"])
            metadata.write_bytes(encode(initial))
            schedule = root / "catalog/node-schedule.json"
            data = decode(schedule.read_bytes())
            data["v24"]["end"] = self.now.isoformat()
            schedule.write_bytes(encode(data))
            self.publish(root, 3)
            self.assertIsNone(self.run_action(app, "discover")["releases"]["target"])
            data["v24"]["end"] = "2028-04-30"
            schedule.write_bytes(encode(data))
            self.publish(root, 4)
            cfg = root / "instance.json"
            instance = decode(cfg.read_bytes())
            instance["tools"] = instance["tools"][:1]
            cfg.write_bytes(encode(instance))
            self.assertIsNone(self.run_action(app, "discover")["releases"]["target"])

    def test_refuse_unreviewed_source_declarations_dependency_and_mode(self):
        files = fixtures.project("clean")
        with self.assertRaisesRegex(Refusal, "reviewed proposal scope"):
            migration.declarations(files, "clean", fixtures.BASE, fixtures.TARGET, "local-dependency")
        with self.assertRaisesRegex(Refusal, "reviewed synthetic fixture"):
            migration.declarations(files | {"test.cjs": b'process.exit(0)'}, "clean", fixtures.BASE, fixtures.TARGET)
        with self.assertRaisesRegex(Refusal, "unsupported CI"):
            migration.declarations(files | {migration.CI_PATH: b"another-workflow"}, "clean",
                                   fixtures.BASE, fixtures.TARGET)
        manifest = files["package.json"].replace(b'"node": "22.24.0"', b'"node": ">=22"')
        with self.assertRaisesRegex(Refusal, "exact configured pin"):
            migration.declarations(files | {"package.json": manifest}, "clean", fixtures.BASE, fixtures.TARGET)
        root = self.install("live-refusal", "clean")
        cfg = root / "instance.json"
        data = decode(cfg.read_bytes())
        cfg.write_bytes(encode(data | {"mode": "live"}))
        with self.app(root) as app:
            with self.assertRaisesRegex(Refusal, "separately approved runner"):
                self.select(app)

    def test_preserve_other_values_and_apply_no_newline_diff(self):
        files = fixtures.project("clean") | {".nvmrc": b"22.24.0"}
        files["package.json"] = files["package.json"].replace(b"A fictional project", b"22.24.0")
        migrated = migration.declarations(files, "clean", fixtures.BASE, fixtures.TARGET)
        self.assertEqual(migrated[".nvmrc"], b"24.24.0")
        self.assertIn(b'"description": "22.24.0', migrated["package.json"])
        self.assertIn("-22.24.0\n\\ No newline at end of file\n+24.24.0\n\\ No newline",
                      migration.diff(files, migrated))

    def test_one_approval_automatic_waves_recipient_and_mirror(self):
        root = self.install("automatic", "clean", "boolean", "dependency", "baseline", "current", mode="automatic")
        with self.app(root) as app:
            self.select(app)
            campaign = self.approve(app)
            with self.assertRaisesRegex(Refusal, "registered principal"):
                app.dispatch("cycle", {}, actor="fixture-independent-reviewer")

            def lost():
                raise TimeoutError("automatic pilot receipt lost")

            app.inbox.after_accept = lost
            with self.assertRaisesRegex(TimeoutError, "pilot receipt lost"):
                self.run_action(app, "cycle")
            intent, = app.pending_receipts()
        with self.app(root) as app:
            wave = self.run_action(app, "cycle")
            self.assertEqual([item["status"] for item in wave["projects"]], ["delivered", "delivered"])
            self.assertFalse(app.pending_receipts())
            tail = self.run_action(app, "cycle")
            self.assertEqual([item["status"] for item in tail["projects"]], ["baseline_failed", "already_current"])
            finished = self.run_action(app, "cycle")
            self.assertEqual(finished["state"], "complete")
            self.assertEqual(len(finished["operations"]), 3)
            self.assertEqual(self.run_action(app, "cycle"), finished)
            for operation in finished["operations"]:
                handed = self.run_action(app, "handoff", operation=operation)
                self.assertEqual(handed["reviewer"]["reviewer"], "fixture-independent-reviewer")
                self.assertEqual(handed["reviewer"]["verification_hash"], handed["packet"]["verification_hash"])
                self.assertEqual(handed["packet"]["spent"], 0)
                if handed["plan"]["project"]["fixture"] == "dependency":
                    before = fixtures.project("dependency")
                    after = before | {name: body.encode() for name, body in handed["proposal"]["replacements"].items()}
                    # Read the exact install and test arguments from the issued workflow independently of check().
                    for tool, files in ((app.tools[fixtures.BASE[0]], before), (app.tools[fixtures.TARGET[0]], after)):
                        lines = files[migration.CI_PATH].decode().splitlines()
                        install, = [line.split("run: npm ", 1)[1].split() for line in lines if "run: npm ci " in line]
                        tests, = [line.split("run: node ", 1)[1].split() for line in lines if "run: node --test " in line]
                        with app.runner.workspace(files) as scratch:
                            self.assertEqual(app.runner.actual(scratch, tool)["npm"], tool.npm)
                            rc, output = app.runner.command(scratch, tool, [str(tool.cli), *install])
                            self.assertEqual(rc, 0, output)
                            rc, output = app.runner.command(scratch, tool, tests)
                            self.assertEqual(rc, 0, output)
                            self.assertIn("# pass 2", output)

            handed = app.inbox.get(intent["operation_id"])
            packet, artifact, reviewer = handed["packet"], encode(handed["proposal"]), handed["reviewer"]
            recipient_dir = self.work / "recipient"
            recipient_dir.mkdir()
            recipient = Inbox(recipient_dir, app.store)
            for changed_intent, changed_packet, changed_artifact, changed_reviewer in (
                (intent, packet | {"report": {"outcome": "passed", "evidence": {"forged": True}}}, artifact, reviewer),
                (intent, packet, artifact, reviewer | {"decision": "rejected"}),
                (intent | {"target": "wrong-team"}, packet, artifact, reviewer),
                (intent | {"operation_id": "wrong-operation"}, packet, artifact, reviewer),
                (intent, packet, artifact + b" ", reviewer),
            ):
                with self.assertRaises(Refusal):
                    recipient.accept(changed_intent, changed_packet, changed_artifact, changed_reviewer)
            self.assertEqual(recipient.operations(), [])
            receipt = recipient.accept(intent, packet, artifact, reviewer)
            self.assertEqual(recipient.accept(intent, packet, artifact, reviewer), receipt)
            self.assertEqual(recipient.lookup(intent), receipt)
            self.assertEqual(recipient.operations(), [intent["operation_id"]])

            publication = root / "mirror.json"
            approved_bytes = publication.read_bytes()
            publication.unlink()
            blocked = self.run_action(app, "cycle")
            self.assertEqual(blocked["state"], "pair_unavailable")
            self.assertEqual(blocked["campaign"]["mirror"]["freshness"], "stale")
            self.assertEqual(blocked["campaign"]["mirror"]["last_usable"]["sequence"], 1)
            publication.write_bytes(approved_bytes)
            feed = root / "catalog/node-index.json"
            rows = decode(feed.read_bytes())
            feed.write_bytes(encode(rows + [rows[1] | {"version": "v24.24.1"}]))
            self.publish(root, 2)
            next_pass = self.run_action(app, "cycle")
            self.assertEqual(next_pass["state"], "awaiting_pair_decision")
            self.assertIn("24.24.1", next_pass["campaign"]["releases"]["latest_catalog_lts_without_tool"])
            self.assertNotEqual(next_pass["campaign"]["id"], campaign["id"])
            publication.write_bytes(approved_bytes)
            self.assertEqual(self.run_action(app, "cycle")["state"], "pair_unavailable")
            self.assertEqual(len(app.inbox.operations()), 3)

    def test_bad_ci_local_refusal_continues_later_waves_after_restart(self):
        root = self.install("bad-workflow", "clean", "dependency", "boolean", "current", mode="automatic")
        old = root / "projects/dependency" / migration.CI_PATH
        old.write_bytes(old.read_bytes().replace(b" --install-links", b""))
        (root / "projects/boolean" / migration.CI_PATH).unlink()
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            pilot = self.run_action(app, "cycle")
            self.assertEqual(pilot["projects"][0]["status"], "delivered")
            wave = self.run_action(app, "cycle")
            self.assertEqual([item["status"] for item in wave["projects"]], ["isolated_scope_refused"] * 2)
            self.assertIn("unsupported CI workflow", wave["projects"][0]["reason"])
            self.assertIn("required CI workflow", wave["projects"][1]["reason"])
            follow = self.run_action(app, "cycle")
            self.assertEqual(follow["projects"][0]["status"], "already_current")
        with self.app(root) as app:
            self.assertEqual(self.run_action(app, "cycle")["state"], "complete")
            self.assertEqual(len(app.inbox.operations()), 1)

    def test_automatic_review_defers_executor_to_authorized_reviewer(self):
        root = self.install("outside-review", "clean", "number", mode="automatic")
        with self.app(root) as app:
            self.select(app)
            campaign = self.approve(app)
            self.run_action(app, "cycle")
            item, = self.run_action(app, "cycle")["projects"]
            request = self.run_action(app, "issue-proposal", "executor", task=item["task"])
            proposal = {"task": item["task"], "campaign": campaign["id"], "strategy": "executor",
                        "edit": migration.source_patch("util-is-number")}
            packet = self.run_action(app, "record-proposal", "executor",
                                     response=request["response_template"] | {"proposal": proposal})
            item, = self.run_action(app, "cycle")["projects"]
            self.assertEqual(item["status"], "review_required")
            with self.assertRaisesRegex(Refusal, "reviewer principal"):
                self.run_action(app, "review", "executor", task=item["task"], packet_hash=packet["packet_hash"],
                                decision="approved")
            self.assertEqual(len(app.inbox.operations()), 1)

    def test_recipient_change_reconciles_original_and_releases_new_pilot_and_wave(self):
        root = self.install("routed", "clean", "boolean", mode="automatic")

        def set_team(index, team):
            path = root / "instance.json"
            cfg = decode(path.read_bytes())
            cfg["projects"][index]["team"] = team
            path.write_bytes(encode(cfg))

        with self.app(root) as app:
            self.select(app)
            self.approve(app)

            def lost():
                raise TimeoutError("receipt lost after local commit")

            app.inbox.after_accept = lost
            with self.assertRaisesRegex(TimeoutError, "receipt lost"):
                self.run_action(app, "cycle")
            original, = app.pending_receipts()
            original_package = app.inbox.get(original["operation_id"])
            self.assertEqual(original["target"], "fixture-team-one")
            set_team(0, "replacement-pilot")
            updated = self.approve(app)
            self.assertEqual(updated["scope"][0]["team"], "replacement-pilot")
            waves = self.run_action(app, "status")["waves"]
            self.assertEqual([wave[0]["status"] for wave in waves], ["queued", "queued"])

        with self.app(root) as app:
            result = self.run_action(app, "cycle")
            pilot, = result["projects"]
            self.assertEqual(result["wave"], 0)
            self.assertFalse(app.pending_receipts())
            self.assertEqual(pilot["status"], "delivered")
            self.assertEqual(pilot["effect"]["intent"]["target"], "replacement-pilot")
            self.assertNotEqual(pilot["task"], original["task_id"])
            self.assertEqual(app.inbox.get(original["operation_id"]), original_package)
            self.assertEqual(len(app.inbox.operations()), 2)
            original_history = app.store.load("task:" + original["task_id"])
            wave, = self.run_action(app, "cycle")["projects"]
            self.assertEqual(wave["effect"]["intent"]["target"], "fixture-team-two")
            set_team(1, "replacement-wave")
            waiting = self.run_action(app, "cycle")
            self.assertEqual(waiting["state"], "awaiting_pair_decision")
            self.approve(app)
            result = self.run_action(app, "cycle")
            later, = result["projects"]
            self.assertEqual(result["wave"], 1)
            self.assertEqual(later["effect"]["intent"]["target"], "replacement-wave")
            set_team(0, "fixture-team-one")
            recurring = self.approve(app)
            matched = self.run_action(app, "status")["waves"][0][0]
            self.assertEqual(matched["status"], "already_delivered")
            self.assertEqual(matched["effect"]["intent"], original)
            self.assertEqual(app.store.load("task:" + original["task_id"]), original_history)
            self.publish(root, 2)
            self.assertEqual(self.run_action(app, "discover")["id"], recurring["id"])
            self.assertEqual(len(self.run_action(app, "cycle")["operations"]), 4)
            (root / "mirror.json").unlink()
            stopped = self.run_action(app, "cycle")
            self.assertEqual(stopped["state"], "pair_unavailable")
            self.assertEqual(stopped["campaign"]["mirror"]["last_usable"]["sequence"], 2)
            self.assertEqual(len(app.inbox.operations()), 4)

    def test_missing_original_receipt_holds_replacement_route(self):
        root = self.install("uncertain", "clean", "current", mode="automatic")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)

            def interrupted(*args):
                raise TimeoutError("interrupted before the inbox committed")

            app.inbox.accept = interrupted
            with self.assertRaisesRegex(TimeoutError, "interrupted"):
                self.run_action(app, "cycle")
            intent, = app.pending_receipts()
            config = root / "instance.json"
            cfg = decode(config.read_bytes())
            cfg["projects"][0]["team"] = "replacement-pilot"
            config.write_bytes(encode(cfg))
            self.approve(app)
        with self.app(root) as app:
            for _ in range(2):
                self.assertEqual(self.run_action(app, "cycle"), {"state": "waiting_for_receipt", "pending": [intent]})
            with self.assertRaisesRegex(Refusal, "reconcile unresolved"):
                self.run_action(app, "retry", task=intent["task_id"], operation=intent["operation_id"])
            self.assertIsNone(self.run_action(app, "reconcile", task=intent["task_id"],
                                              operation=intent["operation_id"])["receipt"])
            self.assertFalse(app.inbox.operations())

    def test_final_review_rejection_continues_only_after_passed_pilot(self):
        root = self.install("decline", "clean", "boolean", "baseline", "current")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            pilot, = self.run_action(app, "cycle")["projects"]
            self.reviewer_approval(app, pilot)
            self.run_action(app, "cycle")
            waiting, baseline = self.run_action(app, "cycle")["projects"]
            self.assertEqual(baseline["status"], "baseline_failed")
            self.assertEqual(self.run_action(app, "cycle")["state"], "waiting")
            self.run_action(app, "review", "reviewer", task=waiting["task"], packet_hash=waiting["packet_hash"],
                            decision="rejected")
        with self.app(root) as app:
            later = self.run_action(app, "cycle")
            self.assertEqual(later["wave"], 2)
            self.assertEqual(later["projects"][0]["status"], "already_current")
            self.assertEqual(self.run_action(app, "cycle")["state"], "complete")
            self.assertEqual(len(app.inbox.operations()), 1)

        root = self.install("declined-pilot", "clean", "current")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            pilot, = self.run_action(app, "cycle")["projects"]
            self.run_action(app, "review", "reviewer", task=pilot["task"], packet_hash=pilot["packet_hash"],
                            decision="rejected")
            self.assertEqual(self.run_action(app, "cycle")["state"], "pilot_blocked")
            self.assertFalse(app.inbox.operations())

    def test_repeated_named_review_issue_holds_expansion(self):
        root = self.install("repeat-review", "clean", "boolean", "dependency", "current")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            pilot, = self.run_action(app, "cycle")["projects"]
            self.reviewer_approval(app, pilot)
            self.run_action(app, "cycle")
            peers = self.run_action(app, "cycle")["projects"]
            for item in peers:
                self.run_action(app, "review", "reviewer", task=item["task"], packet_hash=item["packet_hash"],
                                decision="rejected", shared_issue="release-contract")
        with self.app(root) as app:
            stop = self.run_action(app, "cycle")
            self.assertEqual(stop["state"], "shared_failure")
            self.assertEqual(stop["shared_issue"], "release-contract")
            self.assertEqual(self.run_action(app, "status")["waves"][2][0]["status"], "queued")
            self.assertEqual(len(app.inbox.operations()), 1)

    def test_conditional_team_receipt_refuses_source_changed_at_send(self):
        root = self.install("conditional-effect", "clean")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            ready, = self.run_action(app, "cycle")["projects"]
            accepted = self.reviewer_approval(app, ready)
            send = app.engine.adapter.send

            def drift(intent, artifact):
                manifest = root / "projects/clean/package.json"
                manifest.write_bytes(manifest.read_bytes().replace(b"A fictional project", b"A changed project"))
                return send(intent, artifact)

            app.engine.adapter.send = drift
            effect = self.run_action(app, "deliver", task=ready["task"], packet_hash=ready["packet_hash"])
            self.assertEqual(effect["receipt"]["outcome"], "not_applied")
            self.assertEqual(effect["intent"]["artifact_hash"], accepted["packet"]["artifact_hash"])
            self.assertEqual(self.run_action(app, "reconcile", task=ready["task"],
                                             operation=effect["intent"]["operation_id"]), effect)
            self.assertFalse(app.inbox.operations())

    def test_direct_delivery_respects_current_pilot_and_rechecks_at_write(self):
        root = self.install("wave-guard", "clean", "boolean", "current")
        manifest = root / "projects/clean/package.json"
        original = manifest.read_bytes()
        changed = original.replace(b"A fictional project", b"A new pilot revision")
        with self.app(root) as app:
            self.select(app)
            self.approve(app)
            pilot, = self.run_action(app, "cycle")["projects"]
            self.reviewer_approval(app, pilot)
            self.run_action(app, "cycle")
            later, current = self.run_action(app, "cycle")["projects"]
            self.assertEqual(current["status"], "already_current")
            self.reviewer_approval(app, later)
            write = {"task": later["task"], "packet_hash": later["packet_hash"]}

            manifest.write_bytes(changed)
            with self.assertRaises(app.Problem) as error:
                self.run_action(app, "deliver", **write)
            self.assertEqual(error.exception.code, "permission_denied")
            revised, = self.run_action(app, "cycle")["projects"]
            self.run_action(app, "review", "reviewer", task=revised["task"], packet_hash=revised["packet_hash"],
                            decision="rejected")
            self.assertEqual(self.run_action(app, "cycle")["state"], "pilot_blocked")
            with self.assertRaises(app.Problem) as error:
                self.run_action(app, "deliver", **write)
            self.assertEqual(error.exception.code, "permission_denied")
            self.assertIsNone(app.latest(later["task"]).get("effect"))
            self.assertEqual(len(app.inbox.operations()), 1)

            manifest.write_bytes(original)
            send = app.engine.adapter.send

            def drift(intent, artifact):
                manifest.write_bytes(changed)
                try:
                    return send(intent, artifact)
                finally:
                    manifest.write_bytes(original)

            app.engine.adapter.send = drift
            effect = self.run_action(app, "deliver", **write)
            self.assertEqual(effect["receipt"]["outcome"], "not_applied")
            self.assertEqual(len(app.inbox.operations()), 1)
            self.assertEqual(self.run_action(app, "status")["waves"][1][0]["status"], "retry_required")

    def test_confirmed_decline_retries_with_fresh_proof_after_restart(self):
        root = self.install("retry-decline", "clean", "current")
        manifest = root / "projects/clean/package.json"
        original = manifest.read_bytes()
        with self.app(root) as app:
            self.select(app)
            campaign = self.approve(app)
            item, = self.run_action(app, "cycle")["projects"]
            self.reviewer_approval(app, item)
            send = app.engine.adapter.send

            def drift(intent, artifact):
                manifest.write_bytes(original.replace(b"A fictional project", b"A changed project"))
                try:
                    return send(intent, artifact)
                finally:
                    manifest.write_bytes(original)

            app.engine.adapter.send = drift
            first = self.run_action(app, "deliver", task=item["task"], packet_hash=item["packet_hash"])
            self.assertEqual(first["receipt"]["outcome"], "not_applied")
            old_entry = encode(app.latest(item["task"]))
            operation = first["intent"]["operation_id"]
        with self.app(root) as app:
            self.assertEqual(self.run_action(app, "cycle")["projects"][0]["status"], "retry_required")
            with self.assertRaisesRegex(Refusal, "exact declined operation"):
                self.run_action(app, "retry", task=item["task"], operation="another-operation")
            lookup = app.inbox.lookup
            app.inbox.lookup = lambda intent: None
            with self.assertRaisesRegex(Refusal, "confirmed absence"):
                self.run_action(app, "retry", task=item["task"], operation=operation)
            app.inbox.lookup = lookup
            scheduled = self.run_action(app, "retry", task=item["task"], operation=operation)
            self.assertEqual(self.run_action(app, "retry", task=item["task"], operation=operation), scheduled)
            self.assertEqual(encode(app.latest(item["task"])), old_entry)
        with self.app(root) as app:
            fresh, = self.run_action(app, "cycle")["projects"]
            self.assertEqual(fresh["task"], item["task"])
            self.assertEqual(fresh["status"], "review")
            self.assertNotEqual(fresh["packet_hash"], item["packet_hash"])
            self.assertEqual(app.latest(fresh["task"])["packet"]["report"],
                             decode(old_entry)["packet"]["report"])
            with self.assertRaises(app.Problem) as error:
                self.run_action(app, "deliver", task=fresh["task"], packet_hash=fresh["packet_hash"])
            self.assertEqual(error.exception.code, "approval_required")
            self.reviewer_approval(app, fresh)
            repeat = self.run_action(app, "review", "reviewer", task=fresh["task"],
                                     packet_hash=fresh["packet_hash"], decision="approved")
            self.assertEqual(repeat["decision"]["value"], "approved")
            second = self.run_action(app, "deliver", task=fresh["task"], packet_hash=fresh["packet_hash"])
            self.assertEqual(second["receipt"]["outcome"], "applied")
            self.assertNotEqual(second["intent"]["operation_id"], operation)
            self.assertEqual(self.run_action(app, "discover")["id"], campaign["id"])
            self.assertEqual(self.run_action(app, "retry", task=item["task"], operation=operation), scheduled)
            self.assertEqual(self.run_action(app, "reconcile", task=item["task"], operation=operation), first)
            self.assertEqual(encode(app.store.load("task:" + item["task"])[0]), old_entry)
            self.assertEqual(app.inbox.operations(), [second["intent"]["operation_id"]])


if __name__ == "__main__":
    unittest.main()
