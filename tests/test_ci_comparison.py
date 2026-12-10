import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_comparison import compare


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.before = self.root / "before.json"
        self.after = self.root / "after.json"

    def write(self, path, times, failures=()):
        path.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "tests_run": len(times),
                    "test_timings": [{"test": k, "duration_s": v} for k, v in times.items()],
                    "successful": not failures,
                    "unittest_successful": not failures,
                    "execution_inventory_matches": None,
                    "non_skipped_test_cases": len(times),
                    "policy": {"max_skips": 0, "issues": []},
                    "failures": [{"test": t, "traceback": "fixture"} for t in failures],
                    "errors": [],
                    "skipped": [],
                    "expected_failures": [],
                    "unexpected_successes": [],
                }
            )
        )

    def test_added_removed_and_outcome_changes(self):
        self.write(self.before, {"a": 1, "old": 1})
        self.write(self.after, {"a": 1, "new": 1}, failures=["a"])
        result = compare(self.before, self.after)
        self.assertEqual(result["added"], ["new"])
        self.assertEqual(result["removed"], ["old"])
        self.assertEqual(
            result["outcome_changes"], [{"test": "a", "before": "passed", "after": "failure"}]
        )
        self.assertFalse(result["current_successful"])

    def test_both_timing_thresholds_required(self):
        self.write(self.before, {"a": 1, "b": 0.001, "c": 1})
        self.write(self.after, {"a": 2, "b": 0.004, "c": 1.2})
        self.assertEqual(
            [r["test"] for r in compare(self.before, self.after)["slower_tests"]], ["a"]
        )

    def test_zero_baseline_is_json_serializable(self):
        self.write(self.before, {"a": 0})
        self.write(self.after, {"a": 0.1})
        result = compare(self.before, self.after)
        self.assertIsNone(result["slower_tests"][0]["ratio"])
        json.dumps(result, allow_nan=False)

    def test_read_only_hashes_and_self_comparison(self):
        self.write(self.before, {"a": 1})
        raw = self.before.read_bytes()
        result = compare(self.before, self.before)
        self.assertEqual(result["baseline_sha256"], result["current_sha256"])
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(raw, self.before.read_bytes())

    def test_invalid_thresholds_and_report_rejected(self):
        self.write(self.before, {"a": 1})
        for value in (True, 0, -1, float("inf")):
            with self.assertRaises(ValueError):
                compare(self.before, self.before, min_increase_s=value)
        self.after.write_text("{}")
        with self.assertRaises(ValueError):
            compare(self.before, self.after)
