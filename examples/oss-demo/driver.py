"""Offline fixture entry point for the existing Starter OSS worker."""

from contextlib import ExitStack, redirect_stdout
import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

# The OSS scheduler keeps its normal activity heartbeat during this operator window.
OPERATOR_WINDOW_SECONDS = 30
ROLES = {"triage": "main", "specification": "main", "implementation": "implement", "review": "review"}


def serve(request, issue, session):
    source = Path(request["source"])
    sys.path[:0] = [str(source / name) for name in ("oss-cycle", "skills/oss-contributor", "tests")]
    import cycle
    import factory
    import factory_quota
    import roles
    from factory_store import get
    from test_discovery_sources import SourceAPI
    from test_role_activity import NOTE, SDK
    from candidate import configure_sdk, install, issue_url

    number = next((value for value in (10, 11, 12) if issue_url(value) == issue), None)
    if issue is not None and number is None:
        raise ValueError("This issue is outside the synthetic exercise")
    with socket.socket() as socket_check:
        try:
            socket_check.bind(("127.0.0.1", 0))
        except PermissionError:
            pass
        else:
            raise RuntimeError("The fixture worker can bind a socket")

    profile = Path(request["profile"])
    node = request["node"]
    reports = []
    with (tempfile.TemporaryDirectory(prefix="demo-provider-") as temporary, ExitStack() as scope,
          (profile / ".oss-state" / "host-fixture.log").open("w") as log, redirect_stdout(log)):
        root = Path(temporary).resolve()
        sdk = root / "node_modules/openclaw"
        sdk.mkdir(parents=True)
        (sdk / "package.json").write_text(json.dumps({"exports": {
            f"./plugin-sdk/{name}": "./sdk.cjs" for name in ("diagnostic-runtime", "plugin-runtime", "agent-runtime")
        }}))
        (sdk / "sdk.cjs").write_text(configure_sdk(f"const EXPECTED_NOTE = {json.dumps(NOTE)};\n" + SDK))
        (root / "package.json").write_text('{"name":"openclaw","version":"2026.12.7"}')
        (root / "scenario").write_text("inventory-exact")
        (root / "dist").mkdir()
        (root / "dist/hook-runner-global-test.mjs").write_text(
            'import sdk from "../node_modules/openclaw/sdk.cjs";\n'
            'export function ensureGlobalHookRunner() { return sdk.getGlobalHookRunner(); }\n'
            'export function getGlobalHookRunnerRegistry() { return sdk.getPluginRuntimeGatewayRequestScope().pluginRegistry; }\n')
        shutil.copytree(source / "oss-cycle/role-guard", root / "role-guard")
        scope.enter_context(patch.object(roles, "__file__", str(root / "roles.py")))
        choices = request["args"]["routing"]["selected"]
        executors = {role: root / identity for role, identity in choices.items()}
        for executable in executors.values():
            executable.write_text('require("./node_modules/openclaw/sdk.cjs").main()'
                                  '.catch(() => { process.exitCode = 75; });\n')
            executable.chmod(0o700)

        specification = install(scope, number or 10, node, reports)
        if number == 11:
            def missing_template(_report):
                raise cycle.Blocked("The synthetic project template is unavailable.")
            scope.enter_context(patch.object(cycle, "template_sections", missing_template))

        def select(*, role, stage, model):
            if ROLES.get(stage) != role or model != "openai/gpt-6.2-sol":
                return None
            if stage == "triage":
                answer = {"verdict": "ACCEPT", "reason": "The fixture returns an incorrect value",
                          "category": "runtime",
                          "policy_sources": [f"https://github.com/example/repo/blob/{'a' * 40}/CONTRIBUTING.md"]}
            else:
                answer = specification() if stage == "specification" else {"stage": stage}
            (root / "answer.json").write_text(json.dumps(answer))
            return executors[role]

        original_budget = factory.RoleAdmission.bind_budget
        original_discover = factory.Factory.discover
        original_popen = subprocess.Popen
        original_run = subprocess.run

        def bind_budget(guard, *args, **kwargs):
            result = original_budget(guard, *args, **kwargs)
            if getattr(guard, "_demo_window_opened", False):
                return result
            guard._demo_window_opened = True
            until = time.monotonic() + OPERATOR_WINDOW_SECONDS
            while time.monotonic() < until:
                guard.check_interruption()
                with guard.store.open() as db:
                    activity = get(db, "activity:" + guard.lease_id)
                    if any(row["lease"] == guard.lease_id and row["state"] == "queued"
                           for row in guard.store.hint_rows(db, time.time())):
                        break
                    if not activity or activity["phase"] != "triage":
                        break
                time.sleep(0.2)
            return result

        def discover(engine):
            with patch.object(factory, "Api", return_value=SourceAPI()):
                return original_discover(engine)

        def launch(argv, *args, **kwargs):
            if isinstance(argv, (list, tuple)) and Path(argv[0]) in executors.values():
                argv = [node, *argv]
            return original_popen(argv, *args, **kwargs)

        def run(argv, *args, **kwargs):
            if list(argv) in (["git", "hash-object", "-t", "blob", "--stdin"],
                              ["git", "hash-object", "--stdin"]):
                data = kwargs["input"]
                digest = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
                return subprocess.CompletedProcess(argv, 0, (digest.hexdigest() + "\n").encode(), b"")
            return original_run(argv, *args, **kwargs)

        for owner, name, callback in (
            (factory_quota, "check", lambda *_: 95),
            (factory.RoleAdmission, "bind_budget", bind_budget),
            (factory.Factory, "discover", discover),
            (subprocess, "Popen", launch),
            (subprocess, "run", run),
        ):
            scope.enter_context(patch.object(owner, name, callback))
        session(request, select)
        if reports and number in (10, 12):
            cycle.open_rights(SimpleNamespace(root=factory.journal_root()), reports[-1])
        captured = root / "host-inputs"
        if captured.exists():
            with (profile / ".oss-state" / "synthetic-ingress.ndjson").open("ab") as ingress:
                ingress.write(captured.read_bytes())
