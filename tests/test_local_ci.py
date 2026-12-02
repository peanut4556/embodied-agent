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
                "scripts.run_local_ci.run_logged",
                side_effect=[
                    subprocess.CompletedProcess([], 2),
                    subprocess.CompletedProcess([], 0),
                ],
            ) as child:
                report = run(output)
            self.assertFalse(report["passed"])
            self.assertEqual([r["name"] for r in report["stages"]], ["environment", "overview"])
            self.assertEqual(child.call_count, 2)
            self.assertEqual(report, json.loads((output / "local-ci.json").read_text()))

    def test_timeout_and_summary_failure_remain_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "scripts.run_local_ci.run_logged",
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

    def test_logged_process_preserves_output_and_exit(self):
        import os
        import sys

        from scripts.run_local_ci import run_logged

        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "log"
            with log.open("w") as stream:
                result = run_logged(
                    [sys.executable, "-c", "print('fixture'); raise SystemExit(7)"],
                    cwd=directory,
                    env=dict(os.environ),
                    stdout=stream,
                    timeout=5,
                )
            self.assertEqual(result.returncode, 7)
            self.assertIn("fixture", log.read_text())

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX process groups required")
    def test_timeout_stops_descendant_after_parent_exits(self):
        import os
        import sys
        import time

        from scripts.run_local_ci import run_logged

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root / "child.py"
            child.write_text(
                "import signal,time,pathlib\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "pathlib.Path('ready').write_text('ready')\ntime.sleep(1.5)\n"
                "pathlib.Path('escaped').write_text('still running')\n"
            )
            parent = root / "parent.py"
            parent.write_text(
                "import subprocess,sys,time\nsubprocess.Popen([sys.executable,'child.py'])\n"
                "time.sleep(30)\n"
            )
            with (
                (root / "log").open("w") as stream,
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                run_logged(
                    [sys.executable, str(parent)],
                    cwd=root,
                    env=dict(os.environ),
                    stdout=stream,
                    timeout=0.8,
                )
            self.assertTrue((root / "ready").exists())
            time.sleep(1.5)
            self.assertFalse((root / "escaped").exists())

    def test_invalid_budgets_do_not_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            for value in (0, -1, True, float("nan"), float("inf")):
                with self.assertRaises(ValueError):
                    run(output, total_timeout=value)
                self.assertFalse(output.exists())

    def test_remaining_budget_caps_stage_and_summary_is_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "scripts.run_local_ci.run_logged",
                side_effect=[
                    subprocess.CompletedProcess([], 1),
                    subprocess.CompletedProcess([], 0),
                ],
            ) as child:
                report = run(
                    Path(directory) / "out", total_timeout=2, stage_timeout=10, summary_timeout=3
                )
            self.assertLessEqual(child.call_args_list[0].kwargs["timeout"], 2)
            self.assertEqual(child.call_args_list[1].kwargs["timeout"], 3)
            self.assertFalse(report["passed"])
            self.assertTrue(all(row["duration_s"] >= 0 for row in report["stages"]))

    def test_exhausted_budget_never_launches_business_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("scripts.run_local_ci.time.monotonic", side_effect=[0, 2, 2, 2, 2, 2]),
                patch(
                    "scripts.run_local_ci.run_logged",
                    return_value=subprocess.CompletedProcess([], 0),
                ) as child,
            ):
                report = run(Path(directory) / "out", total_timeout=1)
            self.assertEqual(child.call_count, 1)
            self.assertEqual(report["stages"][0]["name"], "environment")
            self.assertFalse(report["stages"][0]["started"])
            self.assertTrue(report["stages"][0]["budget_exhausted"])
            self.assertFalse(report["passed"])

    def test_keyboard_interrupt_stops_summary_and_records_cancellation(self):
        from scripts.run_local_ci import exit_code

        with tempfile.TemporaryDirectory() as directory:
            with patch("scripts.run_local_ci.run_logged", side_effect=KeyboardInterrupt) as child:
                report = run(Path(directory) / "out")
            self.assertEqual(child.call_count, 1)
            self.assertTrue(report["cancelled"])
            self.assertTrue(report["stages"][0]["interrupted"])
            self.assertEqual(report["stages"][-1]["skipped"], "pipeline_cancelled")
            self.assertEqual(exit_code(report), 130)

    def test_termination_report_uses_signal_exit_code(self):
        import signal

        from scripts.run_local_ci import PipelineInterrupted, exit_code

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            with patch(
                "scripts.run_local_ci.run_logged", side_effect=PipelineInterrupted(signal.SIGTERM)
            ):
                report = run(output)
            self.assertEqual(exit_code(report), 143)
            self.assertEqual(report, json.loads((output / "local-ci.json").read_text()))

    def test_summary_interruption_cannot_be_success(self):
        from scripts.run_local_ci import exit_code

        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "scripts.run_local_ci.run_logged",
                side_effect=[subprocess.CompletedProcess([], 1), KeyboardInterrupt],
            ):
                report = run(Path(directory) / "out")
            self.assertTrue(report["cancelled"])
            self.assertFalse(report["passed"])
            self.assertEqual(exit_code(report), 130)
