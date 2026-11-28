import json
import tempfile
import unittest
from pathlib import Path

from scripts.summarize_ci import REPORTS, collect, render


class SummaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def populate(self):
        for _, relative, keys in REPORTS:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            value = True
            for key in reversed(keys):
                value = {key: value}
            if keys[0] == "result":
                value["ok"] = True
            path.write_text(json.dumps(value))

    def test_missing_is_not_success(self):
        result = collect(self.root, "failure")
        self.assertFalse(result["all_reports_passed"])
        self.assertTrue(all(r["status"] == "missing" for r in result["stages"]))
        self.assertIn("**failure**", render(result))

    def test_reports_do_not_override_failed_job(self):
        self.populate()
        result = collect(self.root, "failure")
        self.assertTrue(result["all_reports_passed"])
        self.assertEqual(result["job_status_before_summary"], "failure")

    def test_runner_error_overrides_success(self):
        self.populate()
        (self.root / "test-results/runner-error.json").write_text("{}")
        self.assertEqual(collect(self.root)["stages"][0]["status"], "failed")

    def test_bad_flag_duplicate_json_and_false_result(self):
        self.populate()
        path = self.root / "test-results/tests.json"
        for raw in ('{"successful":"true"}', '{"successful":true,"successful":true}', "{}"):
            path.write_text(raw)
            self.assertEqual(collect(self.root)["stages"][0]["status"], "invalid")
        path.write_text('{"successful":false}')
        self.assertEqual(collect(self.root)["stages"][0]["status"], "failed")
