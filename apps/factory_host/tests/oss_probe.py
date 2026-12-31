"""Replay the OSS host contract against two physical local processes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

from tempfile import TemporaryDirectory

root, oss, fixture, node = (Path(arg).resolve() for arg in sys.argv[1:])
sys.path[:0] = [str(root), str(root / "apps/factory_host/tests")]
import test_host as h
from apps.factory_host.oss_ready import ACTIONS, tree_digest

case = h.HostTests()
case.setUp()
try:
    with TemporaryDirectory() as scratch:
        binding = Path(scratch).resolve()
        (binding / "synthetic-unshared").write_text("synthetic scope marker")
        profile = binding / "oss-openclaw-demo"
        profile.mkdir(mode=0o700)
        (profile / ".oss-profile").write_text("oss-contributor\n")
        for path in ("home", "state", "workspace", "workspace/oss-runs", ".oss-state"):
            (profile / path).mkdir(mode=0o700)
        source = binding / "source"
        shutil.copytree(oss, source)
        (source / ".oss-state").mkdir(mode=0o700)
        shutil.copyfile(source / "sdd.chatgpt.example.json", profile / "sdd.json")
        shutil.copytree(fixture, binding / "fixture")
        second = binding / "independent"
        second.mkdir(mode=0o700)
        shutil.copytree(source, second / "source")
        shutil.copytree(profile, second / profile.name)

        def oss_cli(*args):
            rules = ("(version 1) (allow default) (deny network*) (deny file-write*) "
                     f'(allow file-write* (subpath {json.dumps(str(source / ".oss-state"))}) '
                     f'(subpath {json.dumps(str(profile / "home"))}) (literal "/dev/null"))')
            command = ["/usr/bin/sandbox-exec", "-p", rules, sys.executable, "-B",
                       str(source / "oss-cycle/factory.py"), str(profile), *args]
            result = subprocess.run(command, env={"PATH": "", "HOME": str(profile / "home"), "TMPDIR": str(profile / "home"),
                                         "LC_ALL": "C"},
                                    capture_output=True, timeout=12)
            assert result.returncode == 0, result.stderr.decode()
            return json.loads(result.stdout)

        config_path = case.root / "host.json"
        config = json.loads(config_path.read_text())
        config["permissions"] += ["wizard_install_ready", *sorted(ACTIONS)]
        config["oss_catalog"] = {"demo": {"root": str(binding), "profile": profile.name,
                                         "projects": {"example/repo": 123}, "owner_id": 48866003,
                                         "fixture": {"sha256": tree_digest(binding / "fixture"), "node": str(node)}}}
        config["oss_catalog"]["independent"] = config["oss_catalog"]["demo"] | {"root": str(second), "fixture": None}
        # Registrations use nonoverlapping roots.
        config["oss_catalog"]["demo"]["root"] = str(binding / "demo")
        (binding / "demo").mkdir(mode=0o700)
        for item in (source, profile, binding / "fixture"):
            item.rename(binding / "demo" / item.name)
        source = binding / "demo" / "source"
        profile = binding / "demo" / profile.name
        config_path.write_text(json.dumps(config))
        try:
            with case.run_host():
                ready = case.http("GET", "/api/v1/wizard")[1]["ready"]
                assert ready["oss"]["registrations"][0]["execution"] == "synthetic_fixture"
                install = case.run_op("attach-oss", "wizard_install_ready",
                                      {"adapter": "oss_contributor", "catalog": "registered-oss", "registration": "demo"})
                name = install["id"]

                other = case.run_op("attach-independent", "wizard_install_ready",
                                    {"adapter": "oss_contributor", "catalog": "registered-oss", "registration": "independent"})["id"]

                def op(cid, action, args=None, status="succeeded"):
                    return case.run_op(cid, "oss_" + action, args or {}, result=status, name=name)

                status = op("status-early", "status")
                assert status["engine"]["mode"] == "shared"
                assert status["limits"]["quota_stop"] == 70
                assert op("foreign", "queue", {"issue": "https://github.com/foreign/repo/issues/10",
                                               "priority": 50}, "failed") == "oss_scope_denied"
                limits = {"expected_limits_revision": status["factory"]["control"]["limits_revision"],
                          "quota_stop": 40, "confirmed": True}
                assert op("unconfirmed-limit", "limits", limits | {"confirmed": False}, "failed") == "confirmation_required"
                op("limit", "limits", limits)
                updated = op("status-saved", "status")
                assert updated["limits"]["quota_stop"] == 40
                assert updated["factory"]["control"]["limits_revision"] != limits["expected_limits_revision"]
                assert op("stale-limit", "limits", limits, "failed") == "limits_changed"
                routing = status["executors"]
                default_choices = routing["selected"]
                choice = {"expected_revision": routing["revision"], "selected": default_choices, "confirmed": True}
                assert op("wrong-route-role", "routes", choice | {"selected": default_choices | {"main": "fixture-reviewer"}},
                          "failed") == "oss_executor_denied"
                changed = op("route-edit", "routes", choice | {"selected": default_choices | {"main": "fixture-main-alt"}})
                assert changed["revision"] == routing["revision"] + 1
                selected = status["selection"]
                edited = {"expected_revision": selected["revision"], "confirmed": True,
                          "settings": selected["settings"] | {"languages": {"go": "Go", "js": "JavaScript"},
                                                             "min_stars": 500, "preferred_projects": {"example/repo": "js"}}}
                current = op("selection-edit", "selection", edited)
                assert current["settings"]["min_stars"] == 500
                assert op("selection-stale", "selection", edited, "failed") == "oss_selection_changed"
                op("pause", "pause", {"confirmed": True})
                assert case.state(name)["control"]["paused"]
                op("resume", "resume", {"confirmed": True})
                assert not case.state(name)["control"]["paused"]
                op("experience-on", "experience", {"mode": "on", "confirmed": True})
                queued = op("queue", "queue", {"issue": "https://github.com/example/repo/issues/10", "priority": 50})
                task = queued["id"]
                assert case.run_op("foreign-task", "oss_task", {"task": task}, name=other,
                                   result="failed") == "not_found"
                run_args = {"task": task, "confirmed": True, "routes_revision": status["routes_revision"],
                            "executor_revision": changed["revision"]}
                assert case.run_op("unavailable-executor", "oss_run", run_args, name=other,
                                   result="failed") == "oss_guarded_runner_required"
                expired = case.request("expired-run", "oss_run", run_args, name)
                expired["expires_at"] = 1
                assert case.http("POST", "/api/v1/commands", expired)[0] == 409
                def terminal(command):

                    cursor = 0
                    while True:
                        page = case.events(cursor, wait=0)
                        for row in page["events"]:
                            if row["type"] == "oss_work" and row["data"]["id"] == command:
                                if row["data"]["state"] not in ("scheduled", "started"):
                                    return row["data"]
                        if page["cursor"] == page["head"]:
                            return None
                        cursor = page["cursor"]

                op("stale-routes", "run", run_args | {"routes_revision": "0" * 64})
                assert case.wait(lambda: terminal("stale-routes"))["reason"] == "oss_routes_changed"
                assert op("no-stale-spend", "handoff", {"task": task})["attempts"] == []
                req = case.request("process-task", "oss_run", run_args, name)
                case.http("POST", "/api/v1/commands", req, disconnect=True)
                assert case.result(req["id"])["state"] == "scheduled"
                assert case.http("POST", "/api/v1/commands", req)[0] == 200
                assert case.http("POST", "/api/v1/commands",
                                 req | {"args": run_args | {"confirmed": False}})[0] == 409
                for number in range(30):
                    agents = op(f"activity-{number}", "activity")["agents"]
                    if observed := next((agent for agent in agents if agent["state"] == "running"
                                         and agent["phase"] == "triage" and agent["target"]
                                         and agent["target"]["can_hint"]), None):
                        assert observed["assignment"]["repo"] == "example/repo"
                        assert observed["phase"] in ("triage", "specification", "implementation", "review")
                        assert observed["target"]["id"] == task
                        assert observed["target"]["can_hint"] and not observed["target"]["can_pause"]
                        target = observed["target"]
                        note = "Check the synthetic regression for this task."
                        hint = {"id": task, "attempt_id": target["attempt_id"], "text": note}
                        assert op("live-route-edit", "routes", choice | {"expected_revision": changed["revision"]},
                                  "failed") == "oss_runner_busy"
                        assert op("wrong-attempt", "hint", hint | {"attempt_id": "f" * 32},
                                  "failed") == "hint_unavailable"
                        assert case.run_op("wrong-installation", "oss_hint", hint, name=other,
                                           result="failed") == "not_found"
                        expired_hint = case.request("past-hint", "oss_hint", hint, name) | {"expires_at": 1}
                        assert case.http("POST", "/api/v1/commands", expired_hint)[0] == 409
                        hint_command = case.request("exact-hint", "oss_hint", hint, name)
                        assert case.http("POST", "/api/v1/commands", hint_command)[0] == 202
                        queued_hint = case.result("exact-hint")["receipt"]
                        assert case.http("POST", "/api/v1/commands", hint_command)[0] == 200
                        assert queued_hint["state"] == "queued" and queued_hint["delivered_at"] is None
                        print("Live OSS address and role phase observed:", observed["phase"], flush=True)
                        break
                else:
                    raise AssertionError("no live role phase was observed through HTTP")

                finished = case.wait(lambda: terminal(req["id"]))
                available_roles = op("status-after", "status")["routes"]
                assert all(route["role"] for route in available_roles.values())
                print("Work", finished["state"], finished.get("reason"), "stages", sorted(available_roles), flush=True)
                assert finished["state"] == "observed", finished
                assert finished["result"]["exit_code"] == 0
                launches = finished["result"]["applied_executors"]
                assert [row["executor"] for row in launches] == [
                    "fixture-main-alt", "fixture-main-alt", "fixture-builder", "fixture-reviewer"]
                assert {row["revision"] for row in launches} == {changed["revision"]}
                receipt, = op("delivered", "activity")["hint_receipts"]
                assert receipt["state"] == "delivered" and receipt["request_id"] == queued_hint["request_id"]
                assert receipt["task_id"] == task and receipt["attempt_id"] == target["attempt_id"]
                assert op("expired-address", "hint", hint, "failed") == "hint_unavailable"
                provider_data = [json.loads(line) for line in
                                 (profile / ".oss-state" / "synthetic-ingress.ndjson").read_text().splitlines()]
                assert len(provider_data) == 4 and sum(note in row["message"] for row in provider_data) == 1
                assert note in provider_data[0]["message"]
                print("Live queued hint delivered once at triage. Applied four role bindings at revision", changed["revision"])
                assert case.state()["id"] == "routes"
            with case.run_host():
                assert terminal(req["id"]) == finished
                handoff = op("handoff", "handoff", {"task": task})
                attempt, = handoff["attempts"]
                assert attempt["status"] == "approved" and attempt["spent"] == 1, attempt
                metrics = op("results-now", "results")
                cost = metrics["costs"]["window_activity"]
                assert cost["attempts"] == 1 and cost["tokens"]["charged"] == 76 and cost["tokens"]["reserved"] == 0
                assert metrics["accepted"] == 0 and metrics["assessed"] == 0
                direct = oss_cli("starter", "status", "--task", task)["attempts"][0]
                assert (direct["request_id"], direct["packet_hash"], direct["spent"]) == (
                    attempt["request_id"], attempt["packet_hash"], attempt["spent"])
                assert oss_cli("results")["costs"] == metrics["costs"]
                print("HTTP and CLI agree:", json.dumps(cost, sort_keys=True), flush=True)
                decision = op("rights-now", "rights_status")
                right, = decision["repositories"]
                assert set(right) == {"owner_id", "repo_id", "policy", "revision", "autonomous", "decision", "actions"}
                grant = {"project": "example/repo", "owner_id": right["owner_id"], "repo_id": right["repo_id"],
                         "policy": right["policy"], "expected_revision": right["revision"], "actions": ["open", "update"],
                         "confirmed": True}
                assert op("rights-foreign", "rights_decide", grant | {"project": "foreign/repo"}, "failed") == "oss_scope_denied"
                assert op("rights-unconfirmed", "rights_decide", grant | {"confirmed": False}, "failed") == "confirmation_required"
                approved = op("rights-grant", "rights_decide", grant)
                assert approved["decision"] == "granted" and approved["actions"] == ["open", "update"]
                assert op("rights-stale", "rights_decide", grant, "failed") == "rights_stale_decision"
                # A broken execution fixture cannot remove the owner's ability to revoke rights.
                driver = binding / "demo" / "fixture" / "driver.py"
                approved_driver = driver.read_bytes()
                driver.write_bytes(approved_driver + b"\n# Synthetic pin drift.\n")
                try:
                    op("unavailable-next", "pass", {"confirmed": True, "executor_revision": changed["revision"]})
                    no_runner = case.wait(lambda: terminal("unavailable-next"))
                    assert no_runner["reason"] == "oss_guarded_runner_required"
                    revoked = op("rights-revoke", "rights_decide",
                                 grant | {"actions": [], "expected_revision": approved["revision"]})
                finally:
                    driver.write_bytes(approved_driver)
                assert revoked["decision"] == "revoked" and not revoked["actions"]
                assert case.state(name)["write_readiness"] == "external_transport_unavailable"
                print("Rights pending → granted → revoked, write transport unavailable", flush=True)
                op("experience-off", "experience", {"mode": "off", "confirmed": True})
                op("experience-clear", "experience", {"mode": "clear", "confirmed": True})
                reverted = op("route-revert", "routes", choice | {"expected_revision": changed["revision"]})
                assert reverted["revision"] == changed["revision"] + 1
                second_task = op("queue-alternate", "queue",
                                 {"issue": "https://github.com/example/repo/issues/12", "priority": 40})["id"]
                op("run-alternate", "run", run_args | {"task": second_task, "executor_revision": reverted["revision"]})
                later = case.wait(lambda: terminal("run-alternate"))
                assert later["result"]["task"]["status"] == "ready_local", later
                assert [row["executor"] for row in later["result"]["applied_executors"]] == [
                    "fixture-main", "fixture-main", "fixture-builder", "fixture-reviewer"]
                assert {row["revision"] for row in later["result"]["applied_executors"]} == {reverted["revision"]}
                assert terminal(req["id"]) == finished
                print("Later pass used a different main executor. Prior pass retained its revision.")
                discovery = op("search", "discover")
                assert discovery["state"] == "requested"
                searched = case.wait(lambda: terminal("search"))
                assert searched["result"]["last_discovery"]["state"] == "completed", searched
                assert searched["result"]["last_discovery"]["reads"] > 0
                print("Discovery accepted then completed:", searched["result"]["last_discovery"]["reads"], "reads")
                rejected = op("queue-skip", "queue", {"issue": "https://github.com/example/repo/issues/11", "priority": 40})["id"]
                op("run-skip", "run", run_args | {"task": rejected, "executor_revision": reverted["revision"]})
                skipped = case.wait(lambda: terminal("run-skip"))
                assert skipped["result"]["task"]["status"] == "rejected", skipped
                assert not skipped["result"]["applied_executors"]
                op("stop", "stop", {"confirmed": True})
                assert case.state(name)["control"]["paused"]
                retry = case.request("exact-retry", "oss_retry", {"id": rejected, "confirmed": True}, name)
                assert case.http("POST", "/api/v1/commands", retry)[0] == 202
                saved_retry = case.result("exact-retry")
                assert saved_retry["message"] and len(saved_retry["request_id"]) == 36
                assert op("retry-result", "task", {"task": rejected})["task"]["status"] == "queued"
                assert case.http("POST", "/api/v1/commands", retry)[0] == 200
                assert case.state(name)["control"]["paused"]
                retry_cost = op("cost-after-retry", "results")["costs"]["window_activity"]["tokens"]
                assert retry_cost["charged"] == 152 and retry_cost["reserved"] == 0
                print("Pre-model skip, stopped retry and exact replay matched. Two paid fixture passes charged 152 tokens.")
                assert oss_cli("rights", "status")["data"]["repositories"][0]["decision"] == "revoked"
                print("Two isolated registrations; expiry, changed replay and foreign task refused.", flush=True)
        finally:
            trace = profile / ".oss-state" / "host-fixture.log"
            if trace.exists():
                print(trace.read_text(), flush=True)
finally:
    case.doCleanups()
