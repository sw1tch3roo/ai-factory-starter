import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROFILE = Path(__file__).resolve().parent
FACTORY = PROFILE.parents[1] / "factory.py"
SOURCE = "product/src/outcomes.py"


class SearchOutcomeTests(unittest.TestCase):
    def demo(self, **changes):
        table = {"complete_empty": "empty", "complete_matches": "results", "partial_read": "incomplete"}
        table.update(changes)
        with tempfile.TemporaryDirectory(prefix="search-outcome-") as directory:
            root = Path(directory)
            shutil.copyfile(FACTORY, root / "factory.py")
            shutil.copytree(PROFILE / "product", root / "product")
            fixture = root / "product/demo.json"
            demo = json.loads(fixture.read_bytes())
            demo["replacements"][SOURCE] = f"OUTCOMES = {table!r}\n"
            fixture.write_text(json.dumps(demo), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "factory.py", "demo"],
                cwd=root, env={"TMPDIR": directory}, capture_output=True, timeout=15,
            )
        self.assertTrue(result.stdout, result.stderr.decode("utf-8"))
        return result.returncode, json.loads(result.stdout)

    def test_correct_table(self):
        code, packet = self.demo()
        self.assertEqual((code, packet["verdict"]), (0, "ready_for_review"))
        self.assertEqual([check["observed"] for check in packet["checks"]], [
            ["empty", "empty"], ["empty", "results"],
            ["incomplete", "incomplete"], ["empty", "results"],
        ])

    def test_completed_search_outcomes_are_preserved(self):
        for changes, observed in (
            ({"complete_matches": "empty"}, ["empty", "empty"]),
            ({"complete_empty": "incomplete"}, ["incomplete", "results"]),
        ):
            with self.subTest(changes=changes):
                code, packet = self.demo(**changes)
                self.assertEqual((code, packet["verdict"]), (1, "verification_failed"))
                self.assertEqual(packet["stage"], "candidate_control")
                self.assertEqual(packet["checks"][-1]["observed"], observed)

    def test_incomplete_search_with_matches_is_not_successful(self):
        code, packet = self.demo(partial_read="results")
        self.assertEqual((code, packet["verdict"]), (1, "verification_failed"))
        self.assertEqual(packet["stage"], "candidate_fix")
        check = packet["checks"][-1]
        self.assertGreater(check["input"][1]["matches"], 0)
        self.assertEqual(check["observed"][1], "results")
        self.assertEqual(check["expected"][1], "incomplete")
