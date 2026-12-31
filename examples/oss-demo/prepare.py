"""Provision an owner-only Starter workspace for the packaged OSS demo."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tarfile

STARTER = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(STARTER))

from apps.factory_host.oss_ready import (ACTIONS, BOOTSTRAP, RELEASE, SOURCE_DIGEST, SYNTHETIC_NODE, tree_digest)
from apps.factory_host.setup import dump, init_instance, read_json
from apps.factory_sessions.protocols import Failure
from apps.factory_sessions.service import key

OSS_ARCHIVE = "3c185cbe021aef1480c5604bd99b668019d4b5440ce616481a8e30cc23cb6d95"
FIXTURE = "4851dfbf386d9f0a13e26f73d84c11426d917425b739e35b3a1f45271ad14889"
PROFILE = "oss-openclaw-demo"
PROJECTS = {"example/repo": 123}
OWNER_ID = 48866003


def approved_file(path, checksum, label):
    if not path.is_file():
        raise ValueError(f"{label} is missing.")
    with path.open("rb") as stream:
        match = file_digest(stream, "sha256").hexdigest() == checksum
    if not match:
        raise ValueError(f"{label} does not match the approved SHA-256.")
    return path.resolve()


def approved_tree(path, checksum, label, *, ignore=()):
    try:
        valid = path.is_dir() and not path.is_symlink() and tree_digest(path, ignore=ignore) == checksum
    except (OSError, Failure):
        valid = False
    if not valid:
        raise ValueError(f"{label} is missing or does not match the approved file tree.")


def prerequisites():
    if sys.platform != "darwin" or not os.access("/usr/bin/sandbox-exec", os.X_OK):
        raise ValueError("The OSS demo requires macOS Seatbelt.")
    if not os.access("/usr/bin/patch", os.X_OK):
        raise ValueError("The OSS demo requires the macOS patch utility.")


def approved_node(path):
    node = approved_file(path, SYNTHETIC_NODE, "Approved Node 24 executable")
    if not os.access(node, os.X_OK):
        raise ValueError("The approved Node 24 file is not executable.")
    return node


def unpack(source, destination):
    with tarfile.open(source) as bundle:
        members = bundle.getmembers()
        names = {PurePosixPath(item.name) for item in members}
        if len(members) != 153 or len(names) != len(members) or any(
            name.is_absolute() or ".." in name.parts or ".oss-state" in name.parts for name in names
        ) or any(not item.isfile() or item.mode not in (0o644, 0o755) for item in members):
            raise ValueError("The approved OSS archive has an invalid source layout.")
        bundle.extractall(destination, filter="data")
    approved_tree(destination, SOURCE_DIGEST, "OSS source")


def provision_registrations(workspace, source, fixture, node, ids):
    catalog = {}
    exercises = workspace / "exercises"
    exercises.mkdir(mode=0o700)
    for registration in ids:
        root = exercises / registration
        root.mkdir(mode=0o700)
        unpack(source, root / "source")
        (root / "source/.oss-state").mkdir(mode=0o700)
        profile = root / PROFILE
        profile.mkdir(mode=0o700)
        (profile / ".oss-profile").write_text("oss-contributor\n")
        for name in ("home", "state", "workspace", "workspace/oss-runs", ".oss-state"):
            (profile / name).mkdir(mode=0o700)
        shutil.copyfile(root / "source/sdd.chatgpt.example.json", profile / "sdd.json")
        shutil.copytree(fixture, root / "fixture")
        (root / "fixture").chmod(0o700)
        catalog[registration] = {
            "root": str(root), "profile": PROFILE, "owner_id": OWNER_ID, "projects": PROJECTS,
            "fixture": {"sha256": FIXTURE, "node": str(node)},
        }
    return catalog


def prepare(args):
    prerequisites()
    source = approved_file(args.oss_archive, OSS_ARCHIVE, "Approved OSS source archive")
    bootstrap = approved_file(args.bootstrap, BOOTSTRAP, "Factory bootstrap")
    release = approved_file(args.release, RELEASE, "Factory release")
    node = approved_node(args.node)
    approved_tree(args.fixture, FIXTURE, "Assembled offline fixture")
    ids = [key(value) for value in (args.registration or ["demo"])]
    if len(ids) != len(set(ids)) or len(ids) > 12:
        raise ValueError("Provide up to twelve distinct registration IDs.")
    workspace = args.workspace.parent.resolve(strict=True) / args.workspace.name
    # An existing workspace owns persistent state. Provisioning never opens it for writing.
    workspace.mkdir(mode=0o700)
    try:
        host = workspace / "host"
        (workspace / "home").mkdir(mode=0o700)
        (workspace / "tmp").mkdir(mode=0o700)
        init_instance(host, bootstrap, BOOTSTRAP, release, RELEASE, "http://127.0.0.1:1")
        config_file = host / "host.json"
        config = read_json(config_file)
        # The existing wizard needs its Starter template. Disable its inference and inventory calls.
        anchor = config["installations"]["routes"]
        anchor["http"]["fixture"] = {"kind": "openai", "url": "http://127.0.0.1:1", "timeout": 1}
        for policy in anchor["policy"].values():
            policy["submit"] = False
        config["permissions"] = ["wizard_install_ready", *sorted(ACTIONS)]
        config["oss_catalog"] = provision_registrations(workspace, source, args.fixture, node, ids)
        config_file.write_text(dump(config) + "\n")
    except BaseException:
        shutil.rmtree(workspace)
        raise
    return workspace


def check(workspace):
    prerequisites()
    workspace = workspace.resolve(strict=True)
    host = workspace / "host"
    config_file = host / "host.json"
    if config_file.is_symlink() or stat.S_IMODE(config_file.stat().st_mode) != 0o600:
        raise ValueError("The demo host configuration must be a private file.")
    config = read_json(config_file)
    approved_file(Path(config["bootstrap"]["path"]), BOOTSTRAP, "Factory bootstrap")
    approved_file(Path(config["releases"]["accepted"]["path"]), RELEASE, "Factory release")
    check_registrations(workspace, config["oss_catalog"])
    return workspace


def check_registrations(workspace, catalog):
    for name, entry in catalog.items():
        root = workspace / "exercises" / key(name)
        if root != Path(entry["root"]) or root.resolve(strict=True) != root:
            raise ValueError("Open this demo workspace at its original location.")
        approved_tree(root / "source", SOURCE_DIGEST, "OSS source", ignore=(".oss-state",))
        approved_tree(root / "fixture", FIXTURE, "Assembled offline fixture")
        if entry["fixture"]["sha256"] != FIXTURE or entry["profile"] != PROFILE:
            raise ValueError("The demo registration changed.")
        approved_node(Path(entry["fixture"]["node"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    new = commands.add_parser("prepare")
    new.add_argument("workspace", type=Path)
    for arg in ("oss-archive", "bootstrap", "release", "fixture", "node"):
        new.add_argument("--" + arg, type=Path, required=True)
    new.add_argument("--registration", action="append")
    reopen = commands.add_parser("check")
    reopen.add_argument("workspace", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        workspace = prepare(args) if args.mode == "prepare" else check(args.workspace)
    except FileExistsError:
        parser.exit(2, "This demo workspace already exists. Reopen it with check.\n")
    except (OSError, ValueError, Failure, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps({"instance": str(workspace / "host"), "home": str(workspace / "home"),
                      "tmp": str(workspace / "tmp")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
