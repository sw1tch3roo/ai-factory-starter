"""Assemble a reproducible local app without installing Python or dependencies."""

import argparse
import gzip
import hashlib
from io import BytesIO
from pathlib import Path
import plistlib
import stat
import tarfile


BASE = Path(__file__).resolve().parents[1]
BOOT = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"
RELEASE = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"
APP = "Switchyard.app/Contents/"
OSS = "3c185cbe021aef1480c5604bd99b668019d4b5440ce616481a8e30cc23cb6d95"
FIXTURE = "266deee0cd4566d912880b91482b9c3d4c072a004196380307159464f82c8dda"
COMPONENTS = APP + "Resources/components/"


def approved(path, expected):
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != expected:
        raise ValueError(f"unapproved bytes for {path.name}")
    return body


def source_files():
    names = (BASE / "packaging/sources.txt").read_text(encoding="utf-8").splitlines()
    if names != sorted(set(names)):
        raise ValueError("source paths must be sorted and unique")
    for name in names:
        relative = Path(name)
        forbidden = {".git", ".factory", "__pycache__", ".venv", "node_modules", ".env", "host.json"}
        if (name != relative.as_posix() or relative.is_absolute() or ".." in relative.parts
                or forbidden.intersection(relative.parts) or relative.suffix in (".pyc", ".sqlite")):
            raise ValueError("invalid source path")
        path = BASE / relative
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"expected a regular source file: {name}")
        yield APP + "Resources/source/" + name, path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def oss_components(source, fixture):
    oss = approved(source, OSS)
    with tarfile.open(fileobj=BytesIO(oss), mode="r:") as content:
        members = content.getmembers()
        paths = {Path(member.name).as_posix() for member in members}
        if len(members) != 153 or len(paths) != 153 or any(
            name.startswith("/") or ".." in Path(name).parts or
            set(Path(name).parts) & {".git", ".oss-state", "node_modules", "__pycache__"}
            for name in paths
        ) or any(not item.isfile() or item.mode not in (0o644, 0o755) for item in members):
            raise ValueError("expected only the approved OSS source files")
    yield COMPONENTS + "oss-source.tar", oss, 0o644
    sealed = approved(fixture, FIXTURE)
    with tarfile.open(fileobj=BytesIO(sealed), mode="r:gz") as content:
        entries = content.getmembers()
        if len(entries) != 2 or {item.name for item in entries} != {"candidate.py", "driver.py"} or any(
            not item.isfile() or item.mode != 0o644 for item in entries
        ):
            raise ValueError("expected the two approved OSS demo files")
        for item in entries:
            body = content.extractfile(item).read()
            if item.name == "driver.py" and (BASE / "examples/oss-demo/driver.py").read_bytes() != body:
                raise ValueError("the source and sealed OSS fixture drivers differ")
            yield COMPONENTS + "oss-demo/" + item.name, body, item.mode


def build(bootstrap, release, oss_source, fixture):
    boot, app = approved(bootstrap, BOOT), approved(release, RELEASE)
    if (BASE / "factory.py").read_bytes() != boot:
        raise ValueError("the source bootstrap differs from the approved bootstrap")
    launcher = b'''#!/bin/sh
set -eu
resources=$(CDPATH= cd -- "$(dirname -- "$0")/../Resources" && pwd -P)
for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if [ -x "$python" ] && "$python" -IB -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        exec "$python" -IB "$resources/source/apps/factory_host/local.py" "$@"
    fi
done
if [ "$#" -eq 0 ]; then
    /usr/bin/osascript -e 'display alert "Python 3.11 or newer is required to open Switchyard."'
else
    echo 'Python 3.11 or newer is required.' >&2
fi
exit 1
'''
    plist = plistlib.dumps({"CFBundleExecutable": "Switchyard", "CFBundleIdentifier": "local.factory.switchyard",
                            "CFBundleName": "Switchyard", "CFBundlePackageType": "APPL",
                            "CFBundleShortVersionString": "1.0.1"})
    files = list(source_files()) + [
        ("Start Here.md", (BASE / "packaging/START.md").read_bytes(), 0o644),
        (APP + "Info.plist", plist, 0o644),
        (APP + "MacOS/Switchyard", launcher, 0o755),
        (APP + "Resources/approved/factory.py", boot, 0o644),
        (APP + "Resources/approved/factory-1.0.1.pyz", app, 0o555),
    ]
    files += list(oss_components(oss_source, fixture))
    body = BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=body, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, content, mode in sorted(files):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(content), mode
                archive.addfile(info, BytesIO(content))
    return body.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bootstrap", type=Path)
    parser.add_argument("release", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--oss-source", required=True, type=Path)
    parser.add_argument("--oss-fixture", required=True, type=Path)
    args = parser.parse_args()
    body = build(args.bootstrap, args.release, args.oss_source, args.oss_fixture)
    with args.output.open("xb") as file:
        file.write(body)
    print(hashlib.sha256(body).hexdigest())


if __name__ == "__main__":
    main()
