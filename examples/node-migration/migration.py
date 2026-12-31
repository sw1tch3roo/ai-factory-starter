"""Determine the smallest migration and verify it with trusted fixture tests."""

import difflib
import json
import re

import fixtures
from support import Refusal, decode, encode, fingerprint, need, object_keys, read, sha, version

MANIFEST = "package.json"
LOCK = "package-lock.json"
CI_PATH = ".github/workflows/ci.yml"
RUNTIME_FILES = (".nvmrc", ".node-version")
DEP = "compat-fixture"
TARGET_PATH = "index.cjs"
JSON_SPACE = re.compile(r"\s*")


def snapshot(root, fixture=None):
    need(root.is_dir() and not root.is_symlink(), "project directory unavailable")
    names = None if fixture is None else {*fixtures.code(fixture), MANIFEST, LOCK, CI_PATH, *RUNTIME_FILES}
    seen = {}
    for path in sorted(root.rglob("*")):
        need(not path.is_symlink(), "symlink in project")
        if not path.is_dir():
            name = path.relative_to(root).as_posix()
            need(len(seen) < 24, "project is larger than the synthetic runner allows")
            need(names is None or name in names, "unknown project file")
            seen[name] = read(path, 16_384)
    return seen


def revision(files):
    return fingerprint({name: sha(body) for name, body in files.items()})


def source_patch(which):
    old, new = {
        "util-is-boolean": (fixtures.BOOLEAN_OLD, fixtures.BOOLEAN_NEW),
        "util-is-number": (fixtures.NUMBER_OLD, fixtures.NUMBER_NEW),
    }[which]
    return {"path": TARGET_PATH, "old": old, "new": new}


def json_values(body, changes):
    """Replace scalar values by position while preserving other bytes."""
    text = body.decode()
    positions = {}
    decoder = json.JSONDecoder()

    def walk(start, path):
        start = JSON_SPACE.match(text, start).end()
        if text[start] == "{":
            cursor = JSON_SPACE.match(text, start + 1).end()
            while text[cursor] != "}":
                name, end = decoder.raw_decode(text, cursor)
                separator = JSON_SPACE.match(text, end).end()
                end = walk(separator + 1, path + (name,))
                cursor = JSON_SPACE.match(text, end).end()
                if text[cursor] == ",":
                    cursor = JSON_SPACE.match(text, cursor + 1).end()
            return cursor + 1
        value, end = decoder.raw_decode(text, start)
        if path in changes:
            need(isinstance(value, str), "only exact string declarations can be changed")
            positions[path] = (start, end)
        return end

    walk(0, ())
    need(positions.keys() == changes.keys(), "declaration is absent or ambiguous")
    for path, (start, end) in sorted(positions.items(), key=lambda item: item[1][0], reverse=True):
        if json.loads(text[start:end]) != changes[path]:
            text = text[:start] + json.dumps(changes[path]) + text[end:]
    return text.encode()


