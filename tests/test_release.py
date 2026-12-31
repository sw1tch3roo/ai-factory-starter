import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

SOURCE = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory(prefix="factory-release-tests-")
        cls.addClassCleanup(scratch.cleanup)
        cls.work = Path(scratch.name)
        cls.env = {"TMPDIR": scratch.name, "HOME": scratch.name}
        cls.a = cls.build(SOURCE, "a.pyz")
        cls.again = cls.build(SOURCE, "again.pyz")
        tree = cls.work / "other-source"
        tree.mkdir()
        for name in ("seed", "factory_engine"):
            shutil.copytree(SOURCE / name, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(SOURCE / "build_release.py", tree / "build_release.py")
        code = tree / "factory_engine/engine.py"
        code.write_bytes(code.read_bytes() + b"\n# A different engine under the same version label.\n")
        cls.b = cls.build(tree, "b.pyz")

    @classmethod
    def build(cls, source, name):
        archive = cls.work / name
        result = subprocess.run([sys.executable, "-B", str(source / "build_release.py"), str(archive)],
                                cwd=cls.work, env=cls.env, check=True, capture_output=True, text=True)
        return archive, result.stdout.strip()

    def cli(self, release, *args, root=None, error=None):
        archive, pin = release
        root_args = ["--root", str(root)] if root is not None else []
        result = subprocess.run([sys.executable, "-IB", str(SOURCE / "factory.py"), "--release", str(archive),
                                 "--sha256", pin, *root_args, *map(str, args)],
                                cwd=self.work, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, int(error is not None), result.stderr or result.stdout)
        output = json.loads(result.stderr if error else result.stdout)
        if error:
            self.assertEqual(output["error"], error)
        return output

    def test_reproducible_release_and_integrity_before_loading(self):
        self.assertEqual(self.a[0].read_bytes(), self.again[0].read_bytes())
        self.assertEqual(self.a[1], hashlib.sha256(self.a[0].read_bytes()).hexdigest())
        a, b = (self.cli(release, "version") for release in (self.a, self.b))
        self.assertEqual(a["version"], b["version"])
        self.assertNotEqual(a["code_hash"], b["code_hash"])
        tampered = self.work / "tampered.pyz"
        tampered.write_bytes(self.a[0].read_bytes() + b"changed")
        self.cli((tampered, self.a[1]), "init", self.work / "unexpected", error="release_integrity")
        self.assertFalse((self.work / "unexpected").exists())
        self.cli(self.a, "demo", error="absolute_root")
        self.cli(self.a, "demo", root="relative", error="absolute_root")

    def test_two_installations_upgrade_and_rollback_without_copying_code(self):
        roots = [self.work / name for name in ("route-one", "route-two")]
        for root in roots:
            self.cli(self.a, "init", root)
            self.cli(self.a, "demo", root=root, error="release_mismatch")
            self.cli(self.a, "select", root=root)
            self.assertFalse((root / "factory.py").exists())
            self.assertFalse((root / "factory_engine").exists())
        one, two = roots
        left, right = (self.cli(self.a, "request", "route-return", "--reserve", 2, root=root) for root in roots)
        self.assertNotEqual(left["request_id"], right["request_id"])
        self.assertNotEqual(left["revision"], right["revision"])
        self.cli(self.a, "request", "route-return", "--reserve", 2, root=two, error="pending_request")
        self.cli(self.b, "select", root=one, error="release_busy")
        second_pin = (two / ".factory/release.pin").read_bytes()
        response = self.work / "response.json"
        replacement = json.loads((SOURCE / "seed/product/demo.json").read_bytes())["replacements"]
        response.write_text(json.dumps(left["response_template"] | {"replacements": replacement}))
        self.cli(self.a, "submit", response, "--spent", 1, root=two, error="foreign_response")
        self.cli(self.a, "submit", response, root=one, error="usage_unknown")
        self.cli(self.b, "select", root=one, error="release_busy")
        accepted = self.cli(self.a, "submit", response, "--spent", 1, root=one)
        self.cli(self.a, "review", "route-return", "--approve", accepted["packet_hash"], root=one)
        pin_b = self.cli(self.b, "select", root=one)
        self.assertEqual(pin_b, self.cli(self.b, "select", root=one))
        self.assertEqual((two / ".factory/release.pin").read_bytes(), second_pin)
        self.cli(self.a, "status", root=one, error="release_mismatch")
        self.cli(self.b, "review", "route-return", "--approve", accepted["packet_hash"], root=one,
                 error="review_mismatch")
        changed = self.cli(self.b, "demo", root=one)
        self.assertEqual(changed["verdict"], "ready_for_review")
        self.cli(self.a, "select", root=one)
        self.cli(self.a, "review", "route-return", "--approve", changed["packet_hash"], root=one,
                 error="review_mismatch")
        rolled_back = self.cli(self.a, "demo", root=one)
        self.assertEqual(rolled_back["verdict"], "ready_for_review")
        self.assertNotEqual(rolled_back["revision"], accepted["revision"])
        first_state = self.cli(self.a, "status", "route-return", root=one)["tasks"]["route-return"]
        second_state = self.cli(self.a, "status", "route-return", root=two)["tasks"]["route-return"]
        self.assertEqual([row["spent"] for row in first_state["attempts"]], [1, 0, 0])
        self.assertEqual(second_state["attempts"][0]["request_id"], right["request_id"])
        self.assertIsNone(second_state["attempts"][0]["spent"])
        for root in roots:
            self.assertEqual((root / ".factory").stat().st_mode & 0o777, 0o700)
        self.assertFalse((self.work / ".factory").exists())

    def test_external_bootstrap_loads_engine_from_archive_without_path_fallback(self):
        boot_dir = self.work / "bootstrap"
        boot_dir.mkdir()
        bootstrap = shutil.copyfile(SOURCE / "factory.py", boot_dir / "factory.py")
        decoy = self.work / "factory_engine"
        decoy.mkdir()
        (decoy / "__init__.py").write_text('raise AssertionError("loaded package from the working directory")\n')
        absent = self.work / "no-package.pyz"
        with zipfile.ZipFile(absent, "w") as archive:
            archive.writestr("note", "deliberately missing factory_engine")
        script = """\
from importlib import util
from pathlib import Path
import sys

spec = util.spec_from_file_location("approved_bootstrap", Path(sys.argv[1]))
boot = util.module_from_spec(spec)
spec.loader.exec_module(boot)
with boot.load_release(sys.argv[2], sys.argv[3]) as engine:
    assert engine.args[0].identity["archive_hash"] == sys.argv[3]
try:
    with boot.load_release(sys.argv[4], sys.argv[5]):
        raise AssertionError("opened an archive without factory_engine")
except ImportError as error:
    assert "does not contain factory_engine" in str(error)
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(bootstrap), str(self.a[0]), self.a[1],
                        str(absent), hashlib.sha256(absent.read_bytes()).hexdigest()],
                       cwd=self.work, env=self.env, capture_output=True, check=True, timeout=15)

    def test_source_init_launcher_uses_its_absolute_root(self):
        root = self.work / "compat"
        subprocess.run([sys.executable, "-IB", str(SOURCE / "factory.py"), "init", str(root)],
                       cwd=self.work, env=self.env, check=True, capture_output=True)
        result = subprocess.run([sys.executable, "-IB", str(root / "factory.py"), "demo"],
                                cwd=self.work, env=self.env, check=True, capture_output=True)
        self.assertEqual(json.loads(result.stdout)["verdict"], "ready_for_review")
        self.assertTrue((root / ".factory/route-return.json").exists())
        self.assertFalse((root / "factory_engine").exists())
