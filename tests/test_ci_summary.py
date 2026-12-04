import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_pipeline_contract import STAGES
from scripts.summarize_ci import REPORTS, collect, render


class SummaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def populate(self):
        for _, relative, keys in REPORTS:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            value = True
            for key in reversed(keys):
                value = {key: value}
            if keys[0] == "result":
                value["ok"] = True
            path.write_text(json.dumps(value))

    def test_missing_is_not_success(self):
        result = collect(self.root, "failure")
        self.assertFalse(result["all_reports_passed"])
        self.assertTrue(all(r["status"] == "missing" for r in result["stages"]))
        self.assertIn("**failure**", render(result))

    def test_reports_do_not_override_failed_job(self):
        self.populate()
        result = collect(self.root, "failure")
        self.assertTrue(result["all_reports_passed"])
        self.assertEqual(result["job_status_before_summary"], "failure")

    def test_runner_error_overrides_success(self):
        self.populate()
        (self.root / "test-results/runner-error.json").write_text("{}")
        self.assertEqual(collect(self.root)["stages"][1]["status"], "failed")

    def test_bad_flag_duplicate_json_and_false_result(self):
        self.populate()
        path = self.root / "test-results/tests.json"
        for raw in ('{"successful":"true"}', '{"successful":true,"successful":true}', "{}"):
            path.write_text(raw)
            self.assertEqual(collect(self.root)["stages"][1]["status"], "invalid")
        path.write_text('{"successful":false}')
        self.assertEqual(collect(self.root)["stages"][1]["status"], "failed")

    def test_environment_mismatch_details(self):
        (self.root / "environment.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "python_supported": False,
                    "tools": [
                        {"name": "wheel", "expected": "1", "installed": "2", "status": "mismatch"}
                    ],
                }
            )
        )
        result = collect(self.root, "failure")
        text = render(result)
        self.assertIn("wheel: expected=1, installed=2", text)
        self.assertIn("Python version is below", text)
        self.assertEqual(result["stages"][0]["evidence"], "environment.json")

    def test_failure_ids_are_bounded_and_escaped(self):
        self.populate()
        path = self.root / "test-results/tests.json"
        path.write_text(
            json.dumps(
                {
                    "successful": False,
                    "failures": [{"test": "<script>" + "x" * 600} for _ in range(20)],
                }
            )
        )
        result = collect(self.root, "failure")
        details = result["stages"][1]["details"]
        self.assertEqual(len(details), 6)
        self.assertTrue(all(len(d["text"]) <= 500 and d["truncated"] for d in details))
        text = render(result)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("[truncated]", text)

    def test_runner_error_replaces_test_details(self):
        self.populate()
        (self.root / "test-results/runner-error.json").write_text(
            json.dumps(
                {
                    "phase": "load",
                    "cause_type": "ValueError",
                    "traceback": "Traceback\nValueError: missing module",
                }
            )
        )
        row = collect(self.root)["stages"][1]
        self.assertEqual(row["evidence"], "test-results/runner-error.json")
        self.assertIn(
            {"kind": "traceback_tail", "text": "ValueError: missing module", "truncated": False},
            row["details"],
        )

    def test_invalid_runner_details_do_not_break_summary(self):
        self.populate()
        (self.root / "test-results/runner-error.json").write_text("broken")
        row = collect(self.root)["stages"][1]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["details"], [])
        self.assertIn("unreadable", row["reason"])

    def test_diagnostic_issues_and_malformed_optional_fields(self):
        self.populate()
        path = self.root / "core-diagnostics.json"
        path.write_text(
            json.dumps(
                {
                    "passed": False,
                    "issues": ["artifact_inconsistent_or_invalid", {}],
                    "detail": "count disagrees",
                }
            )
        )
        row = next(
            r for r in collect(self.root)["stages"] if r["stage"] == "Core artifact consistency"
        )
        self.assertEqual(len(row["details"]), 2)
        path.write_text(json.dumps({"passed": False, "issues": {}, "detail": 123}))
        row = next(
            r for r in collect(self.root)["stages"] if r["stage"] == "Core artifact consistency"
        )
        self.assertEqual(row["details"], [])
        self.assertEqual(row["status"], "failed")

    def test_passing_reports_have_no_failure_section(self):
        self.populate()
        result = collect(self.root, "success")
        self.assertNotIn("Failure inspection", render(result))
        self.assertNotIn("Missing reports:", render(result))

    def test_cli_saves_same_markdown_as_stdout(self):
        import contextlib
        import io
        from unittest.mock import patch

        from scripts.summarize_ci import main

        self.populate()
        stream = io.StringIO()
        with (
            patch("sys.argv", ["summarize_ci", "--directory", str(self.root)]),
            contextlib.redirect_stdout(stream),
        ):
            main()
        self.assertEqual((self.root / "overview.md").read_text(), stream.getvalue())
        self.assertTrue((self.root / "overview.json").exists())

    def test_pipeline_failure_visible_when_json_reports_pass(self):
        self.populate()
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "stages": [{"name": "lint", "exit_code": 1}],
                    "failure": {"type": "RuntimeError", "message": "lint failed"},
                }
            )
        )
        report = collect(self.root, "failure")
        self.assertTrue(report["all_reports_passed"])
        self.assertEqual(report["pipeline"]["stage"], "lint")
        self.assertIn("lint failed", render(report))

    def test_pipeline_timeout_and_diagnostic_error_are_separate(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "stages": [{"name": "tests", "timed_out": True}],
                    "failure": {"type": "TimeoutExpired", "message": "test timeout"},
                    "diagnostic_failure": {"type": "RuntimeError", "message": "diagnostic failed"},
                }
            )
        )
        report = collect(self.root)
        self.assertEqual(report["pipeline"]["stage"], "tests")
        self.assertEqual(len(report["pipeline"]["details"]), 2)

    def test_pipeline_invalid_snapshot_does_not_break_overview(self):
        path = self.root / "pipeline-before-summary.json"
        for raw in ("broken", "{}", '{"passed":true,"stages":[null]}'):
            path.write_text(raw)
            self.assertEqual(collect(self.root)["pipeline"]["status"], "invalid")
            self.assertIn("Snapshot status: invalid", render(collect(self.root)))

    def test_pipeline_detail_escaped_and_bounded(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "stages": [],
                    "failure": {"type": "Error", "message": "<script>" + "x" * 1000},
                }
            )
        )
        report = collect(self.root)
        self.assertEqual(len(report["pipeline"]["details"][0]["text"]), 500)
        self.assertNotIn("<script>", render(report))
        self.assertIn("&lt;script&gt;", render(report))

    def test_execution_table_includes_non_json_stages(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "stages": [
                        {"name": "environment", "exit_code": 0},
                        {"name": "lint", "exit_code": 1},
                    ],
                }
            )
        )
        report = collect(self.root)
        self.assertIn("| lint | failed | `lint.log` |", render(report))
        core = next(row for row in report["stages"] if row["stage"] == "Core tests")
        self.assertEqual(core["execution"], "not_recorded")
        self.assertEqual(core["status"], "missing")

    def test_missing_report_after_successful_execution_is_explicit(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "stages": [{"name": name, "started": True, "exit_code": 0} for name in STAGES],
                }
            )
        )
        row = collect(self.root)["stages"][1]
        self.assertEqual(row["execution"], "passed")
        self.assertEqual(row["status"], "missing")
        self.assertFalse(collect(self.root)["all_reports_passed"])

    def test_execution_state_and_log_path_are_derived(self):
        from scripts.summarize_ci import execution_rows

        rows = execution_rows(
            [
                {"name": "tests", "timed_out": True, "log": "../../secret"},
                {"name": "core-diagnostics", "started": False, "budget_exhausted": True},
            ]
        )
        self.assertEqual(rows[0]["state"], "timed_out")
        self.assertEqual(rows[0]["log"], "tests.log")
        self.assertEqual(rows[1]["state"], "not_started")

    def test_duplicate_unknown_and_invalid_exit_rejected(self):
        from scripts.summarize_ci import execution_rows

        for rows in (
            [{"name": "tests"}] * 2,
            [{"name": "../secret"}],
            [{"name": "lint", "exit_code": True}],
        ):
            with self.assertRaises(ValueError):
                execution_rows(rows)

    def test_no_snapshot_keeps_execution_unknown(self):
        self.populate()
        result = collect(self.root)
        self.assertIsNone(result["pipeline"])
        self.assertTrue(all("execution" not in row for row in result["stages"]))

    def test_conflicting_stage_outcomes_rejected(self):
        from scripts.summarize_ci import execution_rows

        for fields in (
            {"started": False, "exit_code": 0},
            {"started": False, "timed_out": True},
            {"started": True, "budget_exhausted": True},
            {"timed_out": True, "exit_code": 1},
            {"timed_out": True, "interrupted": True},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                execution_rows([dict(name="tests", **fields)])

    def test_stage_flags_and_times_are_typed(self):
        from scripts.summarize_ci import execution_rows

        for fields in (
            {"started": 1},
            {"timed_out": "false"},
            {"duration_s": -1},
            {"duration_s": True},
            {"timeout_s": float("inf")},
            {"remaining_total_s": "1"},
            {"started": True, "timeout_s": 0},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                execution_rows([dict(name="tests", **fields)])

    def test_success_snapshot_cannot_hide_failure(self):
        path = self.root / "pipeline-before-summary.json"
        for fields in (
            {"stages": []},
            {"stages": [{"name": "tests", "exit_code": 1}]},
            {"stages": [{"name": "tests", "exit_code": 0}], "cancelled": True},
            {
                "stages": [{"name": "tests", "exit_code": 0}],
                "failure": {"type": "Error", "message": "failed"},
            },
        ):
            path.write_text(json.dumps(dict(passed=True, **fields)))
            self.assertEqual(collect(self.root)["pipeline"]["status"], "invalid")
            self.assertIn("validation_error", render(collect(self.root)))

    def test_cancelled_snapshot_is_distinct(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps(
                {
                    "passed": False,
                    "cancelled": True,
                    "stages": [{"name": "tests", "started": True, "interrupted": True}],
                }
            )
        )
        self.assertEqual(collect(self.root)["pipeline"]["status"], "cancelled")

    def test_valid_prelaunch_exhaustion_and_finalizer_budget(self):
        from scripts.summarize_ci import execution_rows

        rows = execution_rows(
            [
                {"name": "tests", "started": False, "budget_exhausted": True, "timeout_s": 0},
                {
                    "name": "core-diagnostics",
                    "started": True,
                    "exit_code": 0,
                    "remaining_total_s": 0,
                    "timeout_s": 2,
                },
            ]
        )
        self.assertEqual([r["state"] for r in rows], ["not_started", "passed"])

    def test_success_contract_requires_all_stages_in_order(self):
        from embodied_agent.ci_pipeline_contract import validate_success

        valid = [{"name": name, "started": True, "exit_code": 0} for name in STAGES]
        validate_success(valid)
        for rows in (valid[:-1], valid[1:], list(reversed(valid)), valid + [valid[0]]):
            with self.assertRaises(ValueError):
                validate_success(rows)

    def test_success_contract_rejects_unstarted_and_nonzero(self):
        from embodied_agent.ci_pipeline_contract import validate_success

        for update in (
            {"started": False},
            {"exit_code": True},
            {"exit_code": 1},
            {"skipped": "reason"},
            {"timed_out": True},
        ):
            rows = [{"name": name, "started": True, "exit_code": 0} for name in STAGES]
            rows[0].update(update)
            with self.assertRaises(ValueError):
                validate_success(rows)

    def test_snapshot_incomplete_success_is_invalid_but_failure_is_allowed(self):
        path = self.root / "pipeline-before-summary.json"
        rows = [{"name": "environment", "started": True, "exit_code": 0}]
        path.write_text(json.dumps({"passed": True, "stages": rows}))
        self.assertEqual(collect(self.root)["pipeline"]["status"], "invalid")
        path.write_text(json.dumps({"passed": False, "stages": rows}))
        self.assertEqual(collect(self.root)["pipeline"]["status"], "failed")

    def test_unknown_stage_contract_rejected(self):
        (self.root / "pipeline-before-summary.json").write_text(
            json.dumps({"passed": False, "stage_contract": "future-v2", "stages": []})
        )
        self.assertEqual(collect(self.root)["pipeline"]["status"], "invalid")