def declarations(files, fixture, base, target, strategy="metadata", edit=None):
    code = fixtures.code(fixture)
    need(set(files) <= set(code) | {MANIFEST, LOCK, CI_PATH, *RUNTIME_FILES} and
         all(files.get(name) == body for name, body in code.items()),
         "project files differ from the reviewed synthetic fixture")
    need(MANIFEST in files and LOCK in files, "package.json and a v3 package-lock.json are required")
    manifest, lock = decode(files[MANIFEST]), decode(files[LOCK])
    object_keys(manifest, ("name", "version", "private", "packageManager"),
                ("description", "engines", "devEngines", "dependencies"))
    need(manifest["name"] == "synthetic-" + fixture and manifest["private"] is True, "unsupported manifest")
    version(manifest["version"])
    need("description" not in manifest or isinstance(manifest["description"], str), "invalid description")
    base_node, base_npm = base
    node, npm = target
    need(manifest["packageManager"] == f"npm@{base_npm}", "packageManager does not resolve to the configured base")
    wanted_manifest = {("packageManager",): f"npm@{npm}"}
    wanted_lock = {}
    if "engines" in manifest:
        engines = manifest["engines"]
        object_keys(engines, (), ("node", "npm"))
        for key, old, new in (("node", base_node, node), ("npm", base_npm, npm)):
            if key in engines:
                need(engines[key] == old, f"engines.{key} is not the exact configured pin")
                wanted_manifest[("engines", key)] = new
                wanted_lock[("packages", "", "engines", key)] = new
    if "devEngines" in manifest:
        dev = manifest["devEngines"]
        object_keys(dev, (), ("runtime", "packageManager"))
        for key, name, old, new in (("runtime", "node", base_node, node), ("packageManager", "npm", base_npm, npm)):
            if key in dev:
                declaration = dev[key]
                object_keys(declaration, ("name", "version"), ("onFail",))
                need(declaration["name"] == name and declaration["version"] == old and
                     declaration.get("onFail", "error") == "error",
                     f"unsupported or conflicting devEngines.{key}")
                wanted_manifest[("devEngines", key, "version")] = new
    object_keys(lock, ("name", "version", "lockfileVersion", "requires", "packages"))
    need(lock["lockfileVersion"] == 3 and type(lock["lockfileVersion"]) is int and lock["requires"] is True and
         all(lock[key] == manifest[key] for key in ("name", "version")), "unsupported lockfile")
    package = {key: manifest[key] for key in ("name", "version", "engines", "dependencies") if key in manifest}
    packages = lock["packages"]
    need(isinstance(packages, dict) and packages.get("") == package, "manifest and lock root disagree")
    expected_packages = {"": package}
    if fixture == "dependency":
        need(manifest.get("dependencies") == {DEP: "file:vendor/compat-v1"}, "unsupported fixture dependency")
        expected_packages[f"node_modules/{DEP}"] = {"version": "1.0.0", "resolved": "file:vendor/compat-v1"}
    else:
        need("dependencies" not in manifest, "dependencies outside the reviewed synthetic fixture")
    need(packages == expected_packages, "dependency lock is outside the supported local fixture")
    result = files.copy()
    for name in RUNTIME_FILES:
        if name in files:
            need(files[name] in (base_node.encode(), (base_node + "\n").encode()), f"ambiguous {name} pin")
            result[name] = node.encode() + (b"\n" if files[name].endswith(b"\n") else b"")
    check_workflow(files, fixture, base_node, base_npm)
    result[CI_PATH] = fixtures.workflow(fixture, node, npm)

    if strategy in ("util-is-boolean", "executor"):
        expected = source_patch("util-is-boolean" if strategy == "util-is-boolean" else "util-is-number")
        need((fixture, edit) == (("boolean", expected) if strategy == "util-is-boolean" else ("number", expected)),
             "source edit is outside the reviewed proposal scope")
        before = result[expected["path"]]
        old = expected["old"].encode()
        need(before.count(old) == 1, "source edit is ambiguous")
        result[expected["path"]] = before.replace(old, expected["new"].encode(), 1)
    elif strategy == "local-dependency":
        need(fixture == "dependency" and edit is None, "dependency edit is outside the reviewed proposal scope")
        ref = "file:vendor/compat-v2"
        wanted_manifest[("dependencies", DEP)] = ref
        wanted_lock[("packages", "", "dependencies", DEP)] = ref
        wanted_lock[("packages", f"node_modules/{DEP}", "version")] = "2.0.0"
        wanted_lock[("packages", f"node_modules/{DEP}", "resolved")] = ref
    else:
        need(strategy == "metadata" and edit is None, "unsupported migration strategy")
    result[MANIFEST] = json_values(files[MANIFEST], wanted_manifest)
    result[LOCK] = json_values(files[LOCK], wanted_lock)
    return result


FAILURES = {
    "util-is-boolean": ("boolean", "util.isBoolean is not a function"),
    "executor": ("number", "util.isNumber is not a function"),
    "local-dependency": ("dependency", "compat-fixture v1 does not support this Node runtime"),
}


def check_workflow(files, fixture, node, npm):
    need(CI_PATH in files, "required CI workflow is absent")
    need(files[CI_PATH] == fixtures.workflow(fixture, node, npm), "unsupported CI workflow commands or runtime")


