"""Synthetic source and SDK transport for the reviewed guarded queue."""

from contextlib import redirect_stdout
import os
from pathlib import Path
import socket
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch


def serve(request, issue, session):
    os.environ["OSS_WEB_FIXTURE_SOURCE"] = request["source"]
    import hosted_queue as exercise
    import factory
    import factory_quota
    from test_discovery_sources import SourceAPI

    profile = Path(request["profile"])
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", 0))
        except PermissionError:
            pass
        else:
            raise AssertionError("The fixture worker can bind a socket")
    exercise.MODE = "shared"
    exercise.scenario = "hosted"
    exercise.bootstrap = request["bootstrap"]
    exercise.archive = request["release"]
    # The demo has two eligible synthetic inputs and one pre-model skip.
    number = None
    if issue is not None:
        for candidate in (10, 11, 12):
            if issue == exercise.LocalAdaptation.url(candidate):
                number = candidate
        if number is None:
            raise ValueError("The fixture does not own this issue")
    choices = request["args"]["routing"]["selected"]

    def process(select, provider_dir, reports):
        original = factory.RoleAdmission.bind_budget
        original_discover = factory.Factory.discover

        def delay_first(guard, *args, **kwargs):
            value = original(guard, *args, **kwargs)
            if not getattr(guard, "_starter_fixture_waited", False):
                guard._starter_fixture_waited = True
                time.sleep(2)
            return value

        def discover(engine):
            with patch.object(factory, "Api", return_value=SourceAPI()):
                return original_discover(engine)

        with (patch.object(factory_quota, "check", return_value=95),
              patch.object(factory.RoleAdmission, "bind_budget", delay_first),
              patch.object(factory.Factory, "discover", discover)):
            session(request, select)

        if reports and number in (10, 12):
            from types import SimpleNamespace
            import cycle
            cycle.open_rights(SimpleNamespace(root=factory.journal_root()), reports[-1])
        captured = provider_dir / "host-inputs"
        if captured.exists():
            with (profile / ".oss-state" / "synthetic-ingress.ndjson").open("ab") as log:
                log.write(captured.read_bytes())

    def installation(_test):
        return SimpleNamespace(project=Path.cwd(), profile=profile, store=factory.state_store(profile),
                               engine=factory.Factory(profile), at=time.time(), number=number,
                               choices=choices, process=process)

    real_popen = subprocess.Popen

    def launch(argv, *args, **kwargs):
        if (isinstance(argv, (list, tuple)) and Path(argv[0]).name in
                {"fixture-main", "fixture-main-alt", "fixture-builder", "fixture-reviewer"}):
            candidate = Path(argv[0]).resolve(strict=True)
            assert candidate.is_relative_to(Path(os.environ["TMPDIR"]).resolve())
            argv = [request["node"], str(candidate), *argv[1:]]
        return real_popen(argv, *args, **kwargs)

    test = exercise.LocalAdaptation("test_method_reaches_fresh_checks_review_and_reinspection")
    with ((profile / ".oss-state" / "host-fixture.log").open("w") as log, redirect_stdout(log),
          patch.object(exercise.LocalAdaptation, "installation", installation), patch.object(subprocess, "Popen", launch)):
        result = test.run()
        if not result.wasSuccessful():
            print(result.errors, result.failures, file=log, flush=True)
            raise AssertionError("The approved exercise failed")
