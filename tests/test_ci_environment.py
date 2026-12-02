import importlib.metadata
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.check_ci_environment import inspect


class EnvironmentTests(unittest.TestCase):
    def test_missing_mismatched_and_unpinned_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins"
            path.write_text("ruff==1.0\nwheel==2.0\n")

            def version(name):
                if name == "wheel":
                    raise importlib.metadata.PackageNotFoundError(name)
                return "0.1"

            with patch(
                "scripts.check_ci_environment.importlib.metadata.version", side_effect=version
            ):
                result = inspect(path)
            self.assertFalse(result["passed"])
            self.assertEqual(
                {r["name"]: r["status"] for r in result["tools"]},
                {"pip": "unconstrained", "ruff": "mismatch", "wheel": "missing"},
            )

    def test_valid_pins_and_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins"
            path.write_text("# comment\nruff==1.0\n")
            with patch(
                "scripts.check_ci_environment.importlib.metadata.version", return_value="1.0"
            ):
                result = inspect(path)
            self.assertTrue(result["passed"])
            self.assertEqual(len(result["requirements_sha256"]), 64)

    def test_ambiguous_requirements_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins"
            for text in ("", "ruff>=1", "ruff==1\nRUFF==1", "-r other.txt"):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    inspect(path)

    def test_old_python_and_missing_pip_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins"
            path.write_text("ruff==1.0\n")
            with (
                patch(
                    "scripts.check_ci_environment.importlib.metadata.version", return_value="1.0"
                ),
                patch("scripts.check_ci_environment.sys.version_info", (3, 11)),
            ):
                self.assertFalse(inspect(path)["passed"])

            def version(name):
                if name == "pip":
                    raise importlib.metadata.PackageNotFoundError(name)
                return "1.0"

            with patch(
                "scripts.check_ci_environment.importlib.metadata.version", side_effect=version
            ):
                self.assertFalse(inspect(path)["passed"])

    def test_oversized_requirements_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins"
            path.write_bytes(b"#" * 65537)
            with self.assertRaisesRegex(ValueError, "too large"):
                inspect(path)
