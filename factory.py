#!/usr/bin/env python3
"""Run the source checkout or verify a local release before loading it."""

import argparse
from contextlib import contextmanager
from functools import partial
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipimport


SOURCE = Path(__file__).resolve().parent
ARCHIVE_LIMIT = 2 * 1024 * 1024


@contextmanager
def verified_archive(archive, expected):
    path = Path(archive)
    if not path.is_absolute() or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("use an absolute release path and its approved SHA-256")
    with path.open("rb") as stream:
        body = stream.read(ARCHIVE_LIMIT + 1)
    if len(body) > ARCHIVE_LIMIT or hashlib.sha256(body).hexdigest() != expected:
        raise ValueError("release bytes differ from the approved SHA-256")
    # Load the bytes just verified even if the delivery path is replaced.
    with tempfile.TemporaryDirectory(prefix="factory-release-") as work:
        snapshot = Path(work) / "factory.pyz"
        snapshot.write_bytes(body)
        yield snapshot


@contextmanager
def load_release(archive, expected):
    """Load a verified release in a fresh Python process for adapter calls."""
    with verified_archive(archive, expected) as snapshot:
        package = "factory_engine"
        if any(name == package or name.startswith(package + ".") for name in sys.modules):
            raise RuntimeError("load the factory release in a fresh Python process")
        spec = zipimport.zipimporter(str(snapshot)).find_spec(package)
        if spec is None or spec.loader is None or spec.submodule_search_locations is None:
            raise ImportError("the verified release does not contain factory_engine")
        sys.modules[package] = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(sys.modules[package])
            module = importlib.import_module("factory_engine.engine")
            yield partial(module.Engine, module.Runtime(expected))
        finally:
            for name in list(sys.modules):
                if name == package or name.startswith(package + "."):
                    del sys.modules[name]


def main():
    flags = ("--release", "--sha256")
    if any(arg.partition("=")[0] in flags for arg in sys.argv[1:]):
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        parser.add_argument("--release", required=True, type=Path)
        parser.add_argument("--sha256", required=True)
        boot, args = parser.parse_known_args()
        try:
            with verified_archive(boot.release, boot.sha256) as snapshot:
                return subprocess.call([sys.executable, "-I", "-B", str(snapshot), *args])
        except (OSError, ValueError) as error:
            print(json.dumps({"error": "release_integrity", "reason": str(error)}), file=sys.stderr)
            return 1
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(SOURCE))
    from factory_engine.cli import main as cli

    return cli(source=SOURCE)


if __name__ == "__main__":
    sys.exit(main())
