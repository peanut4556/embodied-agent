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
            self.assertEqual([r["name"] for r in report["stages"]], ["lint", "overview"])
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
