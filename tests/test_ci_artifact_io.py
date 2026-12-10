import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from embodied_agent.ci_artifact_io import read_artifact


class ArtifactReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "report"
        self.path.write_bytes(b"abc")

    def test_exact_size_and_empty_file(self):
        self.assertEqual(read_artifact(self.path, limit=3), b"abc")
        self.path.write_bytes(b"")
        self.assertEqual(read_artifact(self.path, limit=0), b"")

    def test_size_and_limit_validation(self):
        for limit in (2, -1, True, 1.5):
            with self.assertRaises(ValueError):
                read_artifact(self.path, limit=limit)

    def test_directory_symlink_and_fifo_rejected_before_open(self):
        link = self.root / "link"
        link.symlink_to(self.path)
        paths = [self.root, link]
        if hasattr(os, "mkfifo"):
            fifo = self.root / "fifo"
            os.mkfifo(fifo)
            paths.append(fifo)
        with patch("embodied_agent.ci_artifact_io.os.open") as opened:
            for path in paths:
                with self.assertRaises(ValueError):
                    read_artifact(path)
            opened.assert_not_called()

    def test_replacement_between_stat_and_open_rejected_and_closed(self):
        original = os.open

        def replace(path, flags):
            replacement = self.root / "replacement"
            replacement.write_bytes(b"new")
            replacement.replace(self.path)
            return original(path, flags)

        with (
            patch("embodied_agent.ci_artifact_io.os.open", side_effect=replace),
            patch("embodied_agent.ci_artifact_io.os.close", wraps=os.close) as closed,
        ):
            with self.assertRaisesRegex(ValueError, "replaced"):
                read_artifact(self.path)
            closed.assert_called_once()

    def test_growth_after_initial_stat_rejected(self):
        original = os.open

        def grow(path, flags):
            self.path.write_bytes(b"longer data")
            return original(path, flags)

        with (
            patch("embodied_agent.ci_artifact_io.os.open", side_effect=grow),
            self.assertRaisesRegex(ValueError, "too large"),
        ):
            read_artifact(self.path, limit=3)
