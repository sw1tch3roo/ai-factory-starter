"""Prepare the reviewed synthetic transport for a Starter-owned OSS pass."""

from hashlib import file_digest
from pathlib import Path
import shutil
import sys
import tarfile

archive, target = map(Path, sys.argv[1:])
with archive.open("rb") as stream:
    assert file_digest(stream, "sha256").hexdigest() == "7e1b529a6d5df2b78b0021b6605f15fa6f29b9b11ea136eb9d6ada6b31b2dec5"
target.mkdir(mode=0o700)
with tarfile.open(archive) as bundle:
    for name, filename in (("hosted_queue.py", "hosted_queue.py"), ("safe_tests.py", "safe_tests.py")):
        (target / filename).write_bytes(bundle.extractfile(name).read())

exercise = target / "hosted_queue.py"
body = exercise.read_text()
for old, new in (
    ("src = Path.cwd()", 'src = Path(os.environ["OSS_WEB_FIXTURE_SOURCE"])'),
    ('            shutil.copyfile(src / "sdd.chatgpt.example.json", host.profile / "sdd.json")',
     '            assert (host.profile / "sdd.json").read_bytes() == (src / "sdd.chatgpt.example.json").read_bytes()'),
    ('            choices = {"main":"fixture-main", "implement":"fixture-builder", "review":"fixture-reviewer"}',
     '            choices = host.choices'),
    ('            collect(host, [(REPO,10,title)], fixed_ids=True)\n            if scenario == "hosted":\n'
     '                from exercise import exercise\n                option.number = 10\n'
     "                exercise(host, select_executor, guard_root, lambda n: setattr(option, 'number', n))\n"
     '                return',
     '''            option.number = host.number or 10
            if option.number == 11:
                def missing_template(_report):
                    raise cycle.Blocked("The synthetic project template is unavailable.")
                scope.enter_context(patch.object(cycle, "template_sections", missing_template))
            host.process(select_executor, guard_root, inspect_reports)
            return'''),
    ('            observations, prompts = [], []','            observations, prompts, inspect_reports = [], [], []'),
    ('                return real_inspect(api, *args, **kwargs)',
     '                result = real_inspect(api, *args, **kwargs)\n                inspect_reports.append(result)\n                return result'),
):
    assert body.count(old) == 1
    body = body.replace(old, new)
exercise.write_text(body)
shutil.copyfile(Path(__file__).with_name("oss_fixture_driver.py"), target / "driver.py")
