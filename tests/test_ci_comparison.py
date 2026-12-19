import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.ci_comparison import compare


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.before = self.root / "before.json"
        self.after = self.root / "after.json"

    def write(self, path, times, failures=()):
        path.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "tests_run": len(times),
                    "test_timings": [{"test": k, "duration_s": v} for k, v in times.items()],
                    "successful": not failures,
                    "unittest_successful": not failures,
                    "execution_inventory_matches": None,
                    "non_skipped_test_cases": len(times),
                    "policy": {"max_skips": 0, "issues": []},
                    "failures": [{"test": t, "traceback": "fixture"} for t in failures],
                    "errors": [],
                    "skipped": [],
                    "expected_failures": [],
                    "unexpected_successes": [],
                }
            )
        )

    def test_added_removed_and_outcome_changes(self):
        self.write(self.before, {"a": 1, "old": 1})
        self.write(self.after, {"a": 1, "new": 1}, failures=["a"])
        result = compare(self.before, self.after)
        self.assertEqual(result["added"], ["new"])
        self.assertEqual(result["removed"], ["old"])
        self.assertEqual(
            result["outcome_changes"], [{"test": "a", "before": "passed", "after": "failure"}]
        )
        self.assertFalse(result["current_successful"])

    def test_both_timing_thresholds_required(self):
        self.write(self.before, {"a": 1, "b": 0.001, "c": 1})
        self.write(self.after, {"a": 2, "b": 0.004, "c": 1.2})
        self.assertEqual(
            [r["test"] for r in compare(self.before, self.after)["slower_tests"]], ["a"]
        )

    def test_zero_baseline_is_json_serializable(self):
        self.write(self.before, {"a": 0})
        self.write(self.after, {"a": 0.1})
        result = compare(self.before, self.after)
        self.assertIsNone(result["slower_tests"][0]["ratio"])
        json.dumps(result, allow_nan=False)

    def test_read_only_hashes_and_self_comparison(self):
        self.write(self.before, {"a": 1})
        raw = self.before.read_bytes()
        result = compare(self.before, self.before)
        self.assertEqual(result["baseline_sha256"], result["current_sha256"])
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(raw, self.before.read_bytes())

    def test_invalid_thresholds_and_report_rejected(self):
        self.write(self.before, {"a": 1})
        for value in (True, 0, -1, float("inf")):
            with self.assertRaises(ValueError):
                compare(self.before, self.before, min_increase_s=value)
        self.after.write_text("{}")
        with self.assertRaises(ValueError):
            compare(self.before, self.after)

    def baselines(self, times=(1, 1.1, 20), failures=()):
        paths = []
        for index, duration in enumerate(times):
            path = self.root / f"baseline-{index}.json"
            self.write(path, {"a": duration}, failures=["a"] if index in failures else [])
            paths.append(path)
        return paths

    def test_multi_baseline_median_resists_one_slow_run(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines()
        self.write(self.after, {"a": 3})
        result = compare_many(paths, self.after)
        self.assertEqual(result["slower_tests"][0]["baseline_median_s"], 1.1)
        self.assertEqual(result["slower_tests"][0]["baseline_max_s"], 20)

    def test_unstable_outcome_not_reported_as_new_regression(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[1])
        self.write(self.after, {"a": 30}, failures=["a"])
        result = compare_many(paths, self.after)
        self.assertEqual(result["outcome_changes"], [])
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(result["unstable_baseline_outcomes"][0]["test"], "a")

    def test_duplicate_current_and_insufficient_baselines_rejected(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines()
        self.write(self.after, {"a": 3})
        for values, current in (
            (paths[:2], self.after),
            ([paths[0]] * 3, self.after),
            (paths, paths[0]),
        ):
            with self.assertRaises(ValueError):
                compare_many(values, current)

    def test_membership_variation_separated_from_added_removed(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines()
        self.write(paths[1], {"a": 2, "occasional": 1})
        self.write(self.after, {"a": 3, "new": 1})
        result = compare_many(paths, self.after)
        self.assertEqual(result["baseline_membership_changes"], ["occasional"])
        self.assertEqual(result["added"], ["new"])
        self.assertEqual(result["removed"], [])

    def test_markdown_failure_is_distinct_from_completed_comparison(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"a": 1})
        self.write(self.after, {"a": 2}, failures=["a"])
        text = render_comparison(compare(self.before, self.after))
        self.assertIn("Current test result: **FAIL**", text)
        self.assertIn("passed → failure", text)
        self.assertIn("Current SHA-256:", text)

    def test_markdown_excerpts_are_bounded_and_escaped(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"a": 1})
        self.write(self.after, {"a": 1, **{f"<script>|{i}" + "x" * 400: 1 for i in range(25)}})
        text = render_comparison(compare(self.before, self.after))
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;&#124;", text)
        self.assertIn("first 20 of 25", text)
        self.assertNotIn("x" * 400, text)

    def test_saved_reports_match_and_existing_directory_is_preserved(self):
        from embodied_agent.ci_comparison import render_comparison, save_comparison

        self.write(self.before, {"a": 1})
        result = compare(self.before, self.before)
        output = self.root / "export"
        save_comparison(output, result)
        self.assertEqual(json.loads((output / "comparison.json").read_text()), result)
        self.assertEqual((output / "comparison.md").read_text(), render_comparison(result))
        with self.assertRaises(FileExistsError):
            save_comparison(output, result)
        self.assertEqual(json.loads((output / "comparison.json").read_text()), result)

    def test_cli_invalid_input_does_not_create_export(self):
        import contextlib
        import io

        from embodied_agent.ci_comparison import main

        output = self.root / "export"
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(
                [
                    "--baseline",
                    str(self.before),
                    "--current",
                    str(self.after),
                    "--output",
                    str(output),
                ]
            )
        self.assertEqual(code, 3)
        self.assertFalse(output.exists())

    def test_single_failure_growth_is_excluded_from_timing(self):
        self.write(self.before, {"a": 1})
        self.write(self.after, {"a": 20}, failures=["a"])
        result = compare(self.before, self.after)
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(result["timing_eligible_count"], 0)
        self.assertEqual(result["timing_exclusions"][0]["reason"], "nonpassing_outcome")
        self.assertEqual(len(result["outcome_changes"]), 1)

    def test_recovery_and_stable_failure_are_not_timing_comparisons(self):
        self.write(self.before, {"a": 1}, failures=["a"])
        for failures in ([], ["a"]):
            self.write(self.after, {"a": 20}, failures=failures)
            self.assertEqual(compare(self.before, self.after)["slower_tests"], [])

    def test_multibaseline_current_failure_excluded_with_reason(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=(1, 1.1, 1.2))
        self.write(self.after, {"a": 30}, failures=["a"])
        result = compare_many(paths, self.after)
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(result["timing_exclusions"][0]["reason"], "nonpassing_outcome")
        self.assertIn("Excluded from timing comparison", render_comparison(result))

    def test_membership_and_unstable_exclusion_reasons(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[1])
        self.write(self.after, {"a": 30, "new": 1})
        reasons = {
            row["test"]: row["reason"]
            for row in compare_many(paths, self.after)["timing_exclusions"]
        }
        self.assertEqual(
            reasons, {"a": "unstable_baseline_outcomes", "new": "not_present_in_all_runs"}
        )

    def test_module_detects_distributed_growth_with_matched_membership(self):
        from embodied_agent.ci_comparison import render_comparison

        ids = ["pkg.unit.C.a", "pkg.unit.D.b"]
        self.write(self.before, dict.fromkeys(ids, 0.02))
        self.write(self.after, {**dict.fromkeys(ids, 0.05), "pkg.unit.C.new": 100})
        result = compare(self.before, self.after)
        self.assertEqual(result["slower_tests"], [])
        self.assertEqual(
            result["module_timings"],
            [
                {
                    "module": "pkg.unit",
                    "eligible_tests": 2,
                    "reference_baselines": [1],
                    "baseline_min_s": 0.04,
                    "baseline_max_s": 0.04,
                    "at_least_as_slow_baselines": [],
                    "contributors": [
                        {"test": i, "reference_s": 0.02, "current_s": 0.05, "change_s": 0.03}
                        for i in ids
                    ],
                    "baseline_median_s": 0.04,
                    "current_s": 0.1,
                    "change_s": 0.06,
                    "flagged": True,
                }
            ],
        )
        self.assertIn("Slower modules", render_comparison(result))

    def test_module_uses_median_of_run_totals(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines()
        for path, times in zip(paths, [(1, 10), (10, 1), (1, 1)], strict=True):
            self.write(path, dict(zip(["m.C.a", "m.C.b"], times, strict=True)))
        self.write(self.after, {"m.C.a": 4, "m.C.b": 5})
        row = compare_many(paths, self.after)["module_timings"][0]
        self.assertEqual(row["baseline_median_s"], 11)
        self.assertFalse(row["flagged"])

    def test_even_baseline_attribution_reconciles_with_offsetting_speedup(self):
        from embodied_agent.ci_comparison import module_timings

        ids = ["m.C.slower", "m.C.faster"]
        baselines = [
            dict(zip(ids, pair, strict=True)) for pair in [(100, 100), (1, 9), (8, 12), (1, 1)]
        ]
        row = module_timings(ids, baselines, dict(zip(ids, [40, 1], strict=True)), 0.05, 2)[0]
        self.assertEqual(row["reference_baselines"], [2, 3])
        self.assertEqual([r["change_s"] for r in row["contributors"]], [35.5, -9.5])
        self.assertEqual(sum(r["change_s"] for r in row["contributors"]), row["change_s"])

    def test_tied_module_totals_select_reference_by_input_order(self):
        from embodied_agent.ci_comparison import module_timings

        ids = ["m.C.a", "m.C.b"]
        baselines = [dict(zip(ids, pair, strict=True)) for pair in [(1, 9), (7, 3), (5, 5)]]
        row = module_timings(ids, baselines, dict(zip(ids, [10, 10], strict=True)), 0.05, 2)[0]
        self.assertEqual(row["reference_baselines"], [2])
        self.assertEqual([r["test"] for r in row["contributors"]], [ids[1], ids[0]])

    def test_flagged_module_can_be_within_observed_range(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=(9, 1, 2))
        self.write(self.after, {"a": 5})
        result = compare_many(paths, self.after)
        row = result["module_timings"][0]
        self.assertTrue(row["flagged"])
        self.assertEqual((row["baseline_min_s"], row["baseline_max_s"]), (1, 9))
        self.assertEqual(row["at_least_as_slow_baselines"], [1])
        self.assertIn("as slow or slower (1): 1", render_comparison(result))

    def test_module_range_uses_paired_totals_and_includes_ties(self):
        from embodied_agent.ci_comparison import module_timings

        ids = ["m.C.a", "m.C.b"]
        baselines = [
            dict(zip(ids, times, strict=True)) for times in [(0.1, 0.2), (0.2, 0.1), (0.1, 0.1)]
        ]
        current = dict(zip(ids, [0.3, 0], strict=True))
        row = module_timings(ids, baselines, current, 0.05, 2)[0]
        self.assertEqual(row["baseline_max_s"], 0.3)
        self.assertEqual(row["at_least_as_slow_baselines"], [1, 2])
        current[ids[0]] = 0.31
        self.assertEqual(
            module_timings(ids, baselines, current, 0.05, 2)[0]["at_least_as_slow_baselines"], []
        )

    def test_coverage_includes_modules_without_any_comparable_tests(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"pkg.m.C.ok": 1, "pkg.m.C.fail": 1, "old.C.only": 2})
        self.write(
            self.after,
            {"pkg.m.C.ok": 2, "pkg.m.C.fail": 3, "new.C.only": 4},
            failures=["pkg.m.C.fail"],
        )
        result = compare(self.before, self.after)
        rows = {row["module"]: row for row in result["module_coverage"]}
        self.assertEqual(rows["pkg.m"]["eligible"], 1)
        self.assertEqual(rows["pkg.m"]["reasons"], {"nonpassing_outcome": 1})
        for name in ("old", "new"):
            self.assertEqual(rows[name]["eligible"], 0)
            self.assertEqual(rows[name]["reasons"], {"not_present_in_all_runs": 1})
        self.assertIn("1 of 4 observed identities", render_comparison(result))

    def test_multibaseline_coverage_partitions_each_identity_once(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[1])
        self.write(self.after, {"a": 30, "new": 2})
        result = compare_many(paths, self.after)
        self.assertEqual(
            result["module_coverage"],
            [
                {
                    "module": "(unclassified)",
                    "eligible": 0,
                    "excluded": 2,
                    "reasons": {"unstable_baseline_outcomes": 1, "not_present_in_all_runs": 1},
                }
            ],
        )
        self.assertFalse(result["module_timings"])

    def test_membership_gap_and_reappearance_in_input_order(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        for i, path in enumerate(paths):
            times = {"always": i + 1}
            if i != 1:
                times["sometimes"] = 1
            self.write(path, times)
        self.write(self.after, {"always": 4, "new": 1})
        result = compare_many(paths, self.after)
        pairs = result["membership_transitions"]
        self.assertEqual(
            [(p["appeared"], p["disappeared"]) for p in pairs],
            [([], ["sometimes"]), (["sometimes"], []), (["new"], ["sometimes"])],
        )
        self.assertEqual(pairs[-1]["to_run"], "current")
        self.assertIn("| B1, B3 | absent |", render_comparison(result))
        self.assertNotIn("sometimes", result["removed"])

    def test_failed_but_present_is_not_a_membership_change(self):
        self.write(self.before, {"a": 1})
        self.write(self.after, {"a": 2}, failures=["a"])
        (pair,) = compare(self.before, self.after)["membership_transitions"]
        self.assertEqual((pair["appeared"], pair["disappeared"]), ([], []))

    def test_outcome_history_preserves_failure_recovery_and_recurrence(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(failures=[1])
        self.write(self.after, {"a": 30}, failures=["a"])
        result = compare_many(paths, self.after)
        self.assertEqual(result["outcome_changes"], [])
        changes = [pair["outcome_changes"] for pair in result["membership_transitions"]]
        self.assertEqual(
            [(r[0]["before"], r[0]["after"]) for r in changes],
            [("passed", "failure"), ("failure", "passed"), ("passed", "failure")],
        )
        self.assertIn("Showing 3 of 3 changes", render_comparison(result))

    def test_scope_gap_does_not_create_outcome_transition(self):
        from embodied_agent.ci_comparison import membership_transitions

        runs = [{"case": "failure"}, {}, {"case": "passed"}, {"case": "skipped"}]
        pairs = membership_transitions(runs)
        self.assertEqual(
            [p["outcome_changes"] for p in pairs],
            [[], [], [{"test": "case", "before": "passed", "after": "skipped"}]],
        )

    def test_history_preview_is_bounded_across_runs(self):
        from embodied_agent.ci_comparison import render_comparison

        ids = {f"m.C.t{i}": 1 for i in range(23)}
        self.write(self.before, ids)
        self.write(self.after, ids, failures=list(ids))
        result = compare(self.before, self.after)
        self.assertEqual(len(result["membership_transitions"][0]["outcome_changes"]), 23)
        self.assertIn("Showing 20 of 23 changes", render_comparison(result))

    def test_repeated_failure_detects_trace_change_without_outcome_change(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"a": 1}, failures=["a"])
        data = json.loads(self.before.read_text())
        data["failures"][0]["traceback"] = "different assertion"
        self.after.write_text(json.dumps(data))
        result = compare(self.before, self.after)
        (pair,) = result["membership_transitions"]
        self.assertEqual(pair["outcome_changes"], [])
        self.assertEqual(pair["recurring_failure_count"], 1)
        (change,) = pair["failure_evidence_changes"]
        self.assertEqual(change["test"], "a")
        self.assertNotEqual(change["before"]["sha256"], change["after"]["sha256"])
        self.assertIn("Repeated failures", render_comparison(result))
        self.assertNotIn("different assertion", json.dumps(result))

    def test_failure_fingerprint_ignores_order_but_preserves_duplicate_events(self):
        from embodied_agent.ci_comparison import failure_evidence

        rows = [
            {"parent_test": "parent", "test": test, "traceback": "assertion"}
            for test in ("sub1", "sub2")
        ]

        def evidence(entries):
            return failure_evidence({"failures": entries, "errors": []})["parent"]

        self.assertEqual(evidence(rows), evidence(rows[::-1]))
        self.assertNotEqual(evidence(rows), evidence(rows + rows[:1]))

    def test_failure_gap_is_not_a_repeated_failure(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[0, 2])
        self.write(self.after, {"a": 32}, failures=["a"])
        pairs = compare_many(paths, self.after)["membership_transitions"]
        self.assertEqual([p["recurring_failure_count"] for p in pairs], [0, 0, 1])
        self.assertTrue(all(not p["failure_evidence_changes"] for p in pairs))

    def test_subtest_delta_preserves_multiplicity_and_category(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"p": 1}, failures=["p"])
        base = json.loads(self.before.read_text())
        event = {"parent_test": "p", "test": "case<x>", "traceback": "private stack"}
        base["failures"] = [event] * 3
        self.before.write_text(json.dumps(base))
        base["failures"] = [event]
        base["errors"] = [event]
        self.after.write_text(json.dumps(base))
        report = compare(self.before, self.after)
        (change,) = report["membership_transitions"][0]["failure_evidence_changes"]
        (removed,) = change["removed_events"]
        (added,) = change["added_events"]
        self.assertEqual((removed["category"], removed["count"]), ("failures", 2))
        self.assertEqual((added["category"], added["count"]), ("errors", 1))
        self.assertEqual(added["traceback_sha256"], removed["traceback_sha256"])
        self.assertIn("case&lt;x&gt;", render_comparison(report))
        self.assertNotIn("private stack", json.dumps(report))

    def test_current_failure_streak_tracks_window_and_evidence_changes(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(failures=[0, 1, 2])
        self.write(self.after, {"a": 4}, failures=["a"])
        report = json.loads(paths[1].read_text())
        report["failures"][0]["traceback"] = "different"
        paths[1].write_text(json.dumps(report))
        result = compare_many(paths, self.after)
        (streak,) = result["current_failure_streaks"]
        self.assertEqual(
            (streak["first_run"], streak["observed_runs"], streak["evidence_changes"]), ("B1", 4, 2)
        )
        self.assertIsNone(streak["preceding_outcome"])
        self.assertIn("before input window", render_comparison(result))

    def test_current_failure_streak_resets_on_pass_and_absence(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[0, 2])
        self.write(self.after, {"a": 4, "new": 1}, failures=["a", "new"])
        result = compare_many(paths, self.after)
        self.assertEqual(
            [
                (r["test"], r["first_run"], r["observed_runs"], r["preceding_outcome"])
                for r in result["current_failure_streaks"]
            ],
            [("a", "B3", 2, "passed"), ("new", "current", 1, "absent")],
        )
        self.write(self.after, {"a": 5})
        self.assertEqual(compare(paths[-1], self.after)["current_failure_streaks"], [])

    def test_recovery_uses_last_failure_evidence_and_resets_after_pass(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(failures=[1, 2])
        prior = json.loads(paths[2].read_text())
        prior["errors"] = prior["failures"]
        prior["failures"] = []
        paths[2].write_text(json.dumps(prior))
        self.write(self.after, {"a": 4})
        report = compare_many(paths, self.after)
        (row,) = report["current_recoveries"]
        self.assertEqual(
            (row["first_run"], row["last_failed_run"], row["observed_runs"]), ("B2", "B3", 2)
        )
        self.assertEqual(
            (row["last_failed_outcome"], row["evidence_changes"], row["preceding_outcome"]),
            ("error", 1, "passed"),
        )
        self.assertEqual(
            row["last_evidence"],
            report["membership_transitions"][1]["failure_evidence_changes"][0]["after"],
        )
        self.assertIn("Recovered in current run", render_comparison(report))

    def test_disappearing_or_skipped_failure_is_not_a_recovery(self):
        self.write(self.before, {"gone": 1, "skip": 1, "ok": 1}, failures=["gone", "skip", "ok"])
        self.write(self.after, {"skip": 2, "ok": 2})
        data = json.loads(self.after.read_text())
        data.update(
            skipped=[{"test": "skip", "reason": "unavailable"}],
            non_skipped_test_cases=1,
            policy={"max_skips": 1, "issues": []},
        )
        self.after.write_text(json.dumps(data))
        (row,) = compare(self.before, self.after)["current_recoveries"]
        self.assertEqual((row["test"], row["first_run"], row["observed_runs"]), ("ok", "B1", 1))
        self.assertIsNone(row["preceding_outcome"])

    def test_relapse_after_two_passes_distinguishes_changed_evidence(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(failures=[0])
        self.write(self.after, {"a": 30}, failures=["a"])
        for changed in (False, True):
            if changed:
                data = json.loads(self.after.read_text())
                data["failures"][0]["traceback"] = "new message"
                self.after.write_text(json.dumps(data))
            report = compare_many(paths, self.after)
            (row,) = report["current_relapses"]
            self.assertEqual((row["previous_failure_run"], row["passing_runs"]), ("B1", 2))
            self.assertEqual(row["same_evidence"], not changed)
            self.assertIn("Failed again after passing", render_comparison(report))

    def test_relapse_requires_unbroken_observed_passes(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines(failures=[0])
        self.write(self.after, {"a": 30}, failures=["a"])
        for times, failures in (({"other": 5}, []), ({"a": 5}, ["a"])):
            self.write(paths[-1], times, failures)
            self.assertEqual(compare_many(paths, self.after)["current_relapses"], [])
        self.write(paths[1], {"other": 6})
        self.write(paths[-1], {"a": 5})
        self.assertEqual(compare_many(paths, self.after)["current_relapses"], [])

    def test_relapse_compares_to_nearest_prior_failure_with_duplicate_subtests(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(failures=[0, 1])
        old = json.loads(paths[1].read_text())
        event = {"parent_test": "a", "test": "sub<x>", "traceback": "original text"}
        old["failures"] = [event] * 3
        paths[1].write_text(json.dumps(old))
        new = dict(old, failures=[event], errors=[dict(event, traceback="changed text")])
        self.after.write_text(json.dumps(new))
        result = compare_many(paths, self.after)
        (relapse,) = result["current_relapses"]
        self.assertEqual(relapse["previous_failure_run"], "B2")
        (added,) = relapse["added_events"]
        (removed,) = relapse["removed_events"]
        self.assertEqual(
            (added["category"], added["count"], removed["category"], removed["count"]),
            ("errors", 1, "failures", 2),
        )
        self.assertNotEqual(added["traceback_sha256"], removed["traceback_sha256"])
        self.assertIn("Removed ×2 failures <code>sub&lt;x&gt;</code>", render_comparison(result))
        self.assertNotIn("changed text", json.dumps(result))

    def test_skip_reason_change_with_both_reports_passing(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"parent": 1})
        data = json.loads(self.before.read_text())
        data["policy"]["max_skips"] = 3
        old = {"parent_test": "parent", "test": "parent (item=1)", "reason": "old reason"}
        new = dict(old, reason="<new>")
        data["skipped"] = [old, old, new]
        self.before.write_text(json.dumps(data))
        data["skipped"] = [new, new, old]
        self.after.write_text(json.dumps(data))
        report = compare(self.before, self.after)
        self.assertTrue(report["current_successful"] and report["baseline_successful"])
        (pair,) = report["membership_transitions"]
        self.assertEqual(pair["outcome_changes"], [])
        self.assertEqual(
            pair["skip_changes"], {"added": [dict(new, count=1)], "removed": [dict(old, count=1)]}
        )
        self.assertIn("&lt;new&gt;", render_comparison(report))

    def test_skip_history_follows_input_order_and_handles_legacy_ids(self):
        from embodied_agent.ci_comparison import compare_many

        paths = self.baselines()
        data = json.loads(paths[1].read_text())
        data.update(
            skipped=[{"test": "a", "reason": "optional dependency"}],
            policy={"max_skips": 1, "issues": []},
        )
        paths[1].write_text(json.dumps(data))
        self.write(self.after, {"a": 30})
        changes = [
            row["skip_changes"] for row in compare_many(paths, self.after)["membership_transitions"]
        ]
        self.assertEqual(changes[0]["added"][0]["parent_test"], "a")
        self.assertEqual(changes[0]["added"], changes[1]["removed"])
        self.assertEqual(changes[2], {"added": [], "removed": []})

    def test_skip_streak_counts_reason_changes_but_not_multiplicity(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 4})
        for path, reasons in zip(
            [*paths, self.after], [["x"], ["x", "x"], ["x", "y"], ["y"]], strict=True
        ):
            data = json.loads(path.read_text())
            data.update(
                skipped=[
                    {"parent_test": "a", "test": "a (case=1)", "reason": reason}
                    for reason in reasons
                ],
                policy={"max_skips": 2, "issues": []},
            )
            path.write_text(json.dumps(data))
        result = compare_many(paths, self.after)
        (row,) = result["current_skip_streaks"]
        self.assertEqual(
            (row["first_run"], row["observed_runs"], row["reason_changes"]), ("B1", 4, 2)
        )
        self.assertEqual(row["current_reasons"], {"y": 1})
        self.assertIn("Currently skipped tests", render_comparison(result))

    def test_skip_gap_and_different_parent_break_streak(self):
        from embodied_agent.ci_comparison import current_skip_streaks, skip_records

        def records(*parents):
            return skip_records(
                {
                    "skipped": [
                        {"parent_test": p, "test": "sub", "reason": "optional"} for p in parents
                    ]
                }
            )

        result = current_skip_streaks([records("a"), records(), records("b"), records("a", "b")])
        self.assertEqual(
            [(r["parent_test"], r["first_run"], r["observed_runs"]) for r in result],
            [("b", "B3", 2), ("a", "current", 1)],
        )

    def test_ended_skip_reports_parent_timing_without_inferring_subtest_pass(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        for path in paths[1:]:
            data = json.loads(path.read_text())
            data["policy"]["max_skips"] = 2
            data["skipped"] = [
                {"parent_test": "a", "test": "a <optional>", "reason": "optional"}
            ] * 2
            path.write_text(json.dumps(data))
        self.write(self.after, {"a": 4}, failures=["a"])
        result = compare_many(paths, self.after)
        (row,) = result["ended_skip_streaks"]
        self.assertEqual(
            (row["first_run"], row["last_skip_run"], row["observed_runs"]), ("B2", "B3", 2)
        )
        self.assertEqual(row["last_reasons"], {"optional": 2})
        self.assertTrue(row["parent_timing_recorded"])
        self.assertEqual(row["current_parent_outcome"], "failure")
        self.assertIsNone(row["current_subtest_success_count"])
        self.assertEqual(row["current_evidence"], "success_data_unavailable")
        self.assertIn("a &lt;optional&gt;", render_comparison(result))
        self.write(self.after, {"other": 4})
        (absent,) = compare_many(paths, self.after)["ended_skip_streaks"]
        self.assertFalse(absent["parent_timing_recorded"])
        self.assertIsNone(absent["current_parent_outcome"])
        self.assertEqual(absent["current_evidence"], "parent_not_timed")

    def test_ended_skips_use_real_success_callbacks_even_when_parent_fails(self):
        from scripts.run_core_ci import run_suite

        class Cases(unittest.TestCase):
            def test_parts(self):
                for part in parts:
                    with self.subTest(part=part):
                        if baseline:
                            self.skipTest("waiting")
                        self.assertNotEqual(part, "broken")

        for baseline, parts, name in (
            (True, ["fixed", "removed", "broken"], "old"),
            (False, ["fixed", "fixed", "broken"], "new"),
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                run_suite(unittest.TestSuite([Cases("test_parts")]), self.root / name, max_skips=3)
        result = compare(self.root / "old/tests.json", self.root / "new/tests.json")
        rows = result["ended_skip_streaks"]
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(row["current_parent_outcome"], "failure")
            self.assertEqual(
                row["current_subtest_success_count"], 2 if "'fixed'" in row["test"] else 0
            )

    def test_mixed_repetitions_keep_all_three_event_counts(self):
        from embodied_agent.ci_comparison import render_comparison
        from scripts.run_core_ci import run_suite

        class Cases(unittest.TestCase):
            def test_parts(self):
                for operation in operations:
                    with self.subTest(part="same"):
                        if operation == "skip":
                            self.skipTest("waiting")
                        if operation == "error":
                            raise RuntimeError("fixture")
                        self.assertNotEqual(operation, "fail")

        for name, operations in (("old", ["skip"]), ("new", ["pass", "fail", "fail", "error"])):
            with contextlib.redirect_stderr(io.StringIO()):
                run_suite(unittest.TestSuite([Cases("test_parts")]), self.root / name, max_skips=1)
        before, after = (self.root / name / "tests.json" for name in ("old", "new"))
        result = compare(before, after)
        (row,) = result["ended_skip_streaks"]
        self.assertEqual(row["current_evidence"], "success+failure+error")
        self.assertEqual((row["current_failure_count"], row["current_error_count"]), (2, 1))
        self.assertIn("1 / 2 / 1 | success+failure+error", render_comparison(result))
        data = json.loads(after.read_text())
        del data["successful_subtests"]
        after.write_text(json.dumps(data))
        (legacy,) = compare(before, after)["ended_skip_streaks"]
        self.assertEqual(legacy["current_evidence"], "failure+error")
        self.assertIsNone(legacy["current_subtest_success_count"])

    def test_ended_summary_includes_rows_beyond_display_limit(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"a": 1})
        self.write(self.after, {"a": 1})
        data = json.loads(self.before.read_text())
        data.update(
            policy={"max_skips": 21, "issues": []},
            skipped=[
                {"test": f"child{i}", "parent_test": "a", "reason": "optional"} for i in range(21)
            ],
        )
        self.before.write_text(json.dumps(data))
        data = json.loads(self.after.read_text())
        data["successful_subtests"] = []
        self.after.write_text(json.dumps(data))
        rendered = render_comparison(compare(self.before, self.after))
        self.assertIn("Showing 20 of 21 ended streaks", rendered)
        self.assertIn("no_matching_event (21)", rendered)

    def test_active_skip_preserves_all_observed_outcomes_and_sibling_isolation(self):
        from embodied_agent.ci_comparison import render_comparison
        from scripts.run_core_ci import run_suite

        class Cases(unittest.TestCase):
            def test_parts(self):
                for action in actions:
                    with self.subTest(part="mixed"):
                        if action == "fail":
                            self.fail("fixture")
                        if action == "error":
                            raise RuntimeError("fixture")
                        if action != "pass":
                            self.skipTest(action)
                with self.subTest(part="optional"):
                    self.skipTest("optional")

        for name, actions in (
            ("before", ["waiting"]),
            ("after", ["waiting", "waiting", "offline", "pass", "fail", "error"]),
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                run_suite(unittest.TestSuite([Cases("test_parts")]), self.root / name, max_skips=4)
        result = compare(self.root / "before/tests.json", self.root / "after/tests.json")
        mixed, sibling = result["current_skip_streaks"]
        self.assertEqual(mixed["current_reasons"], {"waiting": 2, "offline": 1})
        self.assertEqual(mixed["observed_runs"], 2)
        self.assertEqual(mixed["current_evidence"], "skip+success+failure+error")
        self.assertEqual(sibling["current_evidence"], "skip")
        self.assertEqual(sibling["current_parent_outcome"], "error")
        self.assertFalse(result["ended_skip_streaks"])
        rendered = render_comparison(result)
        self.assertIn("3 / 1 / 1 / 1 | error", rendered)
        self.assertIn("1 / 0 / 0 / 0 | error", rendered)

    def test_active_summary_includes_mixed_outcome_outside_preview_on_legacy_input(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"p": 1})
        self.write(self.after, {"p": 1}, failures=["child20"])
        data = json.loads(self.after.read_text())
        data["failures"][0]["parent_test"] = "p"
        data.update(
            policy={"max_skips": 21, "issues": []},
            skipped=[
                {"parent_test": "p", "test": f"child{i:02}", "reason": "optional"}
                for i in range(21)
            ],
        )
        self.after.write_text(json.dumps(data))
        result = compare(self.before, self.after)
        last = result["current_skip_streaks"][-1]
        self.assertIsNone(last["current_subtest_success_count"])
        self.assertEqual(last["current_evidence"], "skip+failure")
        rendered = render_comparison(result)
        self.assertIn("skip (20), skip+failure (1)", rendered)
        self.assertIn("1 / ? / 0 / 0", rendered)

    def test_continuing_skips_track_failure_counts_across_each_interval(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 2})
        for path, failures, errors in zip(
            [*paths, self.after], [0, 2, 0, 0], [0, 0, 2, 2], strict=True
        ):
            data = json.loads(path.read_text())
            event = {"parent_test": "a", "test": "a <part>", "traceback": "fixture"}
            data.update(
                skipped=[{"parent_test": "a", "test": "a <part>", "reason": "waiting"}],
                failures=[event] * failures,
                errors=[event] * errors,
                successful=not (failures or errors),
                unittest_successful=not (failures or errors),
                policy={"max_skips": 1, "issues": []},
            )
            path.write_text(json.dumps(data))
        result = compare_many(paths, self.after)
        changes = [
            pair["continuing_skip_failure_changes"] for pair in result["membership_transitions"]
        ]
        self.assertEqual([len(rows) for rows in changes], [1, 1, 0])
        self.assertEqual(changes[0][0]["current_failures"], 2)
        self.assertEqual(
            changes[1][0],
            {
                "parent_test": "a",
                "test": "a <part>",
                "previous_failures": 2,
                "current_failures": 0,
                "previous_errors": 0,
                "current_errors": 2,
            },
        )
        section = render_comparison(result).split(
            "## Failure changes in continuously skipped tests"
        )[1]
        self.assertLess(section.index("B2 → B3"), section.index("B1 → B2"))
        self.assertIn("a &lt;part&gt;", section)

    def test_continuing_skip_successes_require_two_measured_endpoints(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=(1, 2, 3, 4))
        self.write(self.after, {"a": 1})
        for path, count in zip([*paths, self.after], [None, 0, 3, 3, 0], strict=True):
            data = json.loads(path.read_text())
            data.update(
                skipped=[{"parent_test": "a", "test": "<child>", "reason": "waiting"}],
                policy={"max_skips": 1, "issues": []},
            )
            if count is not None:
                data["successful_subtests"] = [
                    {"parent_test": "a", "test": "sibling", "count": 1},
                    *([{"parent_test": "a", "test": "<child>", "count": count}] if count else []),
                ]
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after)
        intervals = report["membership_transitions"]
        self.assertEqual(
            [row["continuing_skip_success_uncompared"] for row in intervals], [1, 0, 0, 0]
        )
        changes = [row["continuing_skip_success_changes"] for row in intervals]
        self.assertEqual([len(rows) for rows in changes], [0, 1, 0, 1])
        self.assertEqual(
            [(r["previous_successes"], r["current_successes"]) for rows in changes for r in rows],
            [(0, 3), (3, 0)],
        )
        section = render_comparison(report).split(
            "## Success changes in continuously skipped tests"
        )[1]
        self.assertIn("1 identity-interval comparisons", section)
        self.assertIn("&lt;child&gt;", section)
        self.assertLess(section.index("B4 → current"), section.index("B2 → B3"))

    def test_trace_cli_retains_gaps_unknown_success_and_exact_identity(self):
        from embodied_agent.ci_comparison import main

        paths = self.baselines()
        self.write(self.after, {"a": 1, "b": 1})
        first = json.loads(paths[0].read_text())
        first.update(
            skipped=[{"parent_test": "a", "test": "<child>", "reason": "offline"}] * 2,
            policy={"max_skips": 2, "issues": []},
        )
        paths[0].write_text(json.dumps(first))
        self.write(paths[1], {"b": 1})
        latest = json.loads(self.after.read_text())
        latest["successful_subtests"] = [
            {"parent_test": parent, "test": "<child>", "count": count}
            for parent, count in (("a", 2), ("b", 5))
        ]
        latest.update(
            errors=[{"parent_test": "a", "test": "<child>", "traceback": "fixture"}],
            successful=False,
            unittest_successful=False,
        )
        self.after.write_text(json.dumps(latest))
        for baselines in ([paths[0]], paths):
            output = self.root / f"trace-{len(baselines)}"
            args = [arg for path in baselines for arg in ("--baseline", str(path))]
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(
                    [
                        *args,
                        "--current",
                        str(self.after),
                        "--output",
                        str(output),
                        "--trace-subtest",
                        "a",
                        "<child>",
                    ]
                )
            self.assertEqual(code, 0)
            rows = json.loads((output / "comparison.json").read_text())["subtest_history"]["runs"]
            self.assertEqual(len(rows), len(baselines) + 1)
            self.assertEqual(rows[0]["skip_reasons"], {"offline": 2})
            self.assertIsNone(rows[0]["successes"])
            if len(baselines) > 1:
                self.assertFalse(rows[1]["parent_timed"])
                self.assertIsNone(rows[1]["parent_outcome"])
            self.assertEqual(
                (rows[-1]["run"], rows[-1]["successes"], rows[-1]["errors"]), ("current", 2, 1)
            )
            self.assertIn("&lt;child&gt;", (output / "comparison.md").read_text())
        self.assertNotIn("subtest_history", compare(paths[0], self.after))

    def test_subtest_history_tracks_trace_replacement_repetition_and_disappearance(self):
        import hashlib

        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 1})
        for path, traces in zip(
            [*paths, self.after], [["old", "old"], ["old", "new"], ["new", "old"], []], strict=True
        ):
            data = json.loads(path.read_text())
            data["errors"] = [
                {"test": "child", "parent_test": "a", "traceback": trace} for trace in traces
            ]
            data["errors"].append({"test": "sibling", "parent_test": "a", "traceback": "other"})
            data.update(successful=False, unittest_successful=False)
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after, trace_subtest=("a", "child"))
        history = report["subtest_history"]
        self.assertEqual(history["runs"][0]["failure_events"][0]["count"], 2)
        first, last = history["failure_event_changes"]
        self.assertEqual((first["from_run"], first["to_run"]), ("B1", "B2"))
        self.assertEqual(
            first["added_events"][0]["traceback_sha256"], hashlib.sha256(b"new").hexdigest()
        )
        self.assertEqual(first["removed_events"][0]["count"], 1)
        self.assertEqual((last["from_run"], last["to_run"]), ("B3", "current"))
        self.assertEqual(last["added_events"], [])
        self.assertEqual(len(last["removed_events"]), 2)
        self.assertIn("Selected subtest traceback changes", render_comparison(report))

    def test_traceback_reappearance_is_separate_from_repeated_events(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 2})
        event = {"parent_test": "a", "test": "child", "traceback": "fixture"}
        for path, errors, failures in zip(
            [*paths, self.after], [2, 1, 0, 1], [0, 0, 1, 0], strict=True
        ):
            data = json.loads(path.read_text())
            data.update(
                errors=[event] * errors,
                failures=[event] * failures,
                successful=False,
                unittest_successful=False,
            )
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after, trace_subtest=("a", "child"))
        recurring, isolated = report["subtest_history"]["traceback_histories"]
        self.assertEqual(
            (recurring["category"], recurring["total_events"], recurring["observed_runs"]),
            ("errors", 4, 3),
        )
        self.assertEqual(
            recurring["spans"],
            [
                {"first_run": "B1", "last_run": "B2", "runs": 2},
                {"first_run": "current", "last_run": "current", "runs": 1},
            ],
        )
        self.assertEqual(isolated["category"], "failures")
        self.assertEqual(isolated["spans"], [{"first_run": "B3", "last_run": "B3", "runs": 1}])
        self.assertIn("B1–B2 (2)", render_comparison(report))

    def test_traceback_gap_summarizes_mixed_evidence_only_between_observations(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=(1, 2, 3, 4))
        self.write(self.after, {"a": 5})
        event = {"parent_test": "a", "test": "child", "traceback": "timeout"}
        for path in (paths[0], self.after):
            data = json.loads(path.read_text())
            data.update(errors=[event], successful=False, unittest_successful=False)
            path.write_text(json.dumps(data))
        self.write(paths[1], {"other": 1})
        data = json.loads(paths[2].read_text())
        data.update(
            successful_subtests=[{"parent_test": "a", "test": "child", "count": 2}],
            skipped=[{"parent_test": "a", "test": "child", "reason": "offline"}],
            policy={"max_skips": 1, "issues": []},
        )
        paths[2].write_text(json.dumps(data))
        data = json.loads(paths[3].read_text())
        data.update(
            errors=[dict(event, traceback="different")],
            failures=[event],
            successful=False,
            unittest_successful=False,
        )
        paths[3].write_text(json.dumps(data))
        report = compare_many(paths, self.after, trace_subtest=("a", "child"))
        recurring, *others = report["subtest_history"]["traceback_histories"]
        self.assertTrue(all(not item["gaps"] for item in others))
        self.assertEqual(
            recurring["gaps"],
            [
                {
                    "previous_observation": "B1",
                    "next_observation": "current",
                    "first_run": "B2",
                    "last_run": "B4",
                    "runs": 3,
                    "observed_successes": 2,
                    "unknown_success_runs": 2,
                    "skips": 1,
                    "failures": 1,
                    "errors": 1,
                    "untimed_parent_runs": 1,
                }
            ],
        )
        self.assertIn("B1 → current | 3 | 2 | 2 | 1 | 1 | 1 | 1", render_comparison(report))

    def test_traceback_followup_distinguishes_execution_from_missing_evidence(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        event = {"parent_test": "a", "test": "child", "traceback": "timeout"}
        first = json.loads(paths[0].read_text())
        first.update(errors=[event], successful=False, unittest_successful=False)
        paths[0].write_text(json.dumps(first))
        self.write(paths[1], {"other": 2})
        second = json.loads(paths[2].read_text())
        second.update(
            successful_subtests=[{"parent_test": "a", "test": "child", "count": 2}],
            skipped=[{"parent_test": "a", "test": "child", "reason": "offline"}],
            policy={"max_skips": 1, "issues": []},
        )
        paths[2].write_text(json.dumps(second))
        self.write(self.after, {"a": 5})
        current = json.loads(self.after.read_text())
        current.update(
            errors=[dict(event, traceback="different")],
            successful_subtests=[],
            successful=False,
            unittest_successful=False,
        )
        self.after.write_text(json.dumps(current))
        result = compare_many(paths, self.after, trace_subtest=("a", "child"))
        traces = result["subtest_history"]["traceback_histories"]
        (old,) = [trace for trace in traces if not trace["observed_in_current"]]
        (active,) = [trace for trace in traces if trace["observed_in_current"]]
        self.assertEqual(old["last_observed_run"], "B1")
        self.assertEqual(
            old["following_evidence"],
            {
                "first_run": "B2",
                "last_run": "current",
                "runs": 3,
                "observed_successes": 2,
                "unknown_success_runs": 1,
                "skips": 1,
                "errors": 1,
                "failures": 0,
                "untimed_parent_runs": 1,
            },
        )
        self.assertEqual(active["last_observed_run"], "current")
        self.assertIsNone(active["following_evidence"])
        self.assertIn("B1 | 3 | 2 | 1 | 1 | 0 | 1 | 1", render_comparison(result))

    def test_first_trace_observation_excludes_its_own_run_and_siblings(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=(1, 2, 3, 4))
        self.write(self.after, {"a": 5})
        event = {"parent_test": "a", "test": "child", "traceback": "baseline error"}
        for i, path in enumerate([*paths, self.after]):
            data = json.loads(path.read_text())
            if i in (0, 4):
                data.update(
                    errors=[dict(event, traceback=str(i))],
                    successful=False,
                    unittest_successful=False,
                )
            if i in (1, 2, 3, 4):
                data["successful_subtests"] = [
                    {"parent_test": "a", "test": "child" if i != 3 else "sibling", "count": i}
                ]
            if i == 3:
                data.update(
                    skipped=[{"parent_test": "a", "test": "child", "reason": "offline"}],
                    policy={"max_skips": 1, "issues": []},
                )
            path.write_text(json.dumps(data))
        result = compare_many(paths, self.after, trace_subtest=("a", "child"))
        traces = {
            t["first_observed_run"]: t for t in result["subtest_history"]["traceback_histories"]
        }
        self.assertIsNone(traces["B1"]["preceding_evidence"])
        self.assertEqual(
            traces["current"]["preceding_evidence"],
            {
                "first_run": "B1",
                "last_run": "B4",
                "runs": 4,
                "last_observed_success_run": "B3",
                "observed_successes": 3,
                "unknown_success_runs": 1,
                "skips": 1,
                "errors": 1,
                "failures": 0,
                "untimed_parent_runs": 0,
            },
        )
        self.assertIn("current | 4 | B3 | 3 | 1 | 1 | 0 | 1 | 0", render_comparison(result))

    def test_arrivals_find_new_and_returning_traces_without_selecting_a_test(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 5})
        for path, traces in zip(
            [*paths, self.after],
            [["return"], ["return"], ["ongoing"], ["ongoing", "ongoing", "return", "new", "new"]],
            strict=True,
        ):
            data = json.loads(path.read_text())
            data.update(
                successful=False,
                unittest_successful=False,
                errors=[
                    {"parent_test": "a", "test": "<child>", "traceback": trace} for trace in traces
                ],
            )
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after)
        first, returning = report["current_traceback_arrivals"]
        self.assertEqual((first["current_count"], first["last_baseline_run"]), (2, None))
        self.assertEqual((returning["current_count"], returning["last_baseline_run"]), (1, "B2"))
        self.assertIn("&lt;child&gt;", render_comparison(report))
        single = compare(paths[-1], self.after)
        self.assertTrue(
            all(row["last_baseline_run"] is None for row in single["current_traceback_arrivals"])
        )
        selected = compare_many(
            paths, self.after, trace_subtest=(first["parent_test"], first["test"])
        )
        matching = next(
            row
            for row in selected["subtest_history"]["traceback_histories"]
            if row["traceback_sha256"] == first["traceback_sha256"]
        )
        self.assertEqual(matching["first_observed_run"], "current")

    def test_disappearing_tracebacks_keep_exact_current_execution_evidence(self):
        from embodied_agent.ci_comparison import render_comparison

        self.write(self.before, {"a": 1, "b": 1})
        self.write(self.after, {"a": 2})
        old = json.loads(self.before.read_text())
        event = {"parent_test": "a", "test": "<child>", "traceback": "old"}
        old.update(
            errors=[event, event, dict(event, traceback="ongoing"), dict(event, parent_test="b")],
            successful=False,
            unittest_successful=False,
        )
        self.before.write_text(json.dumps(old))
        new = json.loads(self.after.read_text())
        new.update(
            errors=[dict(event, traceback="ongoing"), dict(event, test="sibling")],
            failures=[event],
            successful=False,
            unittest_successful=False,
            skipped=[{"parent_test": "a", "test": "<child>", "reason": "offline"}],
            policy={"max_skips": 1, "issues": []},
            successful_subtests=[{"parent_test": "a", "test": "<child>", "count": 3}],
        )
        self.after.write_text(json.dumps(new))
        report = compare(self.before, self.after)
        mixed, missing = report["current_traceback_departures"]
        self.assertEqual(
            (
                mixed["previous_count"],
                mixed["current_subtest_success_count"],
                mixed["current_skip_count"],
                mixed["current_failure_count"],
                mixed["current_error_count"],
            ),
            (2, 3, 1, 1, 1),
        )
        self.assertFalse(missing["parent_timed"])
        self.assertIsNone(missing["current_parent_outcome"])
        self.assertEqual(missing["current_subtest_success_count"], 0)
        self.assertIn("Previous tracebacks absent in the current run", render_comparison(report))
        del new["successful_subtests"]
        self.after.write_text(json.dumps(new))
        legacy = compare(self.before, self.after)["current_traceback_departures"]
        self.assertTrue(all(row["current_subtest_success_count"] is None for row in legacy))

    def test_continuing_traceback_changes_do_not_cancel_or_mix_identities(self):
        from embodied_agent.ci_comparison import render_comparison

        for path, counts, extra in [
            (self.before, [1, 4, 2], "gone"),
            (self.after, [4, 1, 2], "new"),
        ]:
            self.write(path, {"a": 1, "b": 1})
            data = json.loads(path.read_text())
            data["errors"] = [
                {"parent_test": parent, "test": child, "traceback": "shared"}
                for (parent, child), count in zip(
                    [("a", "<part>"), ("b", "<part>"), ("a", "stable")], counts, strict=True
                )
                for _ in range(count)
            ]
            data["errors"].append({"parent_test": "a", "test": "stable", "traceback": extra})
            data.update(successful=False, unittest_successful=False)
            path.write_text(json.dumps(data))
        result = compare(self.before, self.after)
        up, down = result["continuing_traceback_count_changes"]
        self.assertEqual(
            (up["parent_test"], up["previous_count"], up["current_count"], up["delta"]),
            ("a", 1, 4, 3),
        )
        self.assertEqual((down["parent_test"], down["delta"]), ("b", -3))
        self.assertEqual(len(result["current_traceback_arrivals"]), 1)
        self.assertEqual(len(result["current_traceback_departures"]), 1)
        self.assertIn("3 additional and 3 fewer events", render_comparison(result))

    def test_traceback_balances_reconcile_churn_in_multi_run_window(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines()
        self.write(self.after, {"a": 5})
        for path, traces in zip(
            [*paths, self.after],
            [
                ["return"],
                [],
                ["up", "down", "down", "gone", "gone", "gone"],
                ["return", "new", "new", "up", "up", "down"],
            ],
            strict=True,
        ):
            data = json.loads(path.read_text())
            data.update(
                errors=[
                    {"test": "child", "parent_test": "a", "traceback": trace} for trace in traces
                ],
                successful=not traces,
                unittest_successful=not traces,
            )
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after)
        balances = [row["traceback_event_balance"] for row in report["membership_transitions"]]
        self.assertEqual(
            balances[-1],
            {
                "previous_events": 6,
                "current_events": 6,
                "first_seen_events": 2,
                "returning_events": 1,
                "continuing_increase": 1,
                "departed_events": 3,
                "continuing_decrease": 1,
                "net_change": 0,
            },
        )
        self.assertEqual(balances[0]["departed_events"], 1)
        self.assertEqual(balances[1]["first_seen_events"], 6)
        self.assertIn("B3 → current | 6 | 2 | 1 | 1 | 3 | 1 | 6 | +0", render_comparison(report))
        single = compare(paths[-1], self.after)["membership_transitions"][0][
            "traceback_event_balance"
        ]
        self.assertEqual((single["first_seen_events"], single["returning_events"]), (3, 0))

    def test_module_balances_reconcile_all_intervals_and_preserve_zero_net_churn(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        parents = ["vision.grasp.Case.test_a", "control.Case.test_b", "legacy"]
        paths = self.baselines()
        for path, specs in zip(
            [*paths, self.after],
            [
                [(0, "old"), (1, "again"), (2, "stable")],
                [(0, "old"), (2, "stable")],
                [(0, "old"), (0, "old"), (2, "stable")],
                [(0, "new"), (1, "again"), (2, "stable")],
            ],
            strict=True,
        ):
            self.write(path, dict.fromkeys(parents, 1))
            data = json.loads(path.read_text())
            data.update(
                successful=False,
                unittest_successful=False,
                errors=[
                    {"parent_test": parents[index], "test": "shared.child", "traceback": trace}
                    for index, trace in specs
                ],
            )
            path.write_text(json.dumps(data))
        report = compare_many(paths, self.after)
        for interval in report["membership_transitions"]:
            rows = interval["module_traceback_balances"]
            for key, total in interval["traceback_event_balance"].items():
                self.assertEqual(sum(row[key] for row in rows), total)
        by_module = {row["module"]: row for row in rows}
        self.assertEqual(by_module["control"]["returning_events"], 1)
        self.assertEqual(by_module["(unclassified)"]["current_events"], 1)
        self.assertEqual(
            (
                by_module["vision.grasp"]["added_events"],
                by_module["vision.grasp"]["removed_events"],
            ),
            (1, 2),
        )
        self.assertEqual(interval["traceback_event_balance"]["net_change"], 0)
        self.assertIn(
            "B3 → current | <code>vision.grasp</code> | 2 | 1 | 2 | 1 | -1",
            render_comparison(report),
        )

    def test_parent_changes_reconcile_when_module_net_is_zero(self):
        from embodied_agent.ci_comparison import render_comparison

        parents = ["vision.Case.test_a", "vision.Case.test_b", "vision.Case.test_stable"]
        for path, counts in ((self.before, [1, 3, 1]), (self.after, [3, 1, 1])):
            self.write(path, dict.fromkeys(parents, 1))
            data = json.loads(path.read_text())
            data.update(
                successful=False,
                unittest_successful=False,
                errors=[
                    {"test": "shared", "parent_test": parent, "traceback": "same"}
                    for parent, count in zip(parents, counts, strict=True)
                    for _ in range(count)
                ],
            )
            path.write_text(json.dumps(data))
        report = compare(self.before, self.after)
        (module,) = report["membership_transitions"][0]["module_traceback_balances"]
        rows = module["parent_balances"]
        self.assertEqual([row["parent_test"] for row in rows], parents)
        self.assertEqual([row["net_change"] for row in rows], [2, -2, 0])
        for key, value in module.items():
            if isinstance(value, int):
                self.assertEqual(sum(row[key] for row in rows), value)
        self.assertIn("Showing 2 of 2 changed parent-test intervals", render_comparison(report))

    def test_automatic_subtest_recurrences_survive_continuous_parent_failure(self):
        from embodied_agent.ci_comparison import compare_many, render_comparison

        paths = self.baselines(times=range(1, 8))
        self.write(self.after, {"a": 8})
        event = {"parent_test": "a", "test": "<part>", "traceback": "timeout"}
        for index, path in enumerate([*paths, self.after]):
            data = json.loads(path.read_text())
            errors = [dict(event, test="sibling")]
            if index in (0, 2, 7):
                errors.extend([dict(event, traceback="changed" if index == 7 else "timeout")] * 2)
            data.update(errors=errors, successful=False, unittest_successful=False)
            if index != 5:
                data["successful_subtests"] = (
                    [{"parent_test": "a", "test": "<part>", "count": 2}]
                    if index in (1, 3, 4)
                    else []
                )
            if index == 4:
                data.update(
                    skipped=[{"parent_test": "a", "test": "<part>", "reason": "offline"}],
                    policy={"max_skips": 1, "issues": []},
                )
            path.write_text(json.dumps(data))
        result = compare_many(paths, self.after)
        self.assertEqual(result["current_relapses"], [])
        clean, partial = result["subtest_recurrences"]
        self.assertTrue(clean["all_intervening_runs_passed"])
        self.assertEqual(
            (
                clean["previous_failure_run"],
                clean["failure_run"],
                clean["passing_runs"],
                clean["shared_tracebacks"],
            ),
            ("B1", "B3", ["B2"], 1),
        )
        self.assertFalse(partial["all_intervening_runs_passed"])
        self.assertEqual(partial["failure_run"], "current")
        self.assertEqual(partial["passing_runs"], ["B4"])
        self.assertEqual(partial["skipped_runs"], ["B5"])
        self.assertEqual(partial["unknown_success_runs"], ["B6"])
        self.assertEqual(partial["no_matching_event_runs"], ["B7"])
        self.assertEqual(partial["shared_tracebacks"], 0)
        self.assertIn("1 of 2 intervals have success callbacks", render_comparison(result))
        self.assertEqual(compare(paths[0], paths[2])["subtest_recurrences"], [])

    def test_success_callback_report_validation(self):
        from embodied_agent.ci_report_validation import validate_report

        self.write(self.after, {"parent": 1})
        data = json.loads(self.after.read_text())
        row = {"parent_test": "parent", "test": "child", "count": 1}
        for invalid in (
            None,
            [row, row],
            [dict(row, count=True)],
            [dict(row, count=0)],
            [dict(row, parent_test="unknown")],
            [dict(row, test="")],
        ):
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, TypeError)):
                validate_report(dict(data, successful_subtests=invalid))

    def test_single_baseline_changed_reason_keeps_skip_active(self):
        for path, reason in ((self.before, "before"), (self.after, "after")):
            self.write(path, {"a": 1})
            data = json.loads(path.read_text())
            data.update(
                skipped=[{"test": "a", "reason": reason}], policy={"max_skips": 1, "issues": []}
            )
            path.write_text(json.dumps(data))
        result = compare(self.before, self.after)
        self.assertEqual(result["ended_skip_streaks"], [])
        self.assertEqual(result["current_skip_streaks"][0]["reason_changes"], 1)
