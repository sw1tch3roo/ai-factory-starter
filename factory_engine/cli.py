"""CLI for the bundled source-text factory."""

import argparse
import json
import os
from pathlib import Path
import sys
import zipfile

from . import starter
from .engine import Runtime, sha
from .state import (
    RESPONSE_LIMIT, SOURCE_LIMIT, FileState, Problem, decode, locked_state, read_at, read_project, require,
)


def initialize(args, root, source, archive):
    if archive is not None:
        with zipfile.ZipFile(archive) as bundle:
            seed = {name: bundle.read(f"seed/{name}").decode("utf-8") for name in starter.SEED_FILES}
        return starter.init(args.directory, seed)
    seed = {name: read_project(root / "seed", name, SOURCE_LIMIT) for name in starter.SEED_FILES}
    names = (".gitignore", "README.md", "AGENTS.md", "docs/lessons.md", "docs/adapter.md")
    docs = {name: read_project(source, name, SOURCE_LIMIT) for name in names if (source / name).is_file()}
    docs["factory.py"] = (
        "import os\nfrom pathlib import Path\nimport sys\n\n"
        f"os.execv(sys.executable, [sys.executable, '-IB', {str(source / 'factory.py')!r}, "
        "'--root', str(Path(__file__).resolve().parent), *sys.argv[1:]])\n"
    )
    return starter.init(args.directory, seed, docs)


def main(*, source=None, archive=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, help="Absolute installation root")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("demo", "doctor", "select", "version"):
        commands.add_parser(name)
    commands.add_parser("init").add_argument("directory", type=Path)
    sub = commands.add_parser("request")
    sub.add_argument("task")
    sub.add_argument("--reserve", type=int, help="Positive upper bound in the configured spend unit")
    sub = commands.add_parser("submit")
    sub.add_argument("response", type=Path)
    sub.add_argument("--spent", type=int, help="Spend confirmed by the owner in the unit recorded in the request")
    commands.add_parser("status").add_argument("task", nargs="?")
    sub = commands.add_parser("review")
    sub.add_argument("task")
    decision = sub.add_mutually_exclusive_group()
    decision.add_argument("--approve", metavar="PACKET_HASH")
    decision.add_argument("--reject", metavar="PACKET_HASH")
    args = parser.parse_args()
    try:
        require(sys.version_info >= (3, 11), "python_version", "Python 3.11 or newer is required")
        runtime = Runtime(sha(archive.read_bytes()) if archive is not None else None)
        given = args.root if args.root is not None else source
        if args.command == "version":
            result = runtime.identity
        elif args.command == "init":
            require(archive is not None or given.is_absolute(), "absolute_root", "use an absolute installation root")
            require(archive is None or args.directory.is_absolute(), "absolute_root",
                    "use an absolute installation root")
            result = initialize(args, given, source, archive)
        else:
            require(given is not None and given.is_absolute(), "absolute_root", "use an absolute installation root")
            root = given.resolve(strict=True)
            if args.command == "doctor":
                result = starter.doctor(root)
                if archive is not None or os.path.lexists(root / ".factory"):
                    with locked_state(root) as directory:
                        runtime.active(FileState(directory))
            else:
                with locked_state(root) as directory:
                    state = FileState(directory)
                    if args.command == "select":
                        result = runtime.select(state)
                    else:
                        runtime.active(state)
                        result = transition(args, root, directory)
    except (Problem, OSError) as error:
        code = error.code if isinstance(error, Problem) else "filesystem"
        print(json.dumps({"error": code, "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return int(result.get("verdict", "ready_for_review") != "ready_for_review")


def transition(args, root, directory):
    if args.command == "request":
        return starter.issue(directory, starter.load_task(root, args.task), "external", args.reserve)
    if args.command == "submit":
        response = decode(read_at(None, args.response, RESPONSE_LIMIT), "agent response")
        return starter.submit(root, directory, response, args.spent)
    if args.command == "status":
        return starter.status(root, directory, args.task)
    if args.command == "review":
        choice = "approved" if args.approve is not None else "rejected" if args.reject is not None else None
        return starter.review(root, directory, args.task, choice, args.approve or args.reject)
    return starter.demo(root, directory)


def archive_main():
    return main(archive=Path(sys.argv[0]).resolve(strict=True))
