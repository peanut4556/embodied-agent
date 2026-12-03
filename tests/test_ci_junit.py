import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.run_core_ci import run_manifest, run_suite


class JUnitTests(unittest.TestCase):
    def export(self, case, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report"
            report = run_suite(
                unittest.defaultTestLoader.loadTestsFromTestCase(case), output, **kwargs
            )
            return report, ET.parse(output / "junit.xml").getroot()

    def test_success_and_timing(self):
        class Fixture(unittest.TestCase):
            def test_ok(self):
                self.assertTrue(True)

        report, root = self.export(Fixture)
        self.assertTrue(report["successful"])
        self.assertEqual(root.get("tests"), "1")
        self.assertEqual(root.get("failures"), "0")
        self.assertGreaterEqual(float(root.find("./testsuite/testcase").get("time")), 0)

    def test_subtests_failure_wins_over_skip(self):
        class Fixture(unittest.TestCase):
            def test_subtests(self):
                with self.subTest(value=1):
                    self.skipTest("skip")
                with self.subTest(value=2):
                    self.fail("bad <xml> & control\x00")

        report, root = self.export(Fixture, max_skips=1)
        self.assertFalse(report["successful"])
        self.assertEqual(root.get("tests"), "1")
        self.assertEqual(root.get("failures"), "1")
        self.assertEqual(root.get("skipped"), "0")
        self.assertIn("bad <xml> & control", root.find(".//failure").text)

    def test_fixture_error_is_not_empty_success(self):
        class Fixture(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("setup failed")

            def test_never(self):
                pass

        report, root = self.export(Fixture)
        self.assertFalse(report["successful"])
        self.assertEqual(root.get("errors"), "1")
        self.assertIsNotNone(root.find("./testsuite[@name='ci-policy']"))

    def test_skip_policy_has_separate_failure(self):
        class Fixture(unittest.TestCase):
            def test_skip(self):
                self.skipTest("unavailable")

        report, root = self.export(Fixture)
        self.assertFalse(report["successful"])
        self.assertEqual(root.get("skipped"), "1")
        self.assertEqual(root.get("failures"), "2")
        self.assertEqual(root.find("./testsuite[@name='core']").get("tests"), "1")

    def test_expected_failure_and_unexpected_success(self):
        class Fixture(unittest.TestCase):
            @unittest.expectedFailure
            def test_expected(self):
                self.fail("known")

            @unittest.expectedFailure
            def test_unexpected(self):
                pass

        report, root = self.export(Fixture)
        self.assertFalse(report["successful"])
        self.assertEqual(root.get("skipped"), "1")
        self.assertEqual(root.get("failures"), "1")

    def test_load_failure_writes_junit_error(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest"
            manifest.write_text("not_a_test_module")
            output = Path(directory) / "report"
            self.assertEqual(run_manifest(manifest, output), 3)
            root = ET.parse(output / "junit.xml").getroot()
            self.assertEqual(root.get("errors"), "1")
            self.assertEqual(root.find(".//testcase").get("name"), "load")
            self.assertTrue((output / "runner-error.json").exists())