def check(runner, tool, files, fixture):
    check_workflow(files, fixture, tool.node, tool.npm)
    if not files["test.cjs"]:
        return {"result": "not_run", "reason": "no tracked test cases"}
    with runner.workspace(files) as root:
        actual = runner.actual(root, tool)
        rc, output = runner.command(root, tool, [str(tool.cli), *fixtures.install_args(fixture)])
        if rc:
            npm_error = re.search(r"^npm error code ([A-Z0-9]+)$", output, re.MULTILINE)
            return {"actual": actual, "result": "unavailable", "phase": "npm_ci",
                    "exit": rc, "code": npm_error[1] if npm_error else "unknown"}
        need(read(root / "project" / LOCK) == files[LOCK] and read(root / "project" / MANIFEST) == files[MANIFEST],
             "npm ci altered the checked declarations")
        rc, output = runner.command(root, tool, list(fixtures.TEST))
    cases = {name: status == "ok" for status, name in
             re.findall(r"^(ok|not ok) [0-9]+ - (primary behavior|neighboring behavior)$", output, re.MULTILINE)}
    totals = dict(re.findall(r"^# (tests|pass|fail) ([0-9]+)$", output, re.MULTILINE))
    if len(cases) != 2 or totals.get("tests") != "2" or totals.get("pass") != str(sum(cases.values())) or (
        totals.get("fail") != str(2 - sum(cases.values())) or rc != int(not all(cases.values()))
    ):
        return {"actual": actual, "result": "unavailable", "phase": "test_protocol", "exit": rc}
    failure = None
    if rc:
        failure = next((key for key, (name, detail) in FAILURES.items()
                        if name == fixture and re.search(r"^  error: ['\"]?" + re.escape(detail) +
                                                        r"['\"]?$", output, re.MULTILINE)), "test_failure")
    return {"actual": actual, "npm_ci": "passed", "result": "failed" if rc else "passed",
            "test_exit": rc, "cases": cases, "failure": failure,
            "dep0045_warning": "[DEP0045]" in output}


def diff(files, after):
    lines = []
    for name in sorted(files):
        if files[name] != after[name]:
            for line in difflib.unified_diff(files[name].decode().splitlines(keepends=True),
                                             after[name].decode().splitlines(keepends=True),
                                             "a/" + name, "b/" + name):
                lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(lines)


def task_id(project, source_revision, target, *, legacy=False):
    identity = [project["id"], source_revision, target["node"], target["npm"]]
    if not legacy:
        identity.append(project["team"])
    return "node-" + fingerprint(identity)[:43]


def require_strategy(context, strategy):
    if strategy in ("util-is-boolean", "local-dependency"):
        need(strategy in context["recipes"], "technique lacks approval in this campaign")
    if strategy == "executor":
        need(context["project"]["executor"], "no approved executor scope")


def proposal_artifact(plan, files, choice):
    project = plan["project"]
    strategy = choice["strategy"]
    base = project["base"]["node"], project["base"]["npm"]
    target = plan["target"]["actual"]["node"], plan["target"]["actual"]["npm"]
    after = declarations(files, project["fixture"], base, target, strategy, choice.get("edit"))
    changed = {name: after[name].decode() for name in after if files[name] != after[name]}
    return encode({"schema": 1, "plan": plan, "strategy": strategy, "source_revision": revision(files),
                   "diff": diff(files, after), "replacements": changed,
                   "recovery": "Apply against the exact source revision. Revert the patch to restore the original pair."})


def diagnose(runner, tools, plan, files, strategy="metadata", edit=None):
    project = plan["project"]
    target = plan["target"]["actual"]
    fixture = project["fixture"]
    baseline = tools[project["base"]["node"]]
    candidate = tools[target["node"]]
    base = baseline.node, baseline.npm
    pair = candidate.node, candidate.npm
    metadata = declarations(files, fixture, base, pair)
    old = check(runner, baseline, files, fixture)
    evidence = {"base": old}
    if old["result"] != "passed":
        return evidence
    switched = check(runner, candidate, metadata, fixture) if base != pair else old
    evidence["target_metadata_only"] = switched
    if strategy != "metadata":
        if switched["result"] != "failed" or switched["failure"] != strategy:
            return evidence
        repaired = declarations(files, fixture, base, pair, strategy, edit)
        evidence["target_after_fix"] = check(runner, candidate, repaired, fixture)
    return evidence


def assess(runner, tools, context, files, proposal, artifact):
    strategy = proposal["strategy"]
    try:
        require_strategy(context, strategy)
        expected = proposal_artifact(context, files, proposal)
        need(artifact == expected and decode(artifact)["replacements"], "artifact is empty or differs from the plan")
        evidence = diagnose(runner, tools, context, files, strategy, proposal.get("edit"))
    except (OSError, ValueError) as error:
        return {"outcome": "rejected" if isinstance(error, Refusal) and "artifact" in str(error)
                else "unavailable", "evidence": {"reason": str(error)}}
    target = evidence.get("target_metadata_only", {})
    final = target if strategy == "metadata" else evidence.get("target_after_fix", {})
    if any(result["result"] == "not_run" for result in evidence.values()):
        outcome = "not_run"
    elif any(result["result"] == "unavailable" for result in evidence.values()):
        outcome = "unavailable"
    elif evidence["base"]["result"] == "passed" and final.get("result") == "passed":
        outcome = "passed"
    else:
        outcome = "rejected"
    return {"outcome": outcome, "evidence": evidence}
