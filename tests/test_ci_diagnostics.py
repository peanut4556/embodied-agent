import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_diagnostics import diagnose, main
from embodied_agent.ci_progress import ProgressJournal, inspect_progress


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def complete(self, successful=True):
        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="m.C.test_a")
        journal.record("case_finished", test="m.C.test_a")
        journal.record("suite_finished")
        journal.record("reports_complete", successful=successful)
        (self.root / "tests.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "successful": successful,
                    "unittest_successful": successful,
                    "tests_run": 1,
                    "execution_inventory_matches": True,
                    "non_skipped_test_cases": 1,
                    "policy": {"max_skips": 0, "issues": []},
                    "failures": []
                    if successful
                    else [{"test": "m.C.test_a", "traceback": "failed"}],
                    "errors": [],
                    "skipped": [],
                    "expected_failures": [],
                    "unexpected_successes": [],
                    "test_timings": [{"test": "m.C.test_a", "duration_s": 0.1}],
                }
            )
        )
        failure = "" if successful else "<failure>failed</failure>"
        counts = (
            f'time="0.100000" tests="1" failures="{int(not successful)}" errors="0" skipped="0"'
        )
        (self.root / "junit.xml").write_text(
            f'<testsuites {counts}><testsuite name="core" {counts}><testcase classname="m.C" name="test_a" time="0.100000">{failure}</testcase></testsuite></testsuites>'
        )
        inventory = {
            "schema": 1,
            "modules": [{"module": "m", "test_count": 1, "test_ids": ["m.C.test_a"]}],
            "planned_tests": 1,
            "test_ids_sha256": hashlib.sha256(
                json.dumps(["m.C.test_a"], separators=(",", ":")).encode()
            ).hexdigest(),
        }
        (self.root / "test-inventory.json").write_text(json.dumps(inventory))

    def test_success_inventory_and_read_only(self):
        self.complete()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        result = diagnose(self.root)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["inventory_checked"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_missing_and_incomplete(self):
        self.assertEqual(diagnose(self.root)["status"], "missing")
        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="m.C.test_a")
        result = diagnose(self.root)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["progress"]["active_test"], "m.C.test_a")

    def test_mismatched_counts_flags_and_inventory(self):
        self.complete()
        path = self.root / "tests.json"
        for value in (
            {"successful": True, "tests_run": 2},
            {"successful": False, "tests_run": 1},
            {"successful": True, "tests_run": True},
        ):
            path.write_text(json.dumps(value))
            self.assertEqual(diagnose(self.root)["status"], "invalid")
        path.write_text('{"successful":true,"tests_run":1}')
        (self.root / "test-inventory.json").write_text(
            '{"planned_tests":1,"test_ids_sha256":"wrong"}'
        )
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_failure_and_runner_error_precedence(self):
        self.complete(False)
        self.assertEqual(diagnose(self.root)["status"], "failed")
        (self.root / "runner-error.json").write_text('{"successful":false}')
        self.assertEqual(diagnose(self.root)["issues"], ["runner_error"])
        (self.root / "runner-error.json").write_text("{}")
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_cli_exit_codes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--directory", str(self.root)]), 1)
            self.complete()
            self.assertEqual(main(["--directory", str(self.root)]), 0)
            (self.root / "tests.json").write_text("invalid")
            self.assertEqual(main(["--directory", str(self.root)]), 3)

    def test_time_validation(self):
        self.complete()
        path = self.root / "progress.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for value in (-1, True, "1", None, float("inf")):
            rows[1]["elapsed_s"] = value
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.assertRaises((ValueError, TypeError)):
                inspect_progress(path)

    def test_missing_report_and_symlink(self):
        self.complete()
        path = self.root / "tests.json"
        path.unlink()
        self.assertEqual(diagnose(self.root)["status"], "incomplete")
        path.symlink_to(self.root / "test-inventory.json")
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_failed_partial_inventory_is_diagnostic(self):
        self.complete(False)
        ids = ["m.C.test_a", "m.C.test_b"]
        (self.root / "test-inventory.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "planned_tests": 2,
                    "modules": [{"module": "m", "test_count": 2, "test_ids": ids}],
                    "test_ids_sha256": hashlib.sha256(
                        json.dumps(ids, separators=(",", ":")).encode()
                    ).hexdigest(),
                }
            )
        )
        path = self.root / "tests.json"
        report = json.loads(path.read_text())
        report["execution_inventory_matches"] = False
        report["policy"]["issues"] = ["execution_inventory_mismatch"]
        import xml.etree.ElementTree as ET

        xml_path = self.root / "junit.xml"
        tree = ET.parse(xml_path)
        root = tree.getroot()
        root.set("tests", "2")
        root.set("failures", "2")
        suite = ET.SubElement(
            root,
            "testsuite",
            name="ci-policy",
            time="0",
            tests="1",
            failures="1",
            errors="0",
            skipped="0",
        )
        case = ET.SubElement(
            suite, "testcase", classname="ci.policy", name="execution_inventory_mismatch", time="0"
        )
        ET.SubElement(case, "failure")
        tree.write(xml_path, encoding="utf-8")
        path.write_text(json.dumps(report))
        result = diagnose(self.root)
        self.assertEqual(result["status"], "failed")
        self.assertIn("execution_inventory_mismatch", result["issues"])

    def test_overview_escapes_active_test(self):
        from scripts.summarize_ci import render

        journal = ProgressJournal(self.root / "progress.jsonl")
        journal.record("suite_started")
        journal.record("case_started", test="<script>alert(1)</script>")
        text = render(
            {
                "job_status_before_summary": "failure",
                "stages": [
                    {
                        "stage": "Core tests",
                        "status": "incomplete",
                        "report": "test-results/tests.json",
                        "progress": inspect_progress(self.root / "progress.jsonl"),
                    }
                ],
            }
        )
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("started: 1; finished: 0", text)

    def test_success_cannot_hide_failure_or_unexpected_success(self):
        self.complete()
        path = self.root / "tests.json"
        original = json.loads(path.read_text())
        for field, value in (
            ("failures", [{"test": "m.C.test_a", "traceback": "failure"}]),
            ("errors", [{"test": "m.C.test_a", "traceback": "error"}]),
            ("unexpected_successes", ["m.C.test_a"]),
            ("unittest_successful", False),
        ):
            with self.subTest(field=field):
                path.write_text(json.dumps(dict(original, **{field: value})))
                self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_policy_recomputed_from_skip_and_inventory_facts(self):
        self.complete()
        path = self.root / "tests.json"
        original = json.loads(path.read_text())
        for update in (
            {"skipped": [{"test": "m.C.test_a", "reason": "skip"}]},
            {"non_skipped_test_cases": 0},
            {"execution_inventory_matches": False},
            {"policy": {"max_skips": True, "issues": []}},
            {"policy": {"max_skips": 0, "issues": ["invented"]}},
        ):
            path.write_text(json.dumps(dict(original, **update)))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_timing_identity_and_duration_validation(self):
        self.complete()
        path = self.root / "tests.json"
        original = json.loads(path.read_text())
        for timings in (
            [],
            [{"test": "other.C.test", "duration_s": 0}],
            [{"test": "m.C.test_a", "duration_s": -1}],
            [{"test": "m.C.test_a", "duration_s": True}],
        ):
            path.write_text(json.dumps(dict(original, test_timings=timings)))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_inventory_contents_cannot_reuse_old_digest(self):
        self.complete()
        path = self.root / "test-inventory.json"
        original = json.loads(path.read_text())
        for modules in (
            [],
            [{"module": "m", "test_count": 2, "test_ids": ["m.C.test_a"]}],
            [{"module": "m", "test_count": 1, "test_ids": ["other.C.test"]}],
            original["modules"] * 2,
        ):
            path.write_text(json.dumps(dict(original, modules=modules)))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_real_fixture_failure_remains_failure(self):
        from scripts.run_core_ci import run_suite

        class Fixture(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("intentional fixture failure")

            def test_never(self):
                pass

        output = self.root / "fixture"
        run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Fixture), output)
        result = diagnose(output)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["report_checked"])

    def test_real_allowed_subtest_skip_and_expected_failure(self):
        from scripts.run_core_ci import run_suite

        class Fixture(unittest.TestCase):
            def test_subtest(self):
                with self.subTest(value=1):
                    self.skipTest("optional")
                with self.subTest(value=2):
                    self.assertTrue(True)

            @unittest.expectedFailure
            def test_expected(self):
                self.fail("known issue")

        output = self.root / "allowed"
        run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Fixture), output, max_skips=1)
        self.assertEqual(diagnose(output)["status"], "passed")

    def test_missing_schema_and_malformed_outcomes_rejected(self):
        self.complete()
        path = self.root / "tests.json"
        original = json.loads(path.read_text())
        for update in (
            {"schema": True},
            {"schema": 2},
            {"errors": None},
            {"skipped": [{}]},
            {"test_timings": "invalid"},
        ):
            path.write_text(json.dumps(dict(original, **update)))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_missing_is_incomplete(self):
        self.complete()
        (self.root / "junit.xml").unlink()
        self.assertEqual(diagnose(self.root)["status"], "incomplete")
        self.assertEqual(diagnose(self.root)["issues"], ["junit_missing"])

    def test_junit_counts_and_verdict_checked(self):
        self.complete()
        path = self.root / "junit.xml"
        original = path.read_text()
        for text in (
            original.replace('tests="1"', 'tests="2"', 1),
            original.replace('failures="0"', 'failures="1"').replace(
                "</testcase>", "<failure>wrong</failure></testcase>"
            ),
        ):
            path.write_text(text)
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_bad_xml_and_entities_rejected(self):
        self.complete()
        path = self.root / "junit.xml"
        for text in (
            "<broken>",
            '<!DOCTYPE testsuites [<!ENTITY x "value">]><testsuites/>',
            "<other/>",
        ):
            path.write_text(text)
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_duplicate_outcomes_rejected(self):
        self.complete(False)
        path = self.root / "junit.xml"
        path.write_text(path.read_text().replace("</testcase>", "<error>extra</error></testcase>"))
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_symlink_and_size_rejected(self):
        self.complete()
        path = self.root / "junit.xml"
        path.unlink()
        path.symlink_to(self.root / "tests.json")
        self.assertEqual(diagnose(self.root)["status"], "invalid")
        path.unlink()
        path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_equal_count_wrong_identity_rejected(self):
        self.complete()
        path = self.root / "junit.xml"
        path.write_text(path.read_text().replace("test_a", "test_replaced"))
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_wrong_outcome_with_same_overall_failure_rejected(self):
        self.complete(False)
        path = self.root / "junit.xml"
        path.write_text(
            path.read_text()
            .replace('failures="1"', 'failures="0"')
            .replace('errors="0"', 'errors="1"')
            .replace("<failure>", "<error>")
            .replace("</failure>", "</error>")
        )
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_real_mixed_subtests_match_parent_outcome(self):
        from scripts.run_core_ci import run_suite

        class Fixture(unittest.TestCase):
            def test_mix(self):
                with self.subTest(value=1):
                    self.fail("assertion")
                with self.subTest(value=2):
                    raise RuntimeError("exception")
                with self.subTest(value=3):
                    self.skipTest("optional")

        output = self.root / "mixed"
        report = run_suite(
            unittest.defaultTestLoader.loadTestsFromTestCase(Fixture), output, max_skips=1
        )
        self.assertEqual(report["failures"][0]["parent_test"], report["errors"][0]["parent_test"])
        result = diagnose(output)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["junit_checked"])

    def test_policy_name_replacement_rejected(self):
        from scripts.run_core_ci import run_suite

        class Fixture(unittest.TestCase):
            def test_skip(self):
                self.skipTest("unavailable")

        output = self.root / "policy"
        run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Fixture), output)
        path = output / "junit.xml"
        path.write_text(path.read_text().replace("skip_budget_exceeded", "invented_policy"))
        self.assertEqual(diagnose(output)["status"], "invalid")

    def test_junit_invalid_time_formats_rejected(self):
        self.complete()
        path = self.root / "junit.xml"
        original = path.read_text()
        for value in ("-1", "NaN", "Infinity", "1e-1", "0.1000001", ""):
            path.write_text(original.replace('time="0.100000"', f'time="{value}"', 1))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_each_time_level_checked(self):
        import xml.etree.ElementTree as ET

        self.complete()
        path = self.root / "junit.xml"
        original = path.read_bytes()
        for selector in (".", "./testsuite", "./testsuite/testcase"):
            root = ET.fromstring(original)
            root.find(selector).set("time", "0.200000")
            path.write_bytes(ET.tostring(root))
            self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_rounds_case_time_to_writer_precision(self):
        self.complete()
        path = self.root / "tests.json"
        report = json.loads(path.read_text())
        report["test_timings"][0]["duration_s"] = 0.1000004
        path.write_text(json.dumps(report))
        self.assertEqual(diagnose(self.root)["status"], "passed")
        report["test_timings"][0]["duration_s"] = 0.1000006
        path.write_text(json.dumps(report))
        self.assertEqual(diagnose(self.root)["status"], "invalid")

    def test_junit_missing_time_rejected(self):
        self.complete()
        path = self.root / "junit.xml"
        path.write_text(path.read_text().replace(' time="0.100000"', "", 1))
        self.assertEqual(diagnose(self.root)["status"], "invalid")
