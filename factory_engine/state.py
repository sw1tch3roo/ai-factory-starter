"""Local state and bounded JSON for the factory."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat

FILE_LIMIT = 16_384
RESPONSE_LIMIT = 65_536
SOURCE_LIMIT = 65_536
JOURNAL_LIMIT = 4 * RESPONSE_LIMIT
PACKET_LIMIT = 4 * 1024 * 1024
SPEND_LIMIT = 10**12
SPEND_UNITS = ("handoffs", "tokens")
VERIFY_RUNS = 2
TASK_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
FILE_PART = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
HEX_ID = re.compile(r"[a-f0-9]{32}")
HASH = re.compile(r"[a-f0-9]{64}")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise Problem(code, message)


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def decode(data, label, depth=24):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def check_depth(value, remaining):
        if isinstance(value, (list, dict)):
            if not remaining:
                raise ValueError("JSON nesting limit exceeded")
            for child in value.values() if isinstance(value, dict) else value:
                check_depth(child, remaining - 1)

    try:
        value = json.loads(data, object_pairs_hook=unique)
        check_depth(value, depth)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return value
    except (UnicodeError, ValueError, RecursionError) as error:
        raise Problem("invalid_json", f"{label}: {error}") from None


def shape(value, keys, label):
    require(type(value) is dict and set(value) == set(keys.split()), "invalid_fields", label)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def read_at(directory, name, limit):
    fd = os.open(name, READ_FLAGS, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                "unsafe_file", f"{name}: expected a regular file without hard links")
        data = stream.read(limit + 1)
    require(len(data) <= limit, "file_too_large", f"{name}: max {limit} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise Problem("invalid_text", f"{name}: expected UTF-8") from None


def read_project(root, name, limit=FILE_LIMIT):
    parts = name.split("/")
    try:
        directory = os.open(root, DIR_FLAGS)
        try:
            for part in parts[:-1]:
                child = os.open(part, DIR_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
            return read_at(directory, parts[-1], limit)
        finally:
            os.close(directory)
    except OSError as error:
        raise Problem("project_file", f"{name}: {error.strerror}") from None


def texts_hash(files):
    return digest({name: hashlib.sha256(body.encode("utf-8")).hexdigest()
                   for name, body in files.items()})


@contextmanager
def locked_state(root):
    require(root.is_absolute(), "absolute_root", "use an absolute installation root")
    location = root / ".factory"
    try:
        location.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        parent = os.open(root, DIR_FLAGS)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    directory = os.open(location, DIR_FLAGS)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
                "unsafe_state", ".factory must be private and owned by the current user")
        lock = os.open("lock", READ_FLAGS | os.O_CREAT, 0o600, dir_fd=directory)
        try:
            info = os.fstat(lock)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
                    "unsafe_state", "invalid state lock")
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def history(directory, task_id):
    try:
        entries = decode(read_at(directory, f"{task_id}.json", JOURNAL_LIMIT), "local journal", depth=32)
    except FileNotFoundError:
        return []
    require(isinstance(entries, list) and all(isinstance(entry, dict) for entry in entries),
            "invalid_state", "the task journal must contain a list of attempts")
    return entries


def save_record(directory, name, value, limit):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    require(len(data) <= limit, "file_too_large", f"{name}: would exceed {limit} bytes")
    temp = f".write-{secrets.token_hex(8)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def save(directory, task_id, entries):
    save_record(directory, f"{task_id}.json", entries, JOURNAL_LIMIT)


class FileState:
    """Store per-installation checkpoints under the existing POSIX lock."""

    def __init__(self, directory):
        self.directory = directory

    def attempts(self, task_id):
        return history(self.directory, task_id)

    def save_attempts(self, task_id, entries):
        save(self.directory, task_id, entries)

    def task_ids(self):
        for name in os.listdir(self.directory):
            if name.endswith(".json") and matches(TASK_ID, name[:-5]):
                yield name[:-5]

    def pin(self):
        try:
            pin = decode(read_at(self.directory, "release.pin", FILE_LIMIT), "release pin")
        except FileNotFoundError:
            return None
        shape(pin, "generation release", "release pin")
        shape(pin["release"], "version code_hash archive_hash", "pinned release")
        require(matches(HEX_ID, pin["generation"]) and matches(HASH, pin["release"]["archive_hash"])
                and matches(HASH, pin["release"]["code_hash"]) and isinstance(pin["release"]["version"], str),
                "invalid_state", "invalid release pin")
        return pin

    def save_pin(self, pin):
        save_record(self.directory, "release.pin", pin, FILE_LIMIT)
