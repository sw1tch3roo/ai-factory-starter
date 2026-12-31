"""Private process entry point for the reviewed Node migration adapter."""

from pathlib import Path
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE / "examples/node-migration"))

from cli import demo
import fixtures
from node_migration import BOOTSTRAP_SHA, RELEASE_SHA, register
from support import Runner, Tool, decode, encode, need, read, sha

BUILDS = (
    ("4f84c06153e97c218e58201e9730761b0b7490aabc7eb176b3c358eca045ea92",
     "015d4d7db29f952559d1e001658d921cf28302a16ee80af94debc93d5a81273b"),
    ("83f766c7d54f39f0f8f99bf6ae4364c1db505399c2fb270155d3d975d2789c37",
     "9c73ce55703d0db0eb79b8e55cc78aaaf4908d1bfe082c744a54cf6a9b402f22"),
)
ACTIONS = {"status": "operator", "cycle": "operator", "retry": "operator", "recheck": "operator",
           "reconcile-pending": "operator", "handoff": "operator", "operations": "operator", "decide-pair": "owner"}
JOURNAL_ACTIONS = {"reconcile-pending", "handoff", "operations"}
REFUSALS = {
    "local operation not found": "local_operation_not_found",
    "retry requires confirmed absence of the exact declined operation": "unconfirmed_decline",
    "retry requires a shared check failure or a declined operation ID": "node_retry_unavailable",
    "retry requires the declined task in the eligible wave": "node_retry_unavailable",
    "retry requires an eligible wave": "node_retry_unavailable",
    "no matching actionable pair plan": "stale_campaign",
}


def approved_tools(paths, *, verify):
    tools = []
    for location, (node, npm), (node_hash, npm_hash) in zip(paths, (fixtures.BASE, fixtures.TARGET), BUILDS, strict=True):
        directory = Path(location).resolve(strict=True)
        need(directory.name == "bin", "invalid_node_bundle")
        tool = Tool(directory.parent, node, npm)
        identity = {"node": node, "npm": npm, "node_sha256": node_hash, "npm_tree_sha256": npm_hash}
        if verify:
            need(tool.identity() == identity, "unapproved_node_bundle")
        tools.append({"bin": str(directory), **identity})
    return tools


def execute(request):
    action = request["action"]
    bootstrap, release = Path(request["bootstrap"]), Path(request["release"])
    paths = request["tools"]
    if action == "probe":
        need(sha(read(bootstrap)) == BOOTSTRAP_SHA and sha(read(release)) == RELEASE_SHA, "node_release_unavailable")
        tools = approved_tools(paths, verify=True)
        with tempfile.TemporaryDirectory() as scratch:
            runner = Runner(Path(scratch).resolve())
            for spec in tools:
                with runner.workspace({}) as work:
                    runner.actual(work, Tool(Path(spec["bin"]).parent, spec["node"], spec["npm"]))
        return {"projects": [name for name in fixtures.NAMES if name != "number"], "pilot": "clean"}

    root = Path(request["root"])
    if action in JOURNAL_ACTIONS:
        with register(root, bootstrap_path=bootstrap, release_path=release) as app:
            registration = app.store.load("@installation", {})
            need(registration.get("id") == request["name"], "node_profile_changed")
            return app.dispatch(action, request["payload"], actor="demo-operator")
    tools = approved_tools(paths, verify=action == "create")
    if action == "create":
        projects = request["projects"]
        need(all(name != "number" for name in projects), "executor_unavailable")
        demo(root, *(Path(item["bin"]) for item in tools), request["name"], projects)
    config = decode(read(root / "instance.json"))
    need(config["installation"] == request["name"] and config["tools"] == tools
         and config["policy"]["review_mode"] == "automatic"
         and all(not item["executor"] for item in config["projects"]), "node_profile_changed")
    with register(root, bootstrap_path=bootstrap, release_path=release) as app:
        if action == "create":
            return app.dispatch("select", {}, actor="demo-owner")
        return app.dispatch(action, request["payload"], actor="demo-" + ACTIONS[action])


if __name__ == "__main__":
    try:
        result = execute(decode(sys.stdin.buffer.read(65537)))
        sys.stdout.buffer.write(encode({"result": result}))
    except (ValueError, OSError, KeyError, TypeError) as error:
        code = getattr(error, "code", str(error))
        code = REFUSALS.get(code, code)
        code = code if isinstance(code, str) and code.isascii() and code.replace("_", "").isalnum() else "node_check_unavailable"
        sys.stdout.buffer.write(encode({"error": code}))
    except Exception as error:
        sys.stdout.buffer.write(encode({"error": getattr(error, "code", "node_check_unavailable")}))
