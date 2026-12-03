import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_diagnostics import diagnose, main
from embodied_agent.ci_progress import ProgressJournal, inspect_progress


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def complete(self, successful=True):
        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="m.C.test_a")
        journal.record("case_finished", test="m.C.test_a")
        journal.record("suite_finished")
        journal.record("reports_complete", successful=successful)
        (self.root / "tests.json").write_text(
            json.dumps({"successful": successful, "tests_run": 1})
        )
        inventory = {
            "planned_tests": 1,
            "test_ids_sha256": hashlib.sha256(
                json.dumps(["m.C.test_a"], separators=(",", ":")).encode()
            ).hexdigest(),
        }
        (self.root / "test-inventory.json").write_text(json.dumps(inventory))

    def test_success_inventory_and_read_only(self):
        self.complete()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        result = diagnose(self.root)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["inventory_checked"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_missing_and_incomplete(self):
        self.assertEqual(diagnose(self.root)["status"], "missing")
        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="m.C.test_a")
        result = diagnose(self.root)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["progress"]["active_test"], "m.C.test_a")

    def test_mismatched_counts_flags_and_inventory(self):
        self.complete()
        path = self.root / "tests.json"
        for value in (
            {"successful": True, "tests_run": 2},
            {"successful": False, "tests_run": 1},
            {"successful": True, "tests_run": True},
        ):
            path.write_text(json.dumps(value))
            self.assertEqual(diagnose(self.root)["status"], "invalid")
        path.write_text('{"successful":true,"tests_run":1}')
        (self.root / "test-inventory.json").write_text(
            '{"planned_tests":1,"test_ids_sha256":"wrong"}'
        )
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_failure_and_runner_error_precedence(self):
        self.complete(False)
        self.assertEqual(diagnose(self.root)["status"], "failed")
        (self.root / "runner-error.json").write_text('{"successful":false}')
        self.assertEqual(diagnose(self.root)["issues"], ["runner_error"])
        (self.root / "runner-error.json").write_text("{}")
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_cli_exit_codes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--directory", str(self.root)]), 1)
            self.complete()
            self.assertEqual(main(["--directory", str(self.root)]), 0)
            (self.root / "tests.json").write_text("invalid")
            self.assertEqual(main(["--directory", str(self.root)]), 3)

    def test_time_validation(self):
        self.complete()
        path = self.root / "progress.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for value in (-1, True, "1", None, float("inf")):
            rows[1]["elapsed_s"] = value
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.assertRaises((ValueError, TypeError)):
                inspect_progress(path)

    def test_missing_report_and_symlink(self):
        self.complete()
        path = self.root / "tests.json"
        path.unlink()
        self.assertEqual(diagnose(self.root)["status"], "incomplete")
        path.symlink_to(self.root / "test-inventory.json")
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_failed_partial_inventory_is_diagnostic(self):
        self.complete(False)
        (self.root / "test-inventory.json").write_text(
            '{"planned_tests":2,"test_ids_sha256":"different"}'
        )
        result = diagnose(self.root)
        self.assertEqual(result["status"], "failed")
        self.assertIn("execution_inventory_mismatch", result["issues"])

    def test_overview_escapes_active_test(self):
        from scripts.summarize_ci import render

        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="<script>alert(1)</script>")
        text = render(
            {
                "job_status_before_summary": "failure",
                "stages": [
                    {
                        "stage": "Core tests",
                        "status": "incomplete",
                        "report": "test-results/tests.json",
                        "progress": inspect_progress(self.root / "progress.jsonl"),
                    }
                ],
            }
        )
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("started: 1; finished: 0", text)
