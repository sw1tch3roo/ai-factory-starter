"""Verify the packaged demo across loopback reconnects and a host restart."""

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

EXAMPLE = Path(__file__).resolve().parent
sys.path.insert(0, str(EXAMPLE.parents[1] / "apps/factory_host/tests"))
from test_host import HostTests


def verify(args):
    with TemporaryDirectory(prefix="portable OSS smoke ") as directory:
        scratch = Path(directory).resolve()
        workspace = scratch / "Owner workspace"
        base = [sys.executable, "-IB", str(EXAMPLE / "prepare.py"), "prepare", str(workspace),
                "--oss-archive", args.oss_archive, "--bootstrap", args.bootstrap, "--release", args.release,
                "--registration", "demo", "--registration", "other"]

        def provision(fixture, node):
            return subprocess.run([*base, "--fixture", fixture, "--node", node],
                                  capture_output=True, text=True, timeout=30)

        missing = str(scratch / "missing")
        assert "Approved Node 24 executable is missing." in provision(args.fixture, missing).stderr
        assert "Assembled offline fixture is missing" in provision(missing, args.node).stderr
        assert not workspace.exists()
        created = provision(args.fixture, args.node)
        assert created.returncode == 0, created.stderr
        assert provision(args.fixture, args.node).returncode == 2

        case = HostTests()
        case.root = workspace / "host"
        case.temp = workspace / "home"

        def check():
            subprocess.run([sys.executable, "-IB", str(EXAMPLE / "prepare.py"), "check", str(workspace)],
                           check=True, capture_output=True, timeout=15)

        def op(installation, cid, verb, fields=None, *, result="succeeded"):
            return case.run_op(cid, f"oss_{verb}", fields or {}, name=installation, result=result)

        def work_state(installation, command_id):
            cursor = 0
            found = None
            while True:
                feed = case.events(cursor, wait=0)
                for event in feed["events"]:
                    if (event["installation"] == installation and event["type"] == "oss_work"
                            and event["data"]["id"] == command_id):
                        found = event["data"]
                cursor = feed["cursor"]
                if cursor == feed["head"]:
                    return found if found and found["state"] in ("observed", "refused", "outcome_unknown") else None

        def run_demo(installation, task, cid):
            status = op(installation, f"{cid}-before", "status")
            envelope = case.request(cid, "oss_run", {
                "task": task, "confirmed": True, "routes_revision": status["routes_revision"],
                "executor_revision": status["executors"]["revision"],
            }, installation)
            case.http("POST", "/api/v1/commands", envelope, disconnect=True)
            assert case.result(cid)["state"] == "scheduled"
            return envelope

        def choose_target(installation, task, sequence):
            agents = op(installation, f"activity-{sequence}", "activity")["agents"]
            return next((agent["target"] for agent in agents if agent["state"] == "running"
                         and agent["phase"] == "triage" and agent["target"]
                         and agent["target"]["id"] == task and agent["target"]["can_hint"]), None)

        def open_target(installation, task, label):
            return case.wait(lambda: choose_target(installation, task, f"{label}-{time.monotonic_ns()}"))

        check()
        with case.run_host():
            registrations = case.http("GET", "/api/v1/wizard")[1]["ready"]["oss"]["registrations"]
            assert {item["id"] for item in registrations} == {"demo", "other"}
            def attach(registration):
                return case.run_op("attach-" + registration, "wizard_install_ready", {
                    "adapter": "oss_contributor", "catalog": "registered-oss", "registration": registration,
                })["id"]

            demo, other = attach("demo"), attach("other")
            assert demo != other
            issue = {"issue": "https://github.com/example/repo/issues/10", "priority": 40}
            task = op(demo, "demo-queue", "queue", issue)["id"]
            other_task = op(other, "other-queue", "queue", issue)["id"]
            assert task != other_task
            first = run_demo(demo, task, "demo-run")
            target = open_target(demo, task, "first")
            # Each HTTP call closes its connection. Keep the host running through a simulated tab gap.
            time.sleep(16)
            assert op(other, "cross-task", "task", {"task": task}, result="failed") == "not_found"
            reopened = open_target(demo, task, "same-tab-address")
            assert reopened["attempt_id"] == target["attempt_id"]
            receipt = op(demo, "safe-advice", "hint",
                         {"id": task, "attempt_id": target["attempt_id"],
                          "text": "Check the empty input before review."})["receipt"]
            assert receipt["state"] == "queued" and receipt["delivered_at"] is None
            finished = case.wait(lambda: work_state(demo, first["id"]))
            assert finished["state"] == "observed", finished
            assert finished["result"]["task"]["status"] == "ready_local", finished
            assert finished["result"]["exit_code"] == 0
            attempt, = finished["result"]["handoff"]["attempts"]
            assert attempt["status"] == "approved" and attempt["spent"] == 1
            final_receipt, = op(demo, "hint-final", "activity")["hint_receipts"]
            assert (final_receipt["state"], final_receipt["task_id"], final_receipt["attempt_id"]) == (
                "delivered", task, target["attempt_id"])
            assert final_receipt["request_id"] == receipt["request_id"] and final_receipt["delivered_at"]
            assert op(demo, "verified-cost", "results")["costs"]["window_activity"]["tokens"]["charged"] == 76
            assert op(other, "other-still-queued", "task", {"task": other_task})["task"]["status"] == "queued"
            print("After a 16-second client gap: same triage attempt, advice delivered, ready_local, 76 tokens.", flush=True)

        check()
        with case.run_host() as host:
            assert op(demo, "reopened-completed", "task", {"task": task})["task"]["status"] == "ready_local"
            assert work_state(demo, first["id"]) == finished
            assert case.http("POST", "/api/v1/commands", first)[0] == 200
            interrupted = run_demo(other, other_task, "uncertain-run")
            open_target(other, other_task, "second")
            host.kill()
            host.wait(timeout=5)

        check()
        with case.run_host():
            unknown = work_state(other, interrupted["id"])
            assert unknown == {"id": interrupted["id"], "task": other_task, "state": "outcome_unknown",
                               "reason": "host_restarted"}, unknown
            assert case.http("POST", "/api/v1/commands", interrupted)[0] == 200
            assert work_state(other, interrupted["id"]) == unknown
            assert work_state(demo, first["id"]) == finished
            print("Reopen preserved both registrations, the completed receipt and the interrupted unknown outcome.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("oss-archive", "bootstrap", "release", "fixture", "node"):
        parser.add_argument("--" + name, required=True)
    verify(parser.parse_args())
