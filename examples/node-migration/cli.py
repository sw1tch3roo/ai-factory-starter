"""Local JSON commands for the Node.js migration example."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures
import mirror
from node_migration import ACTIONS, absolute, register
from support import Tool, need


def demo(root, base_bin, target_bin, installation, projects, *, review_mode="automatic", observed_on=None):
    from support import identifier

    identifier(installation)
    need(projects and projects[0] == "clean" and len(set(projects)) == len(projects) and
         set(projects) <= set(fixtures.NAMES), "start the demo scope with the clean pilot")
    tool_config = []
    for path, (node, npm) in zip((base_bin, target_bin), (fixtures.BASE, fixtures.TARGET), strict=True):
        path = absolute(path)
        need(path.name == "bin", "select an approved tool's bin directory")
        tool_config.append({"bin": str(path), **Tool(path.parent, node, npm).identity()})
    root.mkdir(mode=0o700)
    (root / "projects").mkdir()
    (root / "catalog").mkdir()
    for name, body in fixtures.catalog().items():
        (root / "catalog" / name).write_bytes(body)
    scope = []
    for name in projects:
        node, npm = fixtures.TARGET if name == "current" else fixtures.BASE
        scope.append({"id": name, "fixture": name, "team": "fixture-team-" + ("one" if name == "clean" else "two"),
                      "base": {"node": node, "npm": npm}, "pilot": name == "clean", "executor": name == "number"})
        for path, body in fixtures.project(name).items():
            artifact = root / "projects" / name / path
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(body)
    cfg = {"schema": 1, "mode": "synthetic", "installation": installation,
           "roles": {name: "demo-" + name for name in ("owner", "reviewer", "operator", "executor")},
           "mirror": {"provider": "fixture-release-publisher", "max_age_days": 3},
           "policy": {"support_days": 30, "plan_days": 7, "wave_size": 2, "npm_tag": "latest",
                      "recipes": ["util-is-boolean", "local-dependency"], "review_mode": review_mode},
           "tools": tool_config, "projects": scope}
    (root / "instance.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    mirror.publish(root, cfg["mirror"]["provider"], 1, observed_on or date.today(), root / "catalog")
    return {"installation": installation, "root": str(root), "projects": projects}


def output(value):
    print(json.dumps(value, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--bootstrap", type=Path)
    parser.add_argument("--release", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("demo")
    init.add_argument("--base-bin", type=Path, required=True)
    init.add_argument("--target-bin", type=Path, required=True)
    init.add_argument("--installation", required=True)
    init.add_argument("--projects", nargs="+", default=[name for name in fixtures.NAMES if name != "number"])
    exposed = ("select", "discover", "decide-pair", "status", "cycle", "request-status",
               "deliver", "reconcile", "handoff", "retry")
    for action in exposed:
        _, required, optional = ACTIONS[action]
        command = commands.add_parser(action)
        for field in (*required, *optional):
            command.add_argument("--" + field.replace("_", "-"), required=field in required,
                                 type=Path if field == "response" else str)
    watch = commands.add_parser("watch")
    watch.add_argument("--passes", type=int, default=1)
    watch.add_argument("--interval", type=int, default=60)

    args = parser.parse_args()
    try:
        if args.action == "demo":
            need(args.root.is_absolute() and args.root.resolve() == args.root, "use a new absolute data root")
            output(demo(args.root, args.base_bin, args.target_bin, args.installation, args.projects))
            return 0
        need(args.bootstrap is not None and args.release is not None, "supply the approved bootstrap and release paths")
        with register(args.root, bootstrap_path=args.bootstrap, release_path=args.release) as app:
            if args.action == "watch":
                need(1 <= args.passes <= 100_000 and 1 <= args.interval <= 3600, "invalid watch interval or pass count")
                for index in range(args.passes):
                    output(app.dispatch("cycle", {}, actor="demo-operator"))
                    if index + 1 < args.passes:
                        time.sleep(args.interval)
            else:
                _, required, optional = ACTIONS[args.action]
                payload = {key: getattr(args, key) for key in (*required, *optional) if getattr(args, key) is not None}
                principal = "demo-owner" if args.action in ("select", "decide-pair") else "demo-operator"
                output(app.dispatch(args.action, payload, actor=principal))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        output({"error": getattr(error, "code", type(error).__name__), "reason": str(error)})
        return 1
    except Exception as error:
        if not hasattr(error, "code"):
            raise
        output({"error": error.code, "reason": str(error)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
