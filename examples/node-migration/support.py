"""Bounded data inputs and the offline runner used by the migration adapter."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from base64 import b64decode
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
MAX_JSON = 4 * 1024 * 1024
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


class Refusal(ValueError):
    """An input or capability is outside the supported migration scope."""


class Unavailable(Refusal):
    """The trusted runner could not make an observation."""


def need(condition, message):
    if not condition:
        raise Refusal(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(body):
    return hashlib.sha256(body).hexdigest()


def fingerprint(value):
    return sha(encode(value))


def decode(body):
    def unique(pairs):
        result = {}
        for name, value in pairs:
            need(name not in result, f"duplicate JSON key {name!r}")
            result[name] = value
        return result

    def invalid(value):
        raise Refusal(f"invalid JSON number {value}")

    return json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def read(path, limit=MAX_JSON):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        need(stat.S_ISREG(os.fstat(file.fileno()).st_mode), "expected a regular file")
        body = file.read(limit + 1)
    need(len(body) <= limit, f"{path.name} exceeds {limit} bytes")
    return body


def version(value):
    need(isinstance(value, str) and VERSION.fullmatch(value), "expected an exact stable version")
    return tuple(int(part) for part in value.split("."))


def identifier(value):
    need(isinstance(value, str) and ID.fullmatch(value), "expected a simple identifier")
    return value


def object_keys(data, required, optional=()):
    need(isinstance(data, dict) and set(required) <= data.keys() <= set(required) | set(optional),
         f"expected fields {', '.join(required)}")


@dataclass(frozen=True)
class Tool:
    root: Path
    node: str
    npm: str

    @property
    def binary(self):
        return self.root / "bin/node"

    @property
    def cli(self):
        return self.root / "lib/node_modules/npm/bin/npm-cli.js"

    def identity(self):
        npm_root = self.cli.parent.parent
        need(self.binary.resolve(strict=True) == self.binary and npm_root.resolve(strict=True) == npm_root,
             "the approved tool bundle must use its own Node and npm")
        entries = {}
        for path in sorted(npm_root.rglob("*")):
            need(not path.is_symlink(), "symlink in approved npm contents")
            if not path.is_dir():
                entries[path.relative_to(npm_root).as_posix()] = sha(read(path, 16 * 1024 * 1024))
        with self.binary.open("rb") as binary:
            return {"node": self.node, "npm": self.npm, "node_sha256": hashlib.file_digest(binary, "sha256").hexdigest(),
                    "npm_tree_sha256": fingerprint(entries)}


class Runner:
    """Execute a fixed Node invocation in an independent Seatbelt workspace."""

    def __init__(self, scratch):
        self.scratch = scratch
        need(platform.system() == "Darwin" and platform.machine() == "arm64" and
             Path("/usr/bin/sandbox-exec").is_file(), "an approved macOS arm64 Seatbelt runner is required")

    @contextmanager
    def workspace(self, files):
        with tempfile.TemporaryDirectory(dir=self.scratch, prefix="check-") as tmp:
            root = Path(tmp).resolve()
            for name in ("home", "cache", "tmp", "prefix", "project"):
                (root / name).mkdir()
            for name, content in files.items():
                path = root / "project" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            yield root

    def command(self, root, tool, args):
        env = {
            "PATH": str(tool.root / "bin"),
            "HOME": str(root / "home"),
            "TMPDIR": str(root / "tmp"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_CONFIG_HOME": str(root / "home"),
            "npm_config_cache": str(root / "cache"),
            "npm_config_prefix": str(root / "prefix"),
            "npm_config_userconfig": str(root / "home/npmrc"),
            "npm_config_globalconfig": str(root / "prefix/npmrc"),
            "LC_ALL": "C",
        }
        command = ["/usr/bin/sandbox-exec", "-D", f"WORK={root}", "-D", f"TOOL={tool.root}",
                   "-D", f"NODE={tool.binary}", "-f", str(HERE / "node.sb"), str(tool.binary), *args]
        with tempfile.TemporaryFile(dir=root) as output:
            try:
                run = subprocess.run(command, cwd=root / "project", env=env, stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=subprocess.STDOUT, timeout=30, check=False)
            except subprocess.TimeoutExpired as error:
                raise Unavailable("isolated tool timed out") from error
            output.seek(0)
            body = output.read(96 * 1024 + 1)
        if len(body) > 96 * 1024:
            raise Unavailable("isolated output limit exceeded")
        result = body.decode("utf-8", errors="replace")
        if run.returncode < 0 or result.startswith("sandbox-exec:"):
            raise Unavailable("isolated tool could not run")
        return run.returncode, result

    def actual(self, root, tool):
        rc, node = self.command(root, tool, ["-p", "JSON.stringify([process.versions.node,process.platform,process.arch])"])
        if rc != 0 or json.loads(node) != [tool.node, "darwin", "arm64"]:
            raise Unavailable("Node executable did not match its pin")
        rc, npm = self.command(root, tool, [str(tool.cli), "--version"])
        if rc != 0 or npm.strip() != tool.npm:
            raise Unavailable("npm executable did not match its pin")
        return {"node": tool.node, "npm": npm.strip(), "platform": "darwin-arm64"}

    def compatible(self, tool, engines):
        need(isinstance(engines, str) and 0 < len(engines) <= 160 and
             re.fullmatch(r"[0-9.vxX*<>=~^| -]+", engines), "unsupported npm engines.node range")
        with self.workspace({}) as root:
            actual = self.actual(root, tool)
            semver = tool.cli.parent.parent / "node_modules/semver"
            script = ("const [modulePath,node,published,installedPath]=process.argv.slice(1);"
                      "const semver=require(modulePath);const installed=require(installedPath).engines.node;"
                      "console.log(JSON.stringify([semver.satisfies(node,published),semver.satisfies(node,installed)]))")
            rc, output = self.command(root, tool, ["-e", script, str(semver), tool.node, engines,
                                                  str(tool.cli.parent.parent / "package.json")])
            need(rc == 0 and json.loads(output) == [True, True], "npm does not support this Node release")
        return actual


def releases(catalog, tools, runner, policy, today):
    """Intersect dist data, schedule dates, registry tags and approved executables."""
    index = decode(catalog["node-index.json"])
    schedule = decode(catalog["node-schedule.json"])
    registry = decode(catalog["npm-metadata.json"])
    need(isinstance(index, list) and len(index) <= 20_000 and isinstance(schedule, dict), "invalid Node release feed")
    need(isinstance(registry, dict) and registry.get("name") == "npm" and
         isinstance(registry.get("dist-tags"), dict) and isinstance(registry.get("versions"), dict),
         "invalid npm metadata")
    tags = registry["dist-tags"]
    latest = tags.get(policy["npm_tag"])
    version(latest)
    approved = []
    exclusions = []
    for tool in tools.values():
        try:
            rows = [row for row in index if isinstance(row, dict) and row.get("version") == "v" + tool.node]
            need(len(rows) == 1, "Node version missing or ambiguous in dist index")
            row = rows[0]
            major = version(tool.node)[0]
            dates = schedule.get(f"v{major}")
            need(isinstance(dates, dict), "Node line missing from the release schedule")
            release_day = date.fromisoformat(row["date"])
            start, end = (date.fromisoformat(dates[key]) for key in ("lts", "end"))
            maintenance = date.fromisoformat(dates["maintenance"])
            need(isinstance(row.get("lts"), str) and row["lts"] and row["lts"] == dates.get("codename"),
                 "Node release has no matching LTS designation")
            need(start <= release_day <= today < end and start <= maintenance < end and
                 (end - today).days >= policy["support_days"], "Node release is outside the support window")
            need(isinstance(row.get("files"), list) and "osx-arm64-tar" in row["files"], "Node build unavailable")
            need(row.get("npm") == tool.npm, "dist npm differs from the approved bundle")
            metadata = registry["versions"].get(tool.npm)
            need(isinstance(metadata, dict) and metadata.get("version") == tool.npm and
                 metadata.get("name") == "npm" and isinstance(metadata.get("engines"), dict) and
                 not metadata.get("deprecated") and isinstance(metadata.get("dist"), dict) and
                 isinstance(metadata["dist"].get("integrity"), str) and
                 metadata["dist"]["integrity"].startswith("sha512-"), "npm release metadata unavailable")
            integrity = metadata["dist"]["integrity"].removeprefix("sha512-")
            need(len(integrity) == 88 and len(b64decode(integrity, validate=True)) == 64, "invalid npm integrity")
            engines = metadata["engines"].get("node")
            actual = runner.compatible(tool, engines)
            approved.append({"actual": actual, "status": "maintenance" if today >= maintenance else "active_lts",
                             "support_ends": end.isoformat(), "maintenance_starts": maintenance.isoformat(),
                             "npm_engines_node": engines, "eligible": tool.npm == latest})
        except (KeyError, TypeError, OSError, ValueError) as error:
            exclusions.append({"node": tool.node, "npm": tool.npm, "reason": str(error)})
    candidates = [entry for entry in approved if entry["eligible"]]
    target = max(candidates, default=None,
                 key=lambda entry: (version(entry["actual"]["node"]), version(entry["actual"]["npm"])))
    unpinned = {}
    for row in index:
        if not isinstance(row, dict) or not isinstance(row.get("lts"), str):
            continue
        tag = row.get("version")
        if not isinstance(tag, str) or not tag.startswith("v") or not VERSION.fullmatch(tag[1:]):
            continue
        node = tag[1:]
        major = version(node)[0]
        if node not in tools and (major not in unpinned or version(node) > version(unpinned[major])):
            unpinned[major] = node
    return {"target": target, "approved": approved, "excluded": exclusions, "tag": policy["npm_tag"],
            "tag_version": latest, "latest_catalog_lts_without_tool": [unpinned[key] for key in sorted(unpinned)[-12:]]}
