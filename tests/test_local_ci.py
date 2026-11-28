import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_local_ci import run


class LocalCITests(unittest.TestCase):
    def test_first_failure_stops_work_but_summarizes(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            with patch(
                "scripts.run_local_ci.subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess([], 2),
                    subprocess.CompletedProcess([], 0),
                ],
            ) as child:
                report = run(output)
            self.assertFalse(report["passed"])
            self.assertEqual([r["name"] for r in report["stages"]], ["lint", "overview"])
            self.assertEqual(child.call_count, 2)
            self.assertEqual(report, json.loads((output / "local-ci.json").read_text()))

    def test_timeout_and_summary_failure_remain_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "scripts.run_local_ci.subprocess.run",
                side_effect=[
                    subprocess.TimeoutExpired("fixture", 300),
                    subprocess.CompletedProcess([], 1),
                ],
            ):
                report = run(Path(directory) / "run")
            self.assertFalse(report["passed"])
            self.assertTrue(report["stages"][0]["timed_out"])
            self.assertIn("summary_failure", report)

    def test_old_output_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "keep"
            marker.write_text("keep")
            with self.assertRaises(FileExistsError):
                run(directory)
            self.assertEqual(marker.read_text(), "keep")
