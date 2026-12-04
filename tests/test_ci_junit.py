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

    def test_mixed_failure_error_skip_has_one_final_outcome(self):
        class Fixture(unittest.TestCase):
            def test_mixed(self):
                with self.subTest(value="failure"):
                    self.fail("assertion detail")
                with self.subTest(value="error"):
                    raise RuntimeError("exception detail")
                with self.subTest(value="skip"):
                    self.skipTest("optional detail")

        report, root = self.export(Fixture, max_skips=1)
        self.assertFalse(report["successful"])
        self.assertEqual(root.get("tests"), "1")
        self.assertEqual(root.get("failures"), "0")
        self.assertEqual(root.get("errors"), "1")
        self.assertEqual(root.get("skipped"), "0")
        case = root.find("./testsuite/testcase")
        self.assertEqual(len(case), 1)
        for detail in ("assertion detail", "exception detail", "optional detail"):
            self.assertIn(detail, case.find("error").text)
        self.assertEqual(len(report["failures"]), 1)
        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(len(report["skipped"]), 1)

    def test_multiple_assertion_failures_merge_without_loss(self):
        class Fixture(unittest.TestCase):
            def test_many(self):
                for value in range(3):
                    with self.subTest(value=value):
                        self.fail(f"failure number {value}")

        _, root = self.export(Fixture)
        self.assertEqual(root.get("failures"), "1")
        self.assertEqual(len(root.findall(".//failure")), 1)
        for value in range(3):
            self.assertIn(f"failure number {value}", root.find(".//failure").text)

    def test_multiple_skip_reasons_preserved(self):
        class Fixture(unittest.TestCase):
            def test_optional(self):
                for value in range(2):
                    with self.subTest(value=value):
                        self.skipTest(f"reason {value}")

        report, root = self.export(Fixture, max_skips=2)
        self.assertTrue(report["successful"])
        self.assertEqual(root.get("skipped"), "1")
        self.assertEqual(len(root.findall(".//skipped")), 1)
        self.assertIn("reason 0", root.find(".//skipped").text)
        self.assertIn("reason 1", root.find(".//skipped").text)

    def test_body_failure_and_teardown_error_both_retained(self):
        class Fixture(unittest.TestCase):
            def test_body(self):
                self.fail("body failure")

            def tearDown(self):
                raise RuntimeError("cleanup error")

        _, root = self.export(Fixture)
        self.assertEqual(root.get("errors"), "1")
        self.assertEqual(root.get("failures"), "0")
        self.assertIn("body failure", root.find(".//error").text)
        self.assertIn("cleanup error", root.find(".//error").text)

    def test_normalization_is_idempotent_and_xml_safe(self):
        from scripts.run_core_ci import normalize_junit_outcomes, xml_text

        case = ET.Element("testcase")
        for kind in ("failure", "error"):
            node = ET.SubElement(case, kind, message=xml_text("<tag> & bad\x00"))
            node.text = xml_text("trace\ud800")
        normalize_junit_outcomes(case)
        first = ET.tostring(case)
        normalize_junit_outcomes(case)
        self.assertEqual(first, ET.tostring(case))
        self.assertEqual(len(ET.fromstring(first)), 1)
