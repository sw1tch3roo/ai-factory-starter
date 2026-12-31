"""Provision optional, owner-selected training tools in a new local workspace."""

from hashlib import sha256
from pathlib import Path
import platform
import re
import runpy
import stat
import sys
from urllib.parse import urlsplit

from apps.factory_sessions.protocols import Chat, Failure, MODEL, Result, json_read, loopback, usage
from apps.factory_sessions.service import key
from .setup import APPROVED, SOURCE, dump, read_json


DEMO_MODELS = ("demo-writer", "demo-reviewer")
DEMO_CONNECTION = {"kind": "ollama", "offline_ollama": True, "url": "http://127.0.0.1",
                   "timeout": 10, "fixture": "switchyard-wizard"}
DISTROS = ("node-v22.24.0-darwin-arm64", "node-v24.24.0-darwin-arm64")
OSS_NAME = "switchyard-demo"
OSS_ARCHIVE = "3c185cbe021aef1480c5604bd99b668019d4b5440ce616481a8e30cc23cb6d95"


class WizardDemo(Chat):
    """A closed set of scripted proposals, checked by the ordinary adapters."""

    def __post_init__(self):
        pass

    @property
    def capabilities(self):
        return {"queue", "structured_output", "handoff_budget"}

    def run(self, route, prompt, limit, stream, controls, **options):
        request = json_read(prompt)
        if route.model not in DEMO_MODELS or not stream.structured or "response_template" not in request:
            raise Failure("demo_unsupported")
        template, handoff = request["response_template"], request["handoff"]
        task = template["task_id"]
        if task == "draft-rule" and type(handoff.get("threshold")) is int:
            proposal = {"operation": "at_least", "threshold": handoff["threshold"]}
        elif task in ("classify", "check-rule") and type(handoff.get("input")) is int:
            proposal = {"result": "review" if handoff["input"] >= handoff["rule"]["threshold"] else "pass"}
        elif task == "route-return" and handoff.get("criterion", {}).get("topic") == "return" and (
                handoff["criterion"].get("queue") == "returns" and handoff["criterion"].get("confirmed") is True):
            proposal = handoff["routes"] | {"return": "returns"}
        else:
            raise Failure("demo_unsupported")
        stream.emit("dispatching", {})
        stream.emit("delivered", {})
        stream.emit("confirmed", {"model": route.model})
        stream.text(dump(template | {"proposal": proposal}))
        return Result("completed", usage())


def paired_tools(folder):
    root = Path(folder).resolve(strict=True)
    return tuple(root / name / "bin" for name in DISTROS)


def verify_tools(paths):
    if sys.platform != "darwin" or platform.machine() != "arm64" or sys.version_info < (3, 12):
        raise ValueError("Training with Node/npm needs an Apple silicon Mac and Python 3.12 or newer.")
    if not Path("/usr/bin/sandbox-exec").is_file():
        raise ValueError("Training with Node/npm needs macOS Seatbelt.")
    if not all(path.is_absolute() for path in paths):
        raise ValueError("Choose absolute paths for the approved Node/npm pairs.")
    original = sys.path[:]
    try:
        from .node_native import approved_tools
        resolved = approved_tools(paths, verify=True)
    except (OSError, ValueError, Failure) as error:
        raise ValueError("The selected folder does not contain both approved Node/npm pairs. Starter can still run.") from error
    finally:
        sys.path[:] = original
    return tuple(Path(item["bin"]) for item in resolved)


def oss_example():
    return runpy.run_path(str(SOURCE / "examples/oss-demo/prepare.py"))


def configure_oss(root, node, config):
    example = oss_example()
    example["prerequisites"]()
    node = example["approved_node"](node)
    components = APPROVED.parent / "components"
    fixture = components / "oss-demo"
    source = example["approved_file"](components / "oss-source.tar", OSS_ARCHIVE, "Approved OSS source")
    example["approved_tree"](fixture, example["FIXTURE"], "Approved OSS demo files")
    config["oss_catalog"] = example["provision_registrations"](root, source, fixture, node, [OSS_NAME])
    from .oss_ready import ACTIONS
    from .ready import CREATE

    config["permissions"].extend(sorted((ACTIONS | {CREATE}) - set(config["permissions"])))


def check_workspace(root):
    config_file = root / "host.json"
    # The existing host still validates ownership, containment and configuration on load.
    mode = config_file.lstat().st_mode
    if not stat.S_ISREG(mode) or mode & 0o077:
        raise ValueError("The host configuration must be a private file in the workspace.")
    config = read_json(config_file)
    catalog = config.get("oss_catalog", {})
    if OSS_NAME in catalog:
        try:
            oss_example()["check_registrations"](root, {OSS_NAME: catalog[OSS_NAME]})
        except FileNotFoundError as error:
            raise ValueError("The registered OSS files or approved Node 24 are missing. Restore the original paths.") from error


def executor_profile(file, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Enter the SHA-256 from the operator who approved this profile.")
    with Path(file).open("rb") as stream:
        body = stream.read(65537)
    if len(body) > 65536 or sha256(body).hexdigest() != digest:
        raise ValueError("The executor profile does not match its approved SHA-256.")
    profile = json_read(body)
    if not isinstance(profile, dict) or set(profile) != {"version", "connection", "models"} or profile["version"] != 1:
        raise ValueError("Use a version 1 approved loopback executor profile.")
    connection, models = profile["connection"], profile["models"]
    if (not isinstance(connection, dict) or set(connection) != {"kind", "url", "timeout"}
            or connection["kind"] not in ("ollama", "openai") or not isinstance(connection["url"], str)
            or type(connection["timeout"]) is not int or not 0 < connection["timeout"] <= 120
            or not isinstance(models, dict) or not 1 <= len(models) <= 8):
        raise ValueError("The approved profile has an invalid connection or model list.")
    endpoint = urlsplit(connection["url"])
    if endpoint.scheme != "http" or not endpoint.hostname or not loopback(endpoint.hostname):
        raise ValueError("An executor profile needs an explicit numeric loopback HTTP endpoint.")
    connection = connection | {"offline_ollama": connection["kind"] == "ollama"}
    Chat(**connection)
    for name, model in models.items():
        key("operator-" + name)
        if not isinstance(model, str) or not MODEL.fullmatch(model):
            raise ValueError("An approved model name is invalid.")
    return connection, models


def configure_executors(config, profile, demos):
    routes = config["installations"]["routes"]
    if demos:
        routes["http"]["scripted"] = DEMO_CONNECTION
        for model in DEMO_MODELS:
            routes["routes"][model] = {"connection": "scripted", "model": model}
        routes["roles"]["author"]["routes"].extend(DEMO_MODELS)
    if profile:
        connection, models = profile
        routes["http"]["operator"] = connection
        for name, model in models.items():
            route = "operator-" + name
            routes["routes"][route] = {"connection": "operator", "model": model}
            for role in routes["roles"].values():
                role["routes"].append(route)


def finish_setup(root, *, profile, demos, oss_node):
    config_file = root / "host.json"
    config = read_json(config_file)
    configure_executors(config, profile, demos)
    if oss_node:
        configure_oss(root, oss_node, config)
    config_file.write_text(dump(config) + "\n")
