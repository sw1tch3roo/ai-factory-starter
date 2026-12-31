"""Source reviewed for the synthetic macOS runner."""

import json

from support import encode

BASE = ("22.24.0", "10.9.9")
TARGET = ("24.24.0", "11.21.3")
NAMES = ("clean", "boolean", "baseline", "current", "dependency", "number", "empty")

BOOLEAN_OLD = "util.isBoolean(value)"
BOOLEAN_NEW = 'typeof value === "boolean"'
NUMBER_OLD = "util.isNumber(value)"
NUMBER_NEW = 'typeof value === "number"'

DEPS = {
    f"vendor/compat-v{major}/{name}": data
    for major, files in {
        1: {"package.json": b'{"name":"compat-fixture","version":"1.0.0","main":"index.cjs"}\n',
            "index.cjs": b"""if (Number(process.versions.node.split(".")[0]) >= 24) {
  throw new TypeError("compat-fixture v1 does not support this Node runtime");
}
module.exports = value => value + 1;
"""},
        2: {"package.json": b'{"name":"compat-fixture","version":"2.0.0","main":"index.cjs"}\n',
            "index.cjs": b"module.exports = value => value + 1;\n"},
    }.items()
    for name, data in files.items()
}

CI = """name: Fixture checks
on: [push]
jobs:
  test:
    runs-on: macos-14
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '{node}'
      - run: test "$(node --version)" = 'v{node}' && test "$(npm --version)" = '{npm}'
      - run: npm {install}
      - run: node {test}
"""

TEST = ("--test", "--test-reporter=tap", "test.cjs")


def install_args(fixture):
    flags = ("ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund")
    return flags + ("--install-links",) if fixture == "dependency" else flags


def workflow(fixture, node, npm):
    return CI.format(node=node, npm=npm, install=" ".join(install_args(fixture)), test=" ".join(TEST)).encode()


def checks(first, second):
    return f"""const assert = require("node:assert/strict");
const test = require("node:test");
const check = require("./index.cjs");

test("primary behavior", () => {{
  {first}
}});

test("neighboring behavior", () => {{
  {second}
}});
""".encode()


def code(name):
    if name == "empty":
        return {"index.cjs": b"module.exports = value => value;\n", "test.cjs": b""}
    if name in ("boolean", "number"):
        expression, first, second = {
            "boolean": (BOOLEAN_OLD, "assert.equal(check(false), true);",
                        'assert.equal(check("false"), false); assert.equal(check(true), true);'),
            "number": (NUMBER_OLD, "assert.equal(check(NaN), true);",
                       'assert.equal(check("1"), false); assert.equal(check(0), true);'),
        }[name]
        body = f'const util = require("node:util");\nmodule.exports = value => {expression};\n'.encode()
    elif name == "dependency":
        body = b'module.exports = value => require("compat-fixture")(value);\n'
        first, second = "assert.equal(check(2), 3);", "assert.equal(check(-1), 0);"
    else:
        body = b"module.exports = value => value + 1;\n"
        first = "assert.equal(check(2), 4);" if name == "baseline" else "assert.equal(check(2), 3);"
        second = "assert.equal(check(-1), 0);"
    files = {"index.cjs": body, "test.cjs": checks(first, second)}
    return files | DEPS if name == "dependency" else files


def project(name):
    node, npm = TARGET if name == "current" else BASE
    engines = {"node": node, "npm": npm}
    manifest = {"name": "synthetic-" + name, "version": "1.0.0", "private": True,
                "description": "A fictional project used for the Node migration checks.",
                "packageManager": f"npm@{npm}", "engines": engines,
                "devEngines": {
                    "runtime": {"name": "node", "version": node, "onFail": "error"},
                    "packageManager": {"name": "npm", "version": npm, "onFail": "error"},
                }}
    package = {"name": manifest["name"], "version": manifest["version"], "engines": engines}
    packages = {"": package}
    if name == "dependency":
        manifest["dependencies"] = package["dependencies"] = {"compat-fixture": "file:vendor/compat-v1"}
        packages["node_modules/compat-fixture"] = {
            "version": "1.0.0", "resolved": "file:vendor/compat-v1",
        }
    lock = {"name": package["name"], "version": package["version"], "lockfileVersion": 3,
            "requires": True, "packages": packages}
    docs = {"package.json": manifest, "package-lock.json": lock}
    return code(name) | {path: (json.dumps(value, indent=2) + "\n").encode() for path, value in docs.items()} | {
        ".node-version": (node + "\n").encode(),
        ".github/workflows/ci.yml": workflow(name, node, npm),
    }


def catalog():
    rows = [
        {"version": "v" + BASE[0], "npm": BASE[1], "date": "2026-10-20", "lts": "Jod",
         "files": ["osx-arm64-tar"]},
        {"version": "v" + TARGET[0], "npm": TARGET[1], "date": "2026-11-17", "lts": "Krypton",
         "files": ["osx-arm64-tar"]},
        {"version": "v25.99.0", "npm": TARGET[1], "date": "2026-11-18", "lts": False,
         "files": ["osx-arm64-tar"]},
    ]
    schedule = {
        "v22": {"lts": "2024-10-29", "maintenance": "2025-10-21", "end": "2027-04-30", "codename": "Jod"},
        "v24": {"lts": "2025-10-28", "maintenance": "2026-10-20", "end": "2028-04-30", "codename": "Krypton"},
        "v25": {"start": "2025-10-15", "maintenance": "2026-04-01", "end": "2026-06-01"},
    }
    metadata = {"name": "npm", "dist-tags": {"latest": TARGET[1]}, "versions": {}}
    for npm, requirement in ((BASE[1], "^18.17.0 || >=20.5.0"), (TARGET[1], "^20.17.0 || >=22.9.0")):
        metadata["versions"][npm] = {"version": npm, "name": "npm", "engines": {"node": requirement},
                                    "dist": {"integrity": "sha512-" + "A" * 86 + "=="}}
    return {path: encode(body) + b"\n" for path, body in zip(
        ("node-index.json", "node-schedule.json", "npm-metadata.json"), (rows, schedule, metadata), strict=True)}
