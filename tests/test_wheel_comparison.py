import tempfile
import unittest
import zipfile
from pathlib import Path

from embodied_agent.wheel_comparison import compare, payload


class WheelComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def wheel(self, name, entries, compression=zipfile.ZIP_STORED):
        path = self.root / name
        with zipfile.ZipFile(path, "w", compression=compression) as archive:
            for key, value in entries:
                archive.writestr(key, value)
        return path

    def test_compression_and_order_ignored(self):
        a = self.wheel("a.whl", [("p/a.py", "a"), ("p.dist-info/METADATA", "version")])
        b = self.wheel(
            "b.whl", [("p.dist-info/METADATA", "version"), ("p/a.py", "a")], zipfile.ZIP_DEFLATED
        )
        self.assertNotEqual(a.read_bytes(), b.read_bytes())
        self.assertTrue(compare(a, b)["equivalent"])

    def test_added_removed_and_metadata_change(self):
        a = self.wheel("a.whl", [("old", "a"), ("p.dist-info/METADATA", "v1")])
        b = self.wheel("b.whl", [("new", "b"), ("p.dist-info/METADATA", "v2")])
        result = compare(a, b)
        self.assertFalse(result["equivalent"])
        self.assertEqual(result["added"], ["new"])
        self.assertEqual(result["removed"], ["old"])
        self.assertEqual(result["changed"], ["p.dist-info/METADATA"])

    def test_unsafe_duplicate_and_empty_rejected(self):
        for index, entries in enumerate(([("../escape", "x")], [("a", "x"), ("a", "y")], [])):
            with self.assertRaises(ValueError):
                payload(self.wheel(f"{index}.whl", entries))

    def test_symlink_rejected(self):
        path = self.root / "link.whl"
        with zipfile.ZipFile(path, "w") as archive:
            entry = zipfile.ZipInfo("link")
            entry.external_attr = 0o120777 << 16
            archive.writestr(entry, "target")
        with self.assertRaises(ValueError):
            payload(path)
