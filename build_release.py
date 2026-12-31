#!/usr/bin/env python3
"""Build the same local release bytes from the same tracked inputs."""

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
import zipfile

from factory_engine.engine import CODE_FILES
from factory_engine.starter import SEED_FILES, SEED_HASH
from factory_engine.state import SOURCE_LIMIT, read_project, texts_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    seed = {name: read_project(root / "seed", name, SOURCE_LIMIT) for name in SEED_FILES}
    if texts_hash(seed) != SEED_HASH:
        parser.error("the built-in example differs from its pinned version")
    contents = {f"factory_engine/{name}": (root / "factory_engine" / name).read_bytes() for name in CODE_FILES}
    contents["__main__.py"] = b"from factory_engine.cli import archive_main\nraise SystemExit(archive_main())\n"
    contents.update({f"seed/{name}": body.encode("utf-8") for name, body in seed.items()})
    stream = BytesIO(b"#!/usr/bin/env python3\n")
    stream.seek(0, 2)
    with zipfile.ZipFile(stream, "w") as archive:
        for name, body in sorted(contents.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100444 << 16
            archive.writestr(entry, body)
    archive = stream.getvalue()
    with args.output.open("xb") as output:
        output.write(archive)
    args.output.chmod(0o555)
    print(hashlib.sha256(archive).hexdigest())


if __name__ == "__main__":
    main()
