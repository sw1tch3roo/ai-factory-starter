"""Exercise a clean built release using only a simulated OS dialog."""

from contextlib import ExitStack, closing
import hashlib
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


def import_app(package):
    source = package / "Contents/Resources/source"
    sys.path.insert(0, str(source))
    from apps.factory_host import local
    sys.path.insert(0, str(source / "apps/factory_host/tests"))
    from test_host import HostTests
    return local, HostTests


class Dialog:
    def __init__(self, action, root):
        self.action, self.root = action, root
        self.notes = []

    def select_action(self):
        return self.action

    def select_path(self, create):
        return self.root

    def show(self, message):
        self.notes.append(message)

    def connect(self, address, code):
        self.address, self.code = address, code


def invoke(local, root, action):
    dialog = Dialog(local.ACTIONS[action], root)
    assert local.main([], dialog=dialog) == 0, dialog.notes
    return dialog


def scope(origin):
    target = urlsplit(origin)
    with closing(http.client.HTTPConnection(target.hostname, target.port, timeout=5)) as client:
        client.request("GET", "/")
        result = client.getresponse()
        assert result.status == 200
        return re.search(rb'data-launch-scope="([0-9a-f]+)"', result.read())[1].decode()


def pair(HostTests, dialog, previous=None):
    api = HostTests()
    api.origin, api.token = dialog.address, None
    launch = scope(api.origin)
    http = api.http

    def scoped(method, path, body=None, *, headers=None, **options):
        return http(method, path, body, headers={"X-Switchyard-Launch": launch} | (headers or {}), **options)

    api.http = scoped
    assert api.http("GET", "/api/v1/state")[0] == 401
    payload = {"code": dialog.code, "previous_token": previous}
    status, response = api.http("POST", "/api/v1/pair", payload)
    assert status == 201
    api.token = hashlib.sha256((launch + response["token"]).encode()).hexdigest()
    assert api.http("POST", "/api/v1/pair", payload)[0] == 401
    return api, response["resumed"]


def main(package, browser=None, node=None):
    local, HostTests = import_app(package)
    if sys.platform == "darwin":
        result = subprocess.run([str(package / "Contents/MacOS/Switchyard"), "--doctor"],
                                capture_output=True, text=True, check=True)
        assert result.stdout.startswith("Ready:")
    with tempfile.TemporaryDirectory(prefix="local-launch-") as work, ExitStack() as cleanup:
        root = Path(work).resolve() / "Owner A state"
        other = root.with_name("Owner B state")
        first = invoke(local, root, 1)
        cleanup.callback(invoke, local, root, 2)
        api, resumed = pair(HostTests, first)
        assert not resumed
        api.run_op("resume", "resume", {})
        address = api.opened("open", "route-return")
        thread = {"installation": "routes"} | {k: address[k] for k in ("session", "generation", "plan_version")}
        draft = thread | {"revision": 1, "text": "A private return-routing draft"}
        assert api.http("POST", "/api/v1/console/draft", draft)[0] == 200
        issued = invoke(local, root, 0)
        assert issued.address == first.address
        superseding = invoke(local, root, 0)
        assert api.http("POST", "/api/v1/pair", {"code": issued.code, "previous_token": None})[0] == 401
        again, resumed = pair(HostTests, superseding)
        assert resumed and again.result("open") == address
        assert api.http("GET", "/api/v1/state")[0] == 401
        row = again.http("POST", "/api/v1/console/thread", thread)
        assert row[0] == 200 and draft["text"] in json.dumps(row[1])

        foreign = invoke(local, other, 1)
        cleanup.callback(invoke, local, other, 2)
        second, resumed = pair(HostTests, foreign)
        assert not resumed and second.state()["sessions"] == []
        assert second.http("GET", "/api/v1/commands/open")[0] == 404
        second.run_op("resume", "resume", {})
        second_address = second.opened("open", "route-return")
        assert second_address["session"] != address["session"]

        again.run_op("submit", "submit", {"address": address, "text": draft["text"], "mode": "queue"})
        check = again.event(address["session"], "factory_verification")
        assert check["data"]["verdict"] == "ready_for_review"
        again.event(address["session"], "turn_finished", lambda data: data["status"] == "completed")
        packet = check["data"]["packet_hash"]
        verified = again.run_op("inspect", "inspect", {"address": address, "packet": packet})
        assert verified["proposal"]["return"] == "returns"
        again.run_op("review", "review", {"address": address, "packet": packet, "decision": "approved"})
        invoke(local, root, 2)
        moved = root.with_name("Moved Owner A state")
        root.rename(moved)
        # The moved directory is stopped before its next start.
        cleanup.pop_all()
        cleanup.callback(invoke, local, other, 2)
        restarted = invoke(local, moved, 0)
        cleanup.callback(invoke, local, moved, 2)
        after, resumed = pair(HostTests, restarted)
        assert resumed and after.result("open") == address
        assert after.result("review")["decision"] == "approved"
        assert second.result("open") == second_address
        moved.chmod(0o755)
        try:
            blocked = Dialog(local.ACTIONS[0], moved)
            assert local.main([], dialog=blocked) == 1 and not hasattr(blocked, "code")
        finally:
            moved.chmod(0o700)
        print("Local control: private folders, two owners, rotation, real check, review, stop, move and restart passed.")
        if browser:
            browser_root = Path(work).resolve() / "Browser owner"
            dialog = invoke(local, browser_root, 1)
            cleanup.callback(invoke, local, browser_root, 2)
            run = Path(work)
            driver = Path(__file__).with_name("local_browser.mjs")
            with subprocess.Popen([node, str(driver)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, cwd=run) as child:
                try:
                    child.stdin.write(json.dumps({"chrome": browser, "profile": str(run / "browser-profile"),
                                                  "address": dialog.address, "code": dialog.code}) + "\n")
                    child.stdin.flush()
                    assert child.stdout.readline().strip() == "reconnect"
                    again = invoke(local, browser_root, 0)
                    child.stdin.write(json.dumps({"address": again.address, "code": again.code}) + "\n")
                    child.stdin.flush()
                    assert child.stdout.readline().strip() == "passed"
                    child.stdin.close()
                    assert child.wait(timeout=10) == 0
                finally:
                    if child.poll() is None:
                        child.terminate()
            print("Chromium: local pairing, real verification, review and a fresh tab with owner reauthorization passed.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), *sys.argv[2:])
