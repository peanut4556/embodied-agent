import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_progress import ProgressJournal, inspect_progress
from scripts.run_core_ci import run_suite
from scripts.summarize_ci import collect


class ProgressTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "progress.jsonl"

    def test_complete_suite_matches_actual_count(self):
        class Fixture(unittest.TestCase):
            def test_ok(self):
                pass

        output = self.root / "results"
        run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Fixture), output)
        result = inspect_progress(output / "progress.jsonl")
        self.assertTrue(result["complete"])
        self.assertTrue(result["successful"])
        self.assertEqual(result["finished_tests"], 1)
        self.assertIsNone(result["active_test"])

    def test_partial_tail_preserves_last_complete_event(self):
        journal = ProgressJournal(self.path)
        journal.record("suite_started")
        journal.record("case_started", test="module.Case.test_a")
        with self.path.open("ab") as stream:
            stream.write(b'{"sequence":3')
        result = inspect_progress(self.path)
        self.assertFalse(result["complete"])
        self.assertTrue(result["truncated_tail"])
        self.assertEqual(result["active_test"], "module.Case.test_a")

    def test_invalid_sequences_and_transitions_rejected(self):
        for rows in (
            [{"sequence": True, "event": "suite_started"}],
            [{"sequence": 2, "event": "suite_started"}],
            [{"sequence": 1, "event": "case_finished", "test": "a"}],
            [
                {"sequence": 1, "event": "suite_started"},
                {"sequence": 2, "event": "case_started", "test": "a"},
                {"sequence": 3, "event": "case_finished", "test": "b"},
            ],
        ):
            self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.assertRaises(ValueError):
                inspect_progress(self.path)

    def test_incomplete_journal_overrides_success_report(self):
        output = self.root / "test-results"
        output.mkdir()
        (output / "tests.json").write_text('{"successful":true}')
        journal = ProgressJournal(output / "progress.jsonl")
        journal.record("suite_started")
        journal.record("suite_finished")
        row = next(r for r in collect(self.root)["stages"] if r["stage"] == "Core tests")
        self.assertEqual(row["status"], "incomplete")
        self.assertEqual(row["progress"]["phase"], "reporting")

    def test_real_process_exit_preserves_active_test(self):
        code = """import os, unittest
from scripts.run_core_ci import run_suite
class Crash(unittest.TestCase):
    def test_crash(self):
        os._exit(23)
run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Crash), __import__('sys').argv[1])
"""
        root = Path(__file__).resolve().parents[1]
        output = self.root / "crash"
        child = subprocess.run(
            [sys.executable, "-c", code, str(output)],
            cwd=root,
            env=dict(os.environ, PYTHONPATH=os.pathsep.join((str(root), str(root / "src")))),
            check=False,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(child.returncode, 23)
        result = inspect_progress(output / "progress.jsonl")
        self.assertEqual(result["started_tests"], 1)
        self.assertEqual(result["finished_tests"], 0)
        self.assertTrue(result["active_test"].endswith(".Crash.test_crash"))
        self.assertFalse(result["complete"])
        self.assertFalse((output / "tests.json").exists())

    def test_symlink_size_and_existing_journal_rejected(self):
        ProgressJournal(self.path)
        with self.assertRaises(FileExistsError):
            ProgressJournal(self.path)
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            inspect_progress(link)
        self.path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        with self.assertRaises(ValueError):
            inspect_progress(self.path)

    def test_failed_completion_cannot_override_failure(self):
        output = self.root / "test-results"
        output.mkdir()
        (output / "tests.json").write_text('{"successful":true}')
        journal = ProgressJournal(output / "progress.jsonl")
        journal.record("suite_started")
        journal.record("suite_finished")
        journal.record("reports_complete", successful=False)
        row = next(r for r in collect(self.root)["stages"] if r["stage"] == "Core tests")
        self.assertEqual(row["status"], "failed")
