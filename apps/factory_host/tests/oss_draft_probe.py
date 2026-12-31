"""Physical HTTP probe for private drafts on the approved OSS exercise."""

import json
from pathlib import Path
import shutil
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[3]), str(Path(__file__).resolve().parent)]
import test_host as harness
from apps.factory_host.oss_ready import ACTIONS, tree_digest


def probe(oss_source, fixture, node, saved_note=False):
    case = harness.HostTests()
    case.setUp()
    try:
        catalog = {}
        for name in ("sample", "demo", "other"):
            root = case.temp / name
            root.mkdir(mode=0o700)
            shutil.copytree(oss_source, root / "source")
            shutil.copytree(fixture, root / "fixture")
            (root / "fixture").chmod(0o700)
            if name == "demo":
                (root / "fixture/extra.txt").write_text("Different fixture tree.\n")
            (root / "source/.oss-state").mkdir(mode=0o700)
            profile = root / "oss-openclaw-demo"
            profile.mkdir(mode=0o700)
            (profile / ".oss-profile").write_text("oss-contributor\n")
            for subdir in ("home", "state", "workspace", "workspace/oss-runs", ".oss-state"):
                (profile / subdir).mkdir(mode=0o700)
            shutil.copyfile(root / "source/sdd.chatgpt.example.json", profile / "sdd.json")
            catalog[name] = {"root": str(root), "profile": profile.name, "owner_id": 48866003,
                             "projects": {"example/repo": 124 if name == "other" else 123},
                             "fixture": {"sha256": tree_digest(root / "fixture"), "node": node}}
        config_path = case.root / "host.json"
        config = json.loads(config_path.read_text())
        config["oss_catalog"] = catalog
        config["permissions"] += ["wizard_install_ready", *sorted(ACTIONS)]
        config_path.write_text(json.dumps(config))

        def op(name, command, action, args=None):
            return case.run_op(command, action, args or {}, name=name)

        def write(method, path, body):
            return case.http(method, path, body, headers={"Origin": case.origin})

        def wait_for_package(name, command):
            cursor = 0
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                feed = case.events(cursor, wait=250)
                cursor = feed["cursor"]
                for event in feed["events"]:
                    if event["installation"] == name and event["type"] == "oss_work":
                        data = event["data"]
                        if data["id"] == command and data["state"] in ("observed", "refused", "outcome_unknown"):
                            return data
            raise AssertionError("No terminal OSS pass event")

        with case.run_host(console=True):
            def attach(registration):
                return op("routes", f"attach-{registration}", "wizard_install_ready",
                          {"adapter": "oss_contributor", "catalog": "registered-oss",
                           "registration": registration})["id"]

            def registrations():
                status, payload = case.http("GET", "/api/v1/wizard")
                assert status == 200
                return {entry["id"]: entry for entry in payload["ready"]["oss"]["registrations"]}

            displayed = registrations()
            assert displayed["sample"]["example_key"] == "synthetic-parser-10"
            for name in ("demo", "other"):
                assert displayed[name]["execution"] == "synthetic_fixture"
                assert "example_key" not in displayed[name]

            demo, other = attach("sample"), attach("demo")
            queued = op(demo, "queue-demo", "oss_queue",
                        {"issue": "https://github.com/example/repo/issues/10", "priority": 30})
            task = queued["id"]
            status = op(demo, "demo-status", "oss_status")
            op(demo, "demo-run", "oss_run", {"task": task, "confirmed": True,
               "routes_revision": status["routes_revision"], "executor_revision": status["executors"]["revision"]})

            def target():
                result = op(demo, f"active-{time.monotonic_ns()}", "oss_activity")
                return next((row["target"] for row in result["agents"]
                             if row["phase"] == "triage" and row["target"] and row["target"]["can_hint"]), None)

            active = case.wait(target)
            phase = f"{task}/{active['attempt_id']}/triage"
            path = f"/api/v1/oss-hint-drafts/{demo}/{phase}"
            foreign = f"/api/v1/oss-hint-drafts/{other}/{phase}"
            wrong_stage = path.removesuffix("triage") + "specification"
            wrong_attempt = f"/api/v1/oss-hint-drafts/{demo}/{task}/{'0' * 32}/triage"
            draft = "Private unsent synthetic note. Do not include it in the event feed."
            save = {"revision": 0, "text": draft}
            assert case.http("GET", path) == (200, {"text": None, "revision": 0, "sendable": True})
            assert case.http("PUT", path, save) == (403, {"error": "origin_denied"})
            for mismatch in (foreign, wrong_stage, wrong_attempt):
                assert write("PUT", mismatch, save) == (409, {"error": "stale_address"})
            assert write("PUT", path, save | {"context": "extra"}) == (400, {"error": "invalid_fields"})
            assert write("PUT", path, save) == (200, {"text": draft, "revision": 1, "sendable": True})
            # A fresh socket (and the same owner) restores the draft without enqueueing a hint.
            assert case.http("GET", path) == (200, {"text": draft, "revision": 1, "sendable": True})
            assert case.http("GET", wrong_stage)[1]["text"] is None
            assert case.http("GET", foreign)[1]["text"] is None
            assert not op(demo, "before-send", "oss_activity")["hint_receipts"]

            explicit = "Check the empty input."
            args = {"id": task, "attempt_id": active["attempt_id"]}
            revision = 1
            if saved_note:
                stale = case.request("stale-hint", "oss_hint", args | {"draft": {"phase": "triage", "revision": 1}}, demo)
                assert write("PUT", path, {"revision": 1, "text": explicit}) == (
                    200, {"text": explicit, "revision": 2, "sendable": True})
                assert case.http("POST", "/api/v1/commands", stale) == (409, {"error": "draft_changed"})
                assert case.http("GET", "/api/v1/commands/stale-hint") == (404, {"error": "unknown_command"})
                assert not op(demo, "after-stale", "oss_activity")["hint_receipts"]
                wrong = case.request("wrong-installation", "oss_hint", stale["args"], "routes")
                assert case.http("POST", "/api/v1/commands", wrong) == (403, {"error": "conversation_denied"})
                revision = 2
                args |= {"draft": {"phase": "triage", "revision": revision}}
            else:
                args |= {"text": explicit}
            command = case.request("separate-hint", "oss_hint", args, demo)
            case.http("POST", "/api/v1/commands", command, disconnect=True)
            sent = case.result("separate-hint")["receipt"]
            for verb, body in (("PUT", {"revision": revision, "text": "Delayed edit."}),
                               ("DELETE", {"revision": revision})):
                assert write(verb, path, body) == (409, {"error": "draft_changed"})

            finished = wait_for_package(demo, "demo-run")
            assert finished["state"] == "observed" and finished["result"]["task"]["status"] == "ready_local"
            receipt, = op(demo, "after-send", "oss_activity")["hint_receipts"]
            assert (receipt["state"], receipt["request_id"], receipt["task_id"], receipt["attempt_id"]) == (
                "delivered", sent["request_id"], task, active["attempt_id"])
            evidence = case.temp / "sample/oss-openclaw-demo/.oss-state/synthetic-ingress.ndjson"
            invocations = [json.loads(line)["message"] for line in evidence.read_text().splitlines()]
            assert sum(explicit in message for message in invocations) == 1
            assert all(draft not in message for message in invocations)
            assert len(invocations) == 4
            if saved_note:
                assert receipt["stage"] == "triage"
                command_row = case.http("GET", "/api/v1/commands/separate-hint")[1]
                assert command_row["draft"] == {"id": task, "attempt_id": active["attempt_id"],
                                                 "phase": "triage", "revision": revision}
            saved_text = explicit if saved_note else draft
            archived = {"text": saved_text, "revision": revision + 1, "sendable": False}
            assert case.http("GET", path) == (200, archived)
            assert write("PUT", path, {"revision": revision + 1, "text": "Too late."}) == (409, {"error": "stale_address"})
            cursor = 0
            while True:
                feed = case.events(cursor, wait=0)
                assert all(text not in json.dumps(feed) for text in (draft, explicit))
                cursor = feed["cursor"]
                if cursor == feed["head"]:
                    break
            ledger = op(demo, "ledger-before-restart", "oss_results")["costs"]["window_activity"]["tokens"]
            assert ledger["measured"] == ledger["charged"] and ledger["charged"] > 0
            state = case.http("GET", "/api/v1/state")[1]
            assert all(text not in json.dumps(state) for text in (draft, explicit))
            installations = {entry["id"]: entry for entry in state["installations"]}
            assert installations[demo]["example_key"] == "synthetic-parser-10"
            assert "example_key" not in installations[other]
            marker = case.temp / "sample/fixture/changed"
            marker.touch()
            try:
                assert "example_key" not in registrations()["sample"]
            finally:
                marker.unlink()
            former = case.token

        with case.run_host(console=True):
            assert case.http("GET", path) == (403, {"error": "conversation_denied"})
            assert write("DELETE", path, {"revision": revision + 1}) == (403, {"error": "conversation_denied"})
            assert case.http("GET", "/api/v1/commands/separate-hint") == (403, {"error": "conversation_denied"})
        with case.run_host(console=True, previous_token=former):
            assert case.resumed and case.http("GET", path) == (200, archived)
            assert case.http("POST", "/api/v1/commands", command)[0] == 200
            assert case.http("GET", path) == (200, archived)
            assert write("DELETE", path, {"revision": revision + 1}) == (
                200, {"text": None, "revision": revision + 2, "sendable": False})
            assert write("PUT", path, {"revision": revision + 1, "text": draft}) == (409, {"error": "draft_changed"})
            assert case.http("POST", "/api/v1/commands", command)[0] == 200
            assert draft not in json.dumps(case.events(0, wait=0))
            assert explicit not in json.dumps(case.events(0, wait=0))
            resumed_ledger = op(demo, "ledger-after-restart", "oss_results")["costs"]["window_activity"]["tokens"]
            assert resumed_ledger == ledger
            if saved_note:
                conflicting = command | {"args": args | {"draft": {"phase": "triage", "revision": revision + 2}}}
                assert case.http("POST", "/api/v1/commands", conflicting) == (409, {"error": "command_conflict"})
        print("Two OSS installations: exact address, owner restore, archived draft, CAS fencing and one actual hint.")
        print(f"Measured and charged tokens after restart and replay: {ledger['charged']}.")
        print("Sealed example identity distinguishes exact fixture and repository from misleading labels and bindings.")
    finally:
        case.doCleanups()


if __name__ == "__main__":
    source, fixture, node = map(Path, sys.argv[1:4])
    assert sys.argv[4:] in ([], ["--saved-note"])
    probe(source.resolve(), fixture.resolve(), str(node.resolve()), bool(sys.argv[4:]))
