"""Constrained subprocess entry point for the approved OSS CLI and observers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

RIGHTS_FIELDS = ("owner_id", "repo_id", "policy", "revision", "autonomous", "decision", "actions")
TASK_ID = re.compile(r"[0-9a-f]{32}")
ERRORS = {"rights_stale_decision", "rights_invalid_decision", "confirmation_required", "not_found",
          "busy", "blocked", "unavailable", "factory_busy", "invalid", "invalid_request", "hint_unavailable",
          "hint_pending", "limits_changed", "request_conflict", "paused", "stopped", "restart_required"}


class Refused(Exception):
    pass


def require(condition, code="invalid_fields"):
    if not condition:
        raise Refused(code)


def shape(data, fields):
    require(isinstance(data, dict) and set(data) == set(fields.split()))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def cli(factory, profile, *command):
    with redirect_stdout(StringIO()) as output:
        code = factory.main([str(profile), *map(str, command)])
    try:
        result = json.loads(output.getvalue())
    except ValueError:
        raise Refused("oss_operation_blocked") from None
    if code:
        error = result.get("code")
        raise Refused(error if isinstance(error, str) and error in ERRORS else "oss_operation_blocked")
    return result


def rights(controller, request):
    response = control(controller, "rights_status", {})
    allowed = {value: name for name, value in request["projects"].items()}
    return [{key: row[key] for key in RIGHTS_FIELDS} | {"project": allowed[row["repo_id"]]}
            for row in response["repositories"]
            if row["repo_id"] in allowed and row["owner_id"] == request["owner_id"]]


def control(controller, action, params, **meta):
    response = controller.handle({"action": action, "params": params} | meta)
    if not response["ok"]:
        raise Refused(response["code"] if response["code"] in ERRORS else "oss_operation_blocked")
    return response["data"]


def selected(factory, profile):
    settings = cli(factory, profile, "selection-settings")
    return {"settings": settings, "revision": sha256(canonical(settings).encode()).hexdigest()}


def attempts(factory, profile, task):
    require(isinstance(task, str) and TASK_ID.fullmatch(task))
    shared = cli(factory, profile, "starter", "status", "--task", task)
    rows = []
    for attempt in shared.get("attempts", ()):
        projected = {key: attempt[key] for key in ("request_id", "revision", "packet_hash", "status", "spent", "reserved",
                                                    "spend_unit", "verification", "decision") if key in attempt}
        if effect := attempt.get("effect"):
            intent, receipt = effect.get("intent") or {}, effect.get("receipt") or {}
            projected["operation"] = {"id": intent.get("operation_id"), "outcome": receipt.get("outcome")}
        rows.append(projected)
    return {"mode": shared["mode"], "attempts": rows}


def execute(request, current=None):
    if request["expires_at"] is not None:
        require(int(time.time() * 1000) < request["expires_at"], "expired_operation")
    source = Path(request["source"])
    sys.path.insert(0, str(source / "oss-cycle"))
    import factory
    from factory_controller import Controller, hosted_controller, LIMITS
    from factory_store import get
    from routes import STAGE_ROLES, read_settings

    profile = factory.profile_path(Path(request["profile"]))
    require(factory.PROJECT == source, "oss_source_changed")
    action, args = request["action"], request["args"]
    store = factory.state_store(profile)
    def summary():
        return factory.read_summary(profile)

    controller = current or Controller(profile, summary)
    if action == "bind":
        shape(args, "")
        return cli(factory, profile, "starter", "bind", "--bootstrap", request["bootstrap"], "--archive",
                   request["release"])
    try:
        with store.open() as db:
            require(store.settings(db)["workers"] == [str(profile)], "oss_scope_denied")
            repositories = {row["repo"] for row in db.execute("SELECT DISTINCT repo FROM jobs WHERE kind <> 'healing'")}
            require(repositories <= request["projects"].keys(), "oss_scope_denied")
    except FileNotFoundError:
        raise Refused("oss_binding_required") from None
    if action in ("status", "serve_pass"):
        stage_routes = read_settings(profile / "sdd.json") or {}
        route_revision = sha256(canonical(stage_routes).encode()).hexdigest()
    if action == "status":
        shape(args, "command_request_id")
        observed = control(controller, "status", {})
        limits = {key: observed["budgets"][key] for key in LIMITS}
        limits.update(quota_stop=observed["control"]["quota_stop"],
                      max_parallel=observed["control"]["max_parallel"])
        revision = observed["control"]["limits_revision"]
        return {"factory": observed, "selection": selected(factory, profile), "limits": limits,
                "limits_revision": revision, "engine": cli(factory, profile, "starter", "status"),
                "experience": cli(factory, profile, "adaptation", "status"),
                "routes_revision": route_revision, "routes": {name: {**route, "role": STAGE_ROLES[name]}
                           for name, route in stage_routes.get("stages", {}).items()}}
    if action == "rights_status":
        shape(args, "")
        # The viewer projection follows the product's owner/repository decision schema.
        return {"repositories": [{k: row[k] for k in RIGHTS_FIELDS} for row in rights(controller, request)]}
    if action == "rights_decide":
        shape(args, "project owner_id repo_id policy expected_revision actions confirmed")
        require(args["confirmed"] is True, "confirmation_required")
        require(type(args["owner_id"]) is int and args["owner_id"] == request["owner_id"], "oss_scope_denied")
        require(isinstance(args["project"], str) and type(args["repo_id"]) is int
                and request["projects"].get(args["project"]) == args["repo_id"], "oss_scope_denied")
        require(isinstance(args["actions"], list) and len(args["actions"]) <= 2
                and all(isinstance(a, str) and a in ("open", "update") for a in args["actions"])
                and len(set(args["actions"])) == len(args["actions"]))
        require(isinstance(args["policy"], str) and re.fullmatch(r"[0-9a-f]{64}", args["policy"])
                and isinstance(args["expected_revision"], str) and TASK_ID.fullmatch(args["expected_revision"]))
        saved = cli(factory, profile, "rights", "grant" if args["actions"] else "revoke",
                    args["owner_id"], args["repo_id"], args["policy"], args["expected_revision"],
                    *args["actions"], "--confirm")
        return {"project": args["project"], **{k: saved["data"][k] for k in RIGHTS_FIELDS}}
    if action == "queue":
        shape(args, "issue priority")
        require(isinstance(args["issue"], str) and len(args["issue"]) <= 180
                and type(args["priority"]) is int and -100 <= args["priority"] <= 100)
        url, repo, _ = factory.identity(args["issue"])
        require(repo in request["projects"], "oss_scope_denied")
        return cli(factory, profile, "add", url, "--priority", args["priority"])
    if action == "selection":
        shape(args, "expected_revision settings confirmed")
        require(args["confirmed"] is True, "confirmation_required")
        require(args["expected_revision"] == selected(factory, profile)["revision"], "oss_selection_changed")
        try:
            validated = factory.selection_policy.validate(args["settings"])
        except factory.Blocked:
            raise Refused("invalid_fields") from None
        require(set(validated["preferred_projects"]) <= set(request["projects"])
                and set(validated["stdlib_projects"]) <= set(request["projects"]), "oss_scope_denied")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json") as settings_file:
            settings_file.write(canonical(validated))
            settings_file.flush()
            cli(factory, profile, "selection-settings", "--file", settings_file.name)
        return selected(factory, profile)
    if action == "experience":
        shape(args, "mode confirmed")
        require(args["confirmed"] is True, "confirmation_required")
        require(args["mode"] in ("on", "off", "clear"))
        return cli(factory, profile, "adaptation", args["mode"])
    if action in ("pause", "resume", "stop", "hint", "limits", "retry", "discover"):
        args = dict(args)
        request_id = args.pop("command_request_id", None)
        confirmed = args.pop("confirmed", None)
        if action in ("pause", "resume", "stop", "limits", "retry"):
            require(confirmed is True, "confirmation_required")
        if action in ("hint", "retry"):
            shape(args, "id attempt_id text" if action == "hint" else "id")
            detail = control(controller, "details", {"id": args["id"]})
            require(detail["task"]["repo"] in request["projects"], "oss_scope_denied")
        elif action == "limits":
            shape(args, "expected_limits_revision quota_stop")
            # Compare the current revision before reusing the surrounding limit values.
            with store.open() as db:
                values, _ = store.limits_snapshot(db)
            args = {key: values[key] for key in LIMITS} | args
        else:
            shape(args, "")
        verb = "task_hint" if action == "hint" else action
        if current:
            return control(current, verb, args, request_id=request_id, confirmed=confirmed)
        if action == "hint":
            raise Refused("hint_unavailable")
        with hosted_controller(profile, summary, role_executor=lambda **_: None) as attached:
            if action == "retry":
                # The product has its own admission rules. The host additionally requires stopped state.
                with store.open() as db:
                    require(get(db, "state") == "stopped", "oss_stop_required")
            require(int(time.time() * 1000) < request["expires_at"], "expired_operation")
            return control(attached, verb, args, request_id=request_id, confirmed=confirmed)
    if action == "results":
        shape(args, "")
        return cli(factory, profile, "results")
    if action in ("task", "handoff"):
        shape(args, "task")
        task = args["task"]
        require(isinstance(task, str) and TASK_ID.fullmatch(task))
        detail = control(controller, "details", {"id": task})
        require(detail["task"]["repo"] in request["projects"], "oss_scope_denied")
        return detail if action == "task" else attempts(factory, profile, task)
    if action == "activity":
        shape(args, "command_request_id")
        activity = control(controller, "activity_controls", {})
        for agent in activity["agents"]:
            if agent["target"]:
                agent["target"]["can_pause"] = False
        return activity
    if action == "serve_pass":
        shape(args, "task routes_revision routing expires_at")
        task = args["task"]
        require(request["fixture"] and stage_routes, "oss_guarded_runner_required")
        with store.open() as db:
            queued = db.execute("SELECT id,url FROM jobs WHERE status='queued'").fetchall()
        if task is not None:
            require(args["routes_revision"] == route_revision, "oss_routes_changed")
            require(len(queued) == 1 and queued[0]["id"] == task, "oss_fixture_queue_scope")
        else:
            require(not queued, "oss_fixture_search_requires_empty_queue")
        fixture = Path(request["fixture"])
        os.environ["PATH"] = str(Path(request["node"]).parent)
        sys.path.insert(0, str(fixture))
        spec = importlib.util.spec_from_file_location("oss_synthetic_driver", fixture / "driver.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.serve(request, queued[0]["url"] if queued else None, session)
    raise Refused("operation_denied")


def response(callback):
    try:
        return {"result": callback()}
    except Refused as error:
        return {"error": str(error)}
    except BlockingIOError:
        return {"error": "busy"}
    except Exception:
        return {"error": "oss_operation_blocked"}


# Keep wire output separate from the reviewed fixture's diagnostic stdout.
WIRE = sys.stdout


def reply(body):
    print(canonical(body), file=WIRE, flush=True)


def session(request, selector):
    import factory
    from factory_controller import hosted_controller
    from routes import read_settings

    profile = Path(request["profile"])
    args = request["args"]
    applied = []
    route_file = profile / "sdd.json"
    route_revision = sha256(canonical(read_settings(route_file)).encode()).hexdigest()

    def choose(*, role, stage, model):
        if args["task"] is None:
            return None
        with attached.store.open() as db:
            runs = list(attached.store.activity_runs(db))
            if len(runs) != 1 or runs[0]["task_id"] != args["task"]:
                return None
        if sha256(canonical(read_settings(route_file)).encode()).hexdigest() != route_revision:
            return None
        path = selector(role=role, stage=stage, model=model)
        if path is not None:
            applied.append({"role": role, "stage": stage, "profile_model": model,
                            "executor": args["routing"]["selected"][role],
                            "revision": args["routing"]["revision"]})
        return path

    with (hosted_controller(profile, lambda: factory.read_summary(profile), role_executor=choose) as attached,
          ThreadPoolExecutor(max_workers=1) as scheduler):
        require(int(time.time() * 1000) < args["expires_at"], "expired_operation")
        future = scheduler.submit(attached.run_once)
        reply({"result": {"state": "started"}})
        try:
            for raw in sys.stdin.buffer:
                def handle():
                    message = json.loads(raw)
                    if message["action"] == "poll":
                        if not future.done():
                            return None
                        result = {"mode": "synthetic_fixture", "exit_code": future.result(),
                                  "applied_executors": applied}
                        if args["task"] is not None:
                            result["task"] = control(attached, "details", {"id": args["task"]})["task"]
                            result["handoff"] = attempts(factory, profile, args["task"])
                        result["last_discovery"] = control(attached, "status", {}).get("last_discovery")
                        return result
                    require(int(time.time() * 1000) < message["expires_at"], "expired_operation")
                    require(message["action"] != "retry", "busy")
                    return execute(request | {"action": message["action"], "args": message["args"],
                                              "expires_at": message["expires_at"]}, attached)

                reply(response(handle))
        finally:
            attached.close()
    return None


if __name__ == "__main__":
    raw = sys.stdin.buffer.readline(65_537)
    if len(raw) > 65_536:
        reply({"error": "invalid_fields"})
    else:
        result = response(lambda: execute(json.loads(raw)))
        reply(result)
