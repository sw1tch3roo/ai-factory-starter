"""Load the approved bootstrap bytes and use its public release API."""

from contextlib import contextmanager
import hashlib
from pathlib import Path
import re
from types import ModuleType


@contextmanager
def factory_release(bootstrap, bootstrap_sha256, archive, archive_sha256):
    bootstrap, archive = Path(bootstrap), Path(archive)
    if not bootstrap.is_absolute() or not archive.is_absolute():
        raise ValueError("use absolute approved Factory paths")
    with bootstrap.open("rb") as file:
        body = file.read(128 * 1024 + 1)
    if (len(body) > 128 * 1024 or not re.fullmatch(r"[a-f0-9]{64}", bootstrap_sha256)
            or hashlib.sha256(body).hexdigest() != bootstrap_sha256):
        raise ValueError("bootstrap bytes differ from the approved SHA-256")
    module = ModuleType("approved_factory_bootstrap")
    module.__file__ = str(bootstrap)
    exec(compile(body, str(bootstrap), "exec"), module.__dict__)
    with module.load_release(archive, archive_sha256) as engine:
        yield engine
