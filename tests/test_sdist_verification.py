import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.verify_sdist import rebuild


class SdistTests(unittest.TestCase):
    def test_missing_source_does_not_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            with self.assertRaises(ValueError):
                rebuild(Path(directory) / "missing.tar.gz", output)
            self.assertFalse(output.exists())

    def test_existing_output_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "fixture.tar.gz"
            source.write_bytes(b"fixture")
            with self.assertRaises(FileExistsError):
                rebuild(source, directory)
            self.assertEqual(source.read_bytes(), b"fixture")

    def test_failed_build_and_empty_success_preserve_report(self):
        for code in (1, 0):
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "fixture.tar.gz"
                source.write_bytes(b"fixture")
                output = Path(directory) / "out"
                with (
                    patch(
                        "scripts.verify_sdist.subprocess.run",
                        return_value=subprocess.CompletedProcess([], code, "", "fixture"),
                    ),
                    self.assertRaises((RuntimeError, ValueError)),
                ):
                    rebuild(source, output)
                report = json.loads((output / "sdist-verification.json").read_text())
                self.assertFalse(report["passed"])
                self.assertEqual(report["build"]["exit_code"], code)
