"""Assemble the offline runtime from the approved hosted exercise."""

import argparse
import ast
from hashlib import file_digest
from pathlib import Path
import shutil
import tarfile
from textwrap import dedent, indent

REVIEWED_EXERCISE = "7e1b529a6d5df2b78b0021b6605f15fa6f29b9b11ea136eb9d6ada6b31b2dec5"

IMPORTS = '''"""Synthetic upstream and package evidence from the approved exercise."""
from difflib import unified_diff
from hashlib import sha1, sha256
from pathlib import Path
import re
import subprocess
import tempfile
import time
from unittest.mock import patch

import cycle
import factory
from factory_evaluate_cases import exact_fixture
import local
import publish as publication
import sdd
import selection
'''

FUNCTIONS = (
    "upstream", "source_tree", "preparation", "test_source", "test_patch", "oid", "checkout_files",
    "tree_id", "apply_checked", "git_objects", "run_node", "baseline", "batch", "git", "source_git",
)


def approved_functions(body):
    """Keep the adapters used by the hosted pass and omit its review scenarios."""
    lines = body.splitlines(keepends=True)
    root = ast.parse(body)
    case = next(node for node in root.body if isinstance(node, ast.ClassDef) and node.name == "LocalAdaptation")
    exercise = next(node for node in case.body if isinstance(node, ast.FunctionDef)
                    and node.name == "test_method_reaches_fresh_checks_review_and_reinspection")
    functions = {node.name: node for node in exercise.body[0].body if isinstance(node, ast.FunctionDef)}
    for name in FUNCTIONS:
        node = functions[name]
        if name == "run_node":
            # Its first branch belongs to the native review. Use the pinned local Node check.
            code = lines[node.lineno - 1:node.lineno] + lines[node.body[0].end_lineno:node.end_lineno]
        else:
            code = lines[node.lineno - 1:node.end_lineno]
        fragment = dedent("".join(code))
        if name == "upstream":
            fragment = fragment.replace('    n = option.number\n', '    n = number\n')
            fragment = fragment.replace('TREE if option.drift == "base" else BASE', 'BASE')
            fragment = fragment.replace('"different-node" if option.foreign_node else NODE', 'NODE')
            fragment = fragment.replace(' +\n                           discussions.get(n, "")', '')
            fragment = fragment.replace(' +\n                               discussions.get(n, "")', '')
            fragment = fragment.replace('"1" * 40 if option.drift != "policy" else "2" * 40', '"1" * 40')
            start = fragment.index('        if (option.final_read_error')
            end = fragment.index('        if path in ', start)
            fragment = fragment[:start] + fragment[end:]
            fragment = fragment.replace('        if option.block:\n            raw["issue"]["closedByPullRequestsReferences"]["totalCount"] = 1\n', '')
            fragment = fragment.replace('    option.reads.append(api)\n', '')
        elif name == "run_node":
            anchor = "    with tempfile.TemporaryDirectory"
            flags = ['node', '--test', '--test-reporter=junit', '--']
            fragment = fragment.replace(anchor,
                f"    argv = repro['argv']\n    assert argv[:4] == {flags!r} and len(argv) == 5\n"
                "    assert re.fullmatch(r'[a-zA-Z0-9_.-]+[.]cjs', argv[4])\n"
                "    assert all(re.fullmatch(r'[a-zA-Z0-9_.-]+[.]cjs', name) for name in repro['files'])\n"
                + anchor)
        elif name == "baseline":
            fragment = ('def baseline(_run, repro, *, control_argv=None):\n'
                        '    code, output = run_node(repro)\n'
                        '    return code, output, None, None\n')
        fragment = (fragment.replace('TREE if option.drift == "base" else BASE', 'BASE')
                    .replace('"sha256:" + "e" * 64 if option.drift == "image" else (NATIVE_IMAGE if native else IMAGE)', 'IMAGE')
                    .replace('option.number', 'number')
                    .replace('self.url(', 'issue_url(')
                    .replace('dir=host.project', 'dir=Path.cwd()')
                    .replace('subprocess.run(repro["argv"],', 'subprocess.run([node, *repro["argv"][1:]],')
                    .replace('    observations.append("paired_and_regression")\n', '')
                    .replace('self.assertEqual(supplied, test_patch())', 'assert supplied == test_patch()')
                    .replace('self.fail(', 'raise AssertionError('))
        yield fragment
    # The reviewed selector requests the research response with an empty prompt.
    answer = functions["role"].body[-1].value.elts[1]
    literal = ast.get_source_segment(body, answer).replace(
        '"unobserved source" if option.wrong_line else SOURCE.strip()', 'SOURCE.strip()').replace(
        ' if proposed else None', '')
    yield "def specification():\n    return " + literal + "\n"


def build(archive, target):
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != REVIEWED_EXERCISE:
            raise ValueError("The replay archive is not the approved OSS exercise")
    with tarfile.open(archive) as bundle:
        body = bundle.extractfile("hosted_queue.py").read().decode()
    root = ast.parse(body)
    constants = {"BASE", "NODE", "IMAGE", "SOURCE", "FIXED", "REPO"}
    prelude = "".join(ast.get_source_segment(body, node) + "\n" for node in root.body if isinstance(node, ast.Assign)
                      and any(isinstance(var, ast.Name) and var.id in constants for var in node.targets))
    sdk_start = body.index('            sdk_body = sdk_body.replace(')
    sdk_end = body.index('            sdk_path.write_text(sdk_body)', sdk_start)
    sdk_transform = dedent(body[sdk_start:sdk_end])
    replacement, capture = sdk_transform.split('if scenario == "hosted":\n', 1)
    sdk_transform = replacement + dedent(capture)
    generated = (IMPORTS + "\n\n" + prelude + "\n\ndef configure_sdk(sdk_body):\n"
                 + indent(sdk_transform, "    ") + "    return sdk_body\n\n\n"
                 + 'def issue_url(number):\n    return f"https://github.com/{REPO}/issues/{number}"\n\n\n'
                 + "def install(scope, number, node, reports):\n    issue_update = {}\n\n"
                 + indent("\n\n".join(approved_functions(body)), "    ")
                 + '''
    original_inspect = cycle.inspect_entry

    def inspect(api, *args, **kwargs):
        result = original_inspect(api, *args, **kwargs)
        reports.append(result)
        return result

    for owner, name, callback in (
        (factory, "Api", lambda **_: upstream()),
        (cycle, "inspect_entry", inspect),
        (cycle.oss, "prepare", preparation),
        (sdd, "clone_base", lambda *_: None),
        (sdd, "git", source_git),
        (sdd.batch, "probe_reproduction", baseline),
        (sdd.batch, "check", batch),
        (cycle, "git", git),
        (cycle, "diff", lambda *_: test_patch()),
        (local, "diff", lambda *_: test_patch()),
        (publication, "git", git_objects),
    ):
        scope.enter_context(patch.object(owner, name, side_effect=callback))

    return specification
''')
    compile(generated, "candidate.py", "exec")
    for marker in ("option.", "discussions", "docker", "self.", "host.", "unittest.main"):
        if marker in generated:
            raise ValueError(f"Unexpected review code in the demo runtime ({marker})")
    target.mkdir(mode=0o700)
    (target / "candidate.py").write_text(generated)
    shutil.copyfile(Path(__file__).with_name("driver.py"), target / "driver.py")
    for name in ("candidate.py", "driver.py"):
        (target / name).chmod(0o644)
    print("Assembled the offline OSS fixture.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        build(args.archive, args.target)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.exit(2, f"{error}\n")
