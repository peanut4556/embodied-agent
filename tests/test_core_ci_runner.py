import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts.run_core_ci import load_suite, run_suite


class CoreRunnerTests(unittest.TestCase):
    def test_outcome_categories_and_subtest(self):
        class Cases(unittest.TestCase):
            def test_fail(self):
                with self.subTest(value=1):
                    self.fail("injected")

            def test_error(self):
                raise RuntimeError("injected")

            @unittest.skip("fixture")
            def test_skip(self):
                pass

            @unittest.expectedFailure
            def test_expected(self):
                self.fail("expected")

            @unittest.expectedFailure
            def test_unexpected(self):
                pass

        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            path = Path(directory) / "results"
            report = run_suite(unittest.defaultTestLoader.loadTestsFromTestCase(Cases), path)
            self.assertFalse(report["successful"])
            self.assertEqual(report["tests_run"], 5)
            for key in (
                "failures",
                "errors",
                "skipped",
                "expected_failures",
                "unexpected_successes",
            ):
                self.assertEqual(len(report[key]), 1)
            self.assertEqual(report, json.loads((path / "tests.json").read_text()))
            self.assertIn("FAIL", (path / "summary.md").read_text())
            with self.assertRaises(FileExistsError):
                run_suite(unittest.TestSuite(), path)

    def test_manifest_rejects_empty_duplicates_and_missing_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            for value in ("", "test_runtime test_runtime", "../unsafe", "test_missing_ci_fixture"):
                path.write_text(value)
                with self.assertRaises(ValueError):
                    load_suite(path)

    def test_success_report(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
            report = run_suite(suite, Path(directory) / "result")
            self.assertTrue(report["successful"])
            self.assertEqual(report["tests_run"], 1)

    def test_missing_manifest_records_load_failure(self):
        from scripts.run_core_ci import run_manifest

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result"
            self.assertEqual(run_manifest(Path(directory) / "missing", output), 3)
            report = json.loads((output / "runner-error.json").read_text())
            self.assertEqual(report["phase"], "load")
            self.assertEqual(report["cause_type"], "FileNotFoundError")
            self.assertFalse((output / "tests.json").exists())

    def test_empty_module_rejected_even_with_other_tests(self):
        import sys
        import types
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            path.write_text("test_runtime test_empty_fixture")
            with (
                patch.dict(
                    sys.modules, {"test_empty_fixture": types.ModuleType("test_empty_fixture")}
                ),
                self.assertRaisesRegex(ValueError, "contains no test cases"),
            ):
                load_suite(path)

    def test_runner_exception_preserves_error_report(self):
        from unittest.mock import patch

        from scripts.run_core_ci import run_manifest

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result"
            with patch("scripts.run_core_ci.load_suite", side_effect=RuntimeError("fixture")):
                self.assertEqual(run_manifest("unused", output), 3)
            self.assertIn("fixture", (output / "runner-error.json").read_text())
            before = (output / "runner-error.json").read_bytes()
            with self.assertRaises(FileExistsError):
                run_manifest("unused", output)
            self.assertEqual(before, (output / "runner-error.json").read_bytes())

    def test_cli_import_failure_exit_and_evidence(self):
        import os
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "manifest").write_text("test_missing_ci_fixture")
            child = subprocess.run(
                [
                    sys.executable,
                    "scripts/run_core_ci.py",
                    "--manifest",
                    str(path / "manifest"),
                    "--output",
                    str(path / "result"),
                ],
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(child.returncode, 3, child.stderr)
            self.assertIn(
                "test_missing_ci_fixture", (path / "result/runner-error.json").read_text()
            )

    def test_oversized_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            path.write_text(" " * 65537)
            with self.assertRaises(ValueError):
                load_suite(path)

    def test_timings_include_failures_and_subtests_once(self):
        class Case(unittest.TestCase):
            def test_subtests(self):
                for value in (1, 2):
                    with self.subTest(value=value):
                        self.fail("fixture")

        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            report = run_suite(
                unittest.defaultTestLoader.loadTestsFromTestCase(Case), Path(directory) / "out"
            )
            self.assertEqual(len(report["failures"]), 2)
            self.assertEqual(len(report["test_timings"]), 1)
            self.assertGreaterEqual(report["test_timings"][0]["duration_s"], 0)
            self.assertEqual(report["slowest_tests"], report["test_timings"])

    def test_inventory_binds_manifest_and_module_counts(self):
        import hashlib

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            data = b"test_runtime\n"
            path.write_bytes(data)
            suite = load_suite(path)
            inventory = suite.ci_inventory
            self.assertEqual(inventory["manifest_sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(inventory["planned_tests"], suite.countTestCases())
            self.assertEqual(inventory["modules"][0]["module"], "test_runtime")
            self.assertEqual(inventory["modules"][0]["test_count"], suite.countTestCases())

    def test_slowest_list_bounded_and_sorted(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None) for _ in range(12)])
            report = run_suite(suite, Path(directory) / "out")
            self.assertEqual(len(report["test_timings"]), 12)
            self.assertEqual(len(report["slowest_tests"]), 10)
            durations = [r["duration_s"] for r in report["slowest_tests"]]
            self.assertEqual(durations, sorted(durations, reverse=True))

    def test_all_skipped_never_passes_even_with_budget(self):
        class Case(unittest.TestCase):
            @unittest.skip("fixture")
            def test_skip(self):
                pass

        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            report = run_suite(
                unittest.defaultTestLoader.loadTestsFromTestCase(Case),
                Path(directory) / "out",
                max_skips=10,
            )
            self.assertTrue(report["unittest_successful"])
            self.assertFalse(report["successful"])
            self.assertEqual(report["non_skipped_test_cases"], 0)
            self.assertEqual(report["policy"]["issues"], ["no_non_skipped_test_cases"])

    def test_partial_skip_budget_and_subtest_accounting(self):
        class Case(unittest.TestCase):
            def test_subtests(self):
                with self.subTest(part=1):
                    self.skipTest("fixture")
                with self.subTest(part=2):
                    self.assertTrue(True)

        for budget, expected in ((0, False), (1, True)):
            with (
                tempfile.TemporaryDirectory() as directory,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                report = run_suite(
                    unittest.defaultTestLoader.loadTestsFromTestCase(Case),
                    Path(directory) / "out",
                    max_skips=budget,
                )
                self.assertEqual(report["successful"], expected)
                self.assertEqual(report["non_skipped_test_cases"], 1)

    def test_invalid_skip_budget_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            for budget in (-1, True, 1.5):
                with self.assertRaises(ValueError):
                    run_suite(unittest.TestSuite(), output, max_skips=budget)
                self.assertFalse(output.exists())

    def test_duplicate_ids_across_distinct_modules_rejected(self):
        import sys
        import types
        from unittest.mock import patch

        class Shared(unittest.TestCase):
            def test_example(self):
                pass

        first, second = (
            types.ModuleType("test_first_fixture"),
            types.ModuleType("test_second_fixture"),
        )
        first.Shared = Shared
        second.Shared = Shared
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            path.write_text("test_first_fixture test_second_fixture")
            with (
                patch.dict(sys.modules, {first.__name__: first, second.__name__: second}),
                self.assertRaisesRegex(ValueError, "duplicate test ID"),
            ):
                load_suite(path)

    def test_inventory_exact_ids_and_digest(self):
        import hashlib

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest"
            path.write_text("test_runtime")
            suite = load_suite(path)
            inventory = suite.ci_inventory
            ids = inventory["modules"][0]["test_ids"]
            self.assertEqual(len(ids), len(set(ids)))
            expected = hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(inventory["test_ids_sha256"], expected)
            with contextlib.redirect_stderr(io.StringIO()):
                report = run_suite(suite, Path(directory) / "out")
            self.assertTrue(report["execution_inventory_matches"])

    def test_execution_inventory_mismatch_is_not_success(self):
        class DroppingSuite(unittest.TestSuite):
            def run(self, result, debug=False):
                return result

        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            suite = DroppingSuite([unittest.FunctionTestCase(lambda: None)])
            suite.ci_inventory = {}
            report = run_suite(suite, Path(directory) / "out")
            self.assertFalse(report["successful"])
            self.assertFalse(report["execution_inventory_matches"])
            self.assertIn("execution_inventory_mismatch", report["policy"]["issues"])


class SubtestRecheckTests(unittest.TestCase):
    def test_selection_and_mixed_outcomes(self):
        from scripts.recheck_subtests import classify, observations

        key = ("case", "child")
        report = {
            "successful_subtests": [{"parent_test": "case", "test": "child", "count": 2}],
            "skipped": [],
            "failures": [],
            "errors": [{"parent_test": "case", "test": "sibling", "traceback": "x"}],
        }
        (passed,) = observations(report, [key])
        self.assertEqual(classify([passed]), "success_only")
        report["errors"][0]["test"] = "child"
        (mixed,) = observations(report, [key])
        self.assertEqual(classify([mixed]), "failure_observed")
        self.assertEqual(classify([passed, mixed]), "pass_and_failure")
        self.assertEqual(classify([passed, dict(passed, skips=1)]), "inconclusive")
        self.assertEqual(classify([passed, dict(passed, successes=0)]), "inconclusive")

    def test_recheck_deduplicates_and_keeps_incomplete_report(self):
        import subprocess
        from unittest.mock import patch

        from scripts.recheck_subtests import recheck

        item = {"parent_test": "case", "test": "child", "all_intervening_runs_passed": True}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("scripts.recheck_subtests.subprocess.run") as run,
        ):
            folder = Path(tmp) / "out"
            run.side_effect = subprocess.TimeoutExpired("worker", 1)
            self.assertEqual(recheck({"subtest_recurrences": [item, item]}, folder, 2, 1), 3)
            data = json.loads((folder / "recheck.json").read_text())
            self.assertEqual(data["status"], "incomplete")
            self.assertEqual(len(data["targets"]), 1)
            self.assertEqual(run.call_count, 1)
            item["all_intervening_runs_passed"] = False
            self.assertEqual(recheck({"subtest_recurrences": [item]}, Path(tmp) / "empty", 2, 1), 0)
            self.assertEqual(run.call_count, 1)

    def test_resume_verifies_saved_results_and_preserves_partial_files(self):
        import subprocess
        from unittest.mock import patch

        from scripts.recheck_subtests import recheck

        class Fixture(unittest.TestCase):
            def test_part(self):
                with self.subTest(value=1):
                    pass

        parent = Fixture("test_part").id()
        item = {
            "parent_test": parent,
            "test": parent + " (value=1)",
            "all_intervening_runs_passed": True,
        }
        comparison = {"subtest_recurrences": [item], "current_sha256": "original"}

        def worker(command, **kwargs):
            folder = Path(command[-1])
            if folder.name == "run-2":
                folder.mkdir()
                (folder / "partial").write_text("kept")
                raise subprocess.TimeoutExpired("worker", 1)
            with contextlib.redirect_stderr(io.StringIO()):
                run_suite(unittest.TestSuite([Fixture("test_part")]), folder)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("scripts.recheck_subtests.subprocess.run", side_effect=worker) as run,
        ):
            folder = Path(tmp) / "out"
            self.assertEqual(recheck(comparison, folder, 3, 1), 3)
            with self.assertRaises(ValueError):
                recheck(dict(comparison, current_sha256="different"), folder, 3, 2, resume=True)
            self.assertEqual(recheck(comparison, folder, 3, 2, resume=True), 0)
            self.assertEqual((folder / "run-2/partial").read_text(), "kept")
            self.assertTrue((folder / "run-2-retry-1/tests.json").exists())
            checkpoint = folder / "recheck.json"
            saved = checkpoint.read_bytes()
            self.assertEqual(recheck(comparison, folder, 3, 2, resume=True), 0)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(recheck(comparison, folder, 3, 2, verify_only=True), 0)
            self.assertEqual(checkpoint.read_bytes(), saved)
            data = json.loads(saved)
            data["targets"][0]["outcome"] = "inconclusive"
            checkpoint.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                recheck(comparison, folder, 3, 2, resume=True)
            checkpoint.write_bytes(saved)
            report = folder / "run-1/tests.json"
            report.write_bytes(report.read_bytes() + b" ")
            with self.assertRaises(ValueError):
                recheck(comparison, folder, 3, 2, verify_only=True)
            self.assertEqual(run.call_count, 4)

    def test_environment_drift_rejects_uncommitted_attempt_and_preserves_checkpoint(self):
        from unittest.mock import patch

        from scripts.recheck_subtests import recheck

        initial = {
            "files": {"src/a.py": "first"},
            "packages": {"demo": ["1"]},
            "runtime": {"python": "3"},
        }
        changed = {
            "files": {"src/b.py": "second"},
            "packages": {"demo": ["2"]},
            "runtime": {"python": "4"},
        }
        comparison = {
            "subtest_recurrences": [
                {"parent_test": "case", "test": "part", "all_intervening_runs_passed": True}
            ]
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("scripts.recheck_subtests.environment_snapshot") as snapshot,
            patch("scripts.recheck_subtests.subprocess.run") as run,
        ):
            out = Path(tmp) / "out"
            snapshot.side_effect = [initial, initial, changed]
            self.assertEqual(recheck(comparison, out, 2, 1), 3)
            checkpoint = out / "recheck.json"
            original = checkpoint.read_bytes()
            data = json.loads(original)
            self.assertEqual(data["attempts"], [])
            self.assertEqual(data["status"], "incomplete")
            for difference in (
                "removed files/src/a.py",
                "added files/src/b.py",
                "changed packages/demo",
                "changed runtime/python",
            ):
                self.assertIn(difference, data["error"])
            snapshot.side_effect = None
            snapshot.return_value = changed
            for mode in ({"resume": True}, {"verify_only": True}):
                with self.assertRaisesRegex(ValueError, "environment mismatch"):
                    recheck(comparison, out, 2, 1, **mode)
            self.assertEqual(original, checkpoint.read_bytes())
            self.assertEqual(run.call_count, 1)
            data.pop("environment")
            data["schema"] = 2
            checkpoint.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "schema 2"):
                recheck(comparison, out, 2, 1, resume=True)
            with contextlib.redirect_stdout(io.StringIO()) as result:
                self.assertEqual(recheck(comparison, out, 2, 1, verify_only=True), 0)
            self.assertFalse(json.loads(result.getvalue())["environment_verified"])

    def test_seed_pairs_replay_and_verify_with_fresh_workers(self):
        import os
        from unittest.mock import patch

        from scripts.recheck_subtests import recheck

        root = Path.cwd()
        parent = "test_seed_probe.Probe.test_order"
        comparison = {
            "subtest_recurrences": [
                {
                    "parent_test": parent,
                    "test": parent + " (case=1)",
                    "all_intervening_runs_passed": True,
                }
            ]
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            Path("config").mkdir()
            Path("config/ci-core-tests.txt").write_text("test_seed_probe")
            Path("pyproject.toml").touch()
            Path("uv.lock").touch()
            Path("tests").mkdir()
            Path("tests/test_seed_probe.py").write_text(
                "import os, unittest\n"
                "class Probe(unittest.TestCase):\n"
                "    def test_order(self):\n"
                "        with self.subTest(case=1):\n"
                "            self.assertEqual(os.environ['PYTHONHASHSEED'], '42')\n"
            )
            output = Path("out")
            paths = os.pathsep.join([str(root), str(root / "src"), str(Path("tests").resolve())])
            with patch.dict(os.environ, PYTHONPATH=paths):
                self.assertEqual(recheck(comparison, output, 2, 30, hash_seed_start=41), 1)
                data = json.loads((output / "recheck.json").read_text())
                self.assertEqual(data["hash_seeds"], [41, 42, 41, 42])
                self.assertEqual(
                    [row["outcome"] for row in data["targets"][0]["seed_pairs"]],
                    ["same_failure", "success_only"],
                )
                self.assertEqual(
                    recheck(comparison, output, 2, 30, hash_seed_start=41, verify_only=True), 0
                )
                with self.assertRaises(ValueError):
                    recheck(comparison, output, 2, 30, hash_seed_start=42, resume=True)
                evidence = output / "run-3/seed.json"
                seed = json.loads(evidence.read_text())
                seed["probe"] += 1
                evidence.write_text(json.dumps(seed))
                with self.assertRaisesRegex(ValueError, "hash probe"):
                    recheck(comparison, output, 2, 30, hash_seed_start=41, verify_only=True)

    def test_order_isolation_replays_report_order_and_keeps_two_required_cases(self):
        import os
        import sys
        from unittest.mock import patch

        from scripts.isolate_test_order import isolate
        from scripts.recheck_subtests import run_selected

        root = Path.cwd()
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            Path("config").mkdir()
            Path("config/ci-core-tests.txt").write_text("test_state_leak")
            Path("pyproject.toml").touch()
            Path("uv.lock").touch()
            Path("tests").mkdir()
            Path("tests/test_state_leak.py").write_text(
                "import unittest\n"
                "state=[]\n"
                "class Probe(unittest.TestCase):\n"
                "    def test_b(self): state.append('b')\n"
                "    def test_a(self): state.append('a')\n"
                "    def test_noise(self): pass\n"
                "    def test_target(self):\n"
                "        with self.subTest(case=1):\n"
                "            self.assertNotEqual(state,['b','a'])\n"
            )
            names = ["test_state_leak.Probe.test_" + name for name in ("b", "noise", "a", "target")]
            paths = os.pathsep.join([str(root), str(root / "src"), str(Path("tests").resolve())])
            with (
                patch.dict(os.environ, PYTHONPATH=paths),
                patch("sys.path", [str(Path("tests").resolve()), *sys.path]),
            ):
                self.addCleanup(sys.modules.pop, "test_state_leak", None)
                run_selected(names, Path("source"), ordered=True)
                result = isolate(
                    Path("source/tests.json"),
                    names[-1],
                    names[-1] + " (case=1)",
                    Path("out"),
                    41,
                    12,
                    30,
                    control_seeds=2,
                )
            self.assertEqual(result["status"], "confirmed")
            self.assertEqual(result["reduced_prefix"], [names[0], names[2]])
            self.assertTrue(result["search_complete"])
            self.assertEqual(
                [r["outcome"] for r in result["trials"][-5:]],
                ["passed", "reproduced", "passed", "passed", "passed"],
            )
            controls = result["order_controls"]
            self.assertEqual(controls["valid_seeds"], 2)
            self.assertEqual(
                [row["conclusion"] for row in controls["variants"]], ["passed_after_change"] * 3
            )
            self.assertEqual(result["trials"][-1]["prefix"], [names[2], names[0]])

    def test_order_controls_require_complete_and_valid_seed_batches(self):
        from scripts.isolate_test_order import order_controls

        def trial(prefix, seed):
            if seed == 42:
                return "passed"
            if prefix == ["a"]:
                return "different_failure"
            return "reproduced" if "b" in prefix else "passed"

        report = order_controls(["a", "b"], [41, 42], 10, trial)
        self.assertEqual(report["valid_seeds"], 1)
        self.assertEqual(report["variants"][1]["inconclusive"], 1)
        self.assertTrue(
            all(item["conclusion"] == "insufficient_evidence" for item in report["variants"])
        )
        limited = order_controls(["a", "b"], [41, 42], 9, trial)
        self.assertEqual(limited["completed_seeds"], 1)
        self.assertEqual(limited["variants"][0]["conclusion"], "insufficient_evidence")
        single = order_controls(["b"], [41], 2, trial)
        self.assertEqual(single["variants"][0]["conclusion"], "passed_after_change")

    def test_permutation_search_reuses_controls_and_finds_order_constraints(self):
        from scripts.isolate_test_order import explore_orders, order_controls

        def trial(order, seed):
            if len(order) == 3 and order.index("a") < order.index("c"):
                return "reproduced"
            return "passed"

        prefix = ["a", "b", "c"]
        controls = order_controls(prefix, [41, 42], 14, trial)
        self.assertTrue(
            all(
                item["conclusion"] == "failure_persisted"
                for item in controls["variants"]
                if item["operation"] == "swap"
            )
        )
        report = explore_orders(prefix, controls, 6, trial)
        self.assertTrue(report["complete"])
        self.assertEqual(report["additional_trials"], 6)
        self.assertEqual((report["reproduced_orders"], report["passed_orders"]), (3, 3))
        (pair,) = report["adjacent_contrasts"]
        self.assertEqual((pair["before"], pair["after"]), ("a", "c"))
        self.assertTrue(pair["consistent_in_all_reproductions"])
        self.assertEqual(len(pair["failing_orders"]), 2)
        limited = explore_orders(prefix, controls, 3, trial)
        self.assertFalse(limited["complete"])
        self.assertEqual(limited["tested_orders"], 4)
        self.assertEqual(limited["additional_trials"], 2)

    def test_permutation_search_excludes_mixed_and_inconclusive_orders(self):
        from scripts.isolate_test_order import explore_orders, order_controls

        prefix = ["a", "b", "c"]

        def trial(order, seed):
            if order == prefix:
                return "reproduced"
            if order == ["a", "c", "b"] and seed == 41:
                return "passed"
            if order == ["a", "c", "b"]:
                return "reproduced"
            return "different_failure" if len(order) == 3 else "passed"

        report = explore_orders(prefix, order_controls(prefix, [41, 42], 14, trial), 6, trial)
        self.assertEqual(report["adjacent_contrasts"], [])
        self.assertEqual(report["passed_orders"], 0)
        self.assertEqual(
            {item["verdict"] for item in report["orders"]}, {"mixed", "inconclusive", "reproduced"}
        )

    def test_order_challenge_rejects_spurious_rules_on_disjoint_orders(self):
        from scripts.isolate_test_order import challenge_orders, explore_orders, order_controls

        prefix = list("abcd")

        def trial(order, seed):
            return (
                "reproduced"
                if len(order) == 4 and order.index("a") < order.index("c")
                else "passed"
            )

        discovery = explore_orders(prefix, order_controls(prefix, [41, 42], 18, trial), 2, trial)
        checked = challenge_orders(discovery, 38, trial)
        initial = {tuple(row["order"]) for row in discovery["orders"]}
        new = {tuple(row["order"]) for row in checked["orders"]}
        self.assertTrue(initial.isdisjoint(new))
        self.assertEqual(len(initial | new), 24)
        self.assertEqual(checked["trials"], 38)
        rules = {(row["before"], row["after"]): row for row in checked["rules"]}
        self.assertEqual(rules["a", "c"]["status"], "supported")
        for pair in (("a", "d"), ("b", "d")):
            self.assertEqual(rules[pair]["status"], "refuted")
            self.assertTrue(rules[pair]["counterexample_indices"])
        limited = challenge_orders(discovery, 1, trial)
        self.assertEqual(limited["trials"], 0)
        self.assertEqual(limited["status"], "insufficient_budget")
        mixed = challenge_orders(
            discovery, 38, lambda order, seed: "passed" if seed == 41 else "reproduced"
        )
        self.assertTrue(all(row["status"] == "insufficient_evidence" for row in mixed["rules"]))

    def test_compound_rules_require_disjoint_validation_and_all_truth_patterns(self):
        from scripts.isolate_test_order import challenge_orders, explore_orders, order_controls

        prefix = list("abcd")
        for operator, predicate in (("and", all), ("or", any)):

            def trial(order, seed, predicate=predicate):
                if len(order) < 4:
                    return "passed"
                conditions = (
                    order.index("a") < order.index("b"),
                    order.index("c") < order.index("d"),
                )
                return "reproduced" if predicate(conditions) else "passed"

            discovery = explore_orders(prefix, order_controls(prefix, [1, 2], 18, trial), 2, trial)
            result = challenge_orders(discovery, 38, trial, compound=True)
            supported = [row for row in result["compound_rules"] if row["status"] == "supported"]
            self.assertEqual(len(supported), 1)
            self.assertEqual(supported[0]["operator"], operator)
            self.assertEqual(supported[0]["conditions"], [["a", "b"], ["c", "d"]])
            self.assertEqual(supported[0]["tested_patterns"], 4)
            self.assertEqual(sum(supported[0]["matched"].values()), 19)
            limited = challenge_orders(discovery, 6, trial, compound=True)
            self.assertFalse(any(row["status"] == "supported" for row in limited["compound_rules"]))

    def test_compound_rules_cover_reversed_conditions_and_uncertain_evidence(self):
        from scripts.isolate_test_order import evaluate_rule, fit_compound_rules

        pairs = [("a", "b"), ("d", "c")]
        rows = []
        positions = []
        for order in ("abcd", "abdc", "bacd", "badc"):
            pos = {name: i for i, name in enumerate(order)}
            failed = pos["a"] < pos["b"] or pos["d"] < pos["c"]
            positions.append((pos, failed))
            rows.append({"order": order, "verdict": "reproduced" if failed else "passed"})
        self.assertIn(("or", *pairs), fit_compound_rules(list("abcd"), positions))
        rows.append({"order": "adbc", "verdict": "mixed"})
        self.assertEqual(evaluate_rule(rows, "or", pairs)["status"], "insufficient_evidence")
        rows[-1]["verdict"] = "passed"
        self.assertEqual(evaluate_rule(rows, "or", pairs)["counterexample_indices"], [4])

    def test_adaptive_challenge_preserves_rules_with_fewer_trials(self):
        from scripts.isolate_test_order import challenge_orders, explore_orders, order_controls

        for predicate in (all, any):

            def trial(order, seed, predicate=predicate):
                if len(order) != 4:
                    return "passed"
                return (
                    "reproduced"
                    if predicate(
                        [order.index("a") < order.index("b"), order.index("c") < order.index("d")]
                    )
                    else "passed"
                )

            prefix = list("abcd")
            discovery = explore_orders(
                prefix, order_controls(prefix, [41, 42], 18, trial), 2, trial
            )
            full = challenge_orders(discovery, 38, trial, compound=True)
            adaptive = challenge_orders(discovery, 38, trial, compound=True, adaptive=True)
            self.assertEqual(adaptive["stop_reason"], "no_new_contrast")
            self.assertLess(adaptive["trials"], full["trials"])
            self.assertEqual(
                [r["status"] for r in adaptive["compound_rules"]],
                [r["status"] for r in full["compound_rules"]],
            )
            known = {tuple(r["order"]) for r in discovery["orders"]}
            for row in adaptive["orders"]:
                self.assertNotIn(tuple(row["order"]), known)
                known.add(tuple(row["order"]))
            self.assertEqual(adaptive["selection_steps"][-1]["rules_after"], 1)
            partial = challenge_orders(discovery, 3, trial, compound=True, adaptive=True)
            self.assertEqual(partial["trials"], 2)
            self.assertEqual(partial["stop_reason"], "budget")
            self.assertFalse(any(row["status"] == "supported" for row in partial["compound_rules"]))
            mixed = challenge_orders(
                discovery,
                4,
                lambda order, seed: "passed" if seed == 41 else "reproduced",
                compound=True,
                adaptive=True,
            )
            self.assertTrue(
                all(
                    step["rules_before"] == step["rules_after"] for step in mixed["selection_steps"]
                )
            )

    def test_audit_unseen_orders_finds_hidden_exception(self):
        from scripts.isolate_test_order import audit_orders

        discovery = {"orders": [{"order": list("abc")}], "seeds": [41, 42]}
        challenge = {
            "orders": [{"order": list("bac")}],
            "rules": [{"before": "b", "after": "c", "status": "refuted"}],
            "compound_rules": [
                {"operator": "and", "conditions": [["a", "b"], ["b", "c"]], "status": "supported"}
            ],
        }
        calls = []

        def trial(order, seed):
            calls.append(("".join(order), seed))
            return "reproduced" if order == list("cab") else "passed"

        report = audit_orders(discovery, challenge, 99, 7, trial)
        self.assertEqual(report["population"], 4)
        self.assertEqual(report["remaining"], 0)
        self.assertEqual(report["trials"], 8)
        self.assertCountEqual(
            calls, [(o, s) for o in ("acb", "bca", "cab", "cba") for s in (41, 42)]
        )
        (rule,) = report["rules"]
        self.assertEqual(rule["status"], "refuted")
        self.assertNotIn("counterexamples_upper_95", rule)
        (index,) = rule["counterexample_indices"]
        self.assertEqual(report["orders"][index]["order"], list("cab"))
        self.assertEqual(challenge["compound_rules"][0]["status"], "supported")

    def test_audit_sampling_and_seed_disagreement(self):
        from scripts.isolate_test_order import audit_orders

        discovery = {"orders": [{"order": list("abc")}], "seeds": [41, 42]}
        challenge = {"orders": [], "rules": [{"before": "a", "after": "b", "status": "supported"}]}

        def trial(order, seed):
            return "reproduced" if order.index("a") < order.index("b") else "passed"

        first = audit_orders(discovery, challenge, 5, 8, trial)
        self.assertEqual(first, audit_orders(discovery, challenge, 4, 8, trial) | {"budget": 5})
        self.assertEqual(first["trials"], 4)
        self.assertEqual(first["remaining"], 3)
        self.assertEqual(first["rules"][0]["status"], "all_sampled_matched")
        self.assertEqual(first["rules"][0]["counterexamples_upper_95"], 3)
        mixed = audit_orders(
            discovery, challenge, 4, 8, lambda order, seed: "passed" if seed == 41 else "reproduced"
        )
        self.assertEqual(mixed["rules"][0]["status"], "inconclusive")
        self.assertNotIn("counterexamples_upper_95", mixed["rules"][0])

    def test_audit_skips_without_evidence_or_capacity(self):
        from scripts.isolate_test_order import audit_orders

        discovery = {"orders": [{"order": list("ab")}], "seeds": [41, 42]}
        challenge = {"orders": [], "rules": []}

        def check(expected):
            report = audit_orders(
                discovery, challenge, 1, 0, lambda *_: self.fail("unexpected trial")
            )
            self.assertEqual(report["status"], expected)
            self.assertEqual(report["trials"], 0)

        check("no_supported_rules")
        challenge["rules"].append({"before": "a", "after": "b", "status": "supported"})
        check("insufficient_budget")
        challenge["orders"].append({"order": list("ba")})
        check("no_unseen_orders")

    def test_missed_order_limit_exact_boundary(self):
        from scripts.isolate_test_order import missed_order_limit

        self.assertEqual(missed_order_limit(15, 6), 4)
        self.assertEqual(missed_order_limit(20, 19), 1)
        self.assertEqual(missed_order_limit(21, 20), 0)
        self.assertEqual(missed_order_limit(5040, 5040), 0)

    def test_repair_hidden_trigger_on_disjoint_holdout(self):
        from scripts.isolate_test_order import repair_orders

        def trial(order, seed):
            a, l, m, s = (order.index(k) for k in "alms")
            return "reproduced" if (a < l and m < s) or (l < m and s < a) else "passed"

        def rows(names):
            return [{"order": list(o), "verdict": trial(o, 41)} for o in names.split()]

        discovery = {"seeds": [41, 42], "orders": rows("alms lams amls alsm smla")}
        challenge = {"orders": rows("amsl aslm lasm lmas")}
        audit = {
            "orders": rows("slma mlas slam smal asml mals"),
            "rules": [
                {"operator": "and", "conditions": [["a", "l"], ["m", "s"]], "status": "refuted"}
            ],
        }
        report = repair_orders(discovery, challenge, audit, 19, 1, trial)
        (patch,) = report["rules"]
        self.assertEqual(patch["status"], "improved")
        self.assertCountEqual(patch["when_all"], [["l", "m"], ["s", "a"]])
        self.assertEqual(patch["training_errors_fixed"], 2)
        self.assertEqual(patch["minimal_candidates"], 1)
        self.assertEqual(len(patch["baseline_errors"]), 4)
        self.assertEqual(patch["repaired_errors"], [])
        self.assertEqual(report["trials"], 18)
        self.assertEqual(
            len(
                {
                    tuple(row["order"])
                    for phase in (discovery, challenge, audit, report)
                    for row in phase["orders"]
                }
            ),
            24,
        )
        self.assertEqual(
            repair_orders(discovery, challenge, audit, 1, 1, trial)["status"], "insufficient_budget"
        )
        audit["orders"].extend(report["orders"])
        exhausted = repair_orders(discovery, challenge, audit, 18, 1, trial)
        self.assertEqual(exhausted["status"], "no_unseen_orders")
        self.assertEqual(exhausted["rules"][0]["status"], "untested")

    def test_repair_suppresses_false_alarm_and_detects_regression(self):
        from scripts.isolate_test_order import fit_exception, validate_exception

        base = {"operator": "single", "conditions": [["a", "b"]]}
        rows = [
            {"order": list("abc"), "verdict": "reproduced"},
            {"order": list("acb"), "verdict": "passed"},
        ]
        patch = fit_exception(base, rows)
        self.assertEqual(patch["override"], "passed")
        self.assertEqual(patch["when_all"], [["c", "b"]])
        self.assertEqual(validate_exception(base, patch, rows[:1])["status"], "inconclusive")
        fresh = [{"order": list("cab"), "verdict": "reproduced"}]
        evidence = validate_exception(base, patch, fresh)
        self.assertEqual(evidence["regression_indices"], [0])
        self.assertEqual(evidence["status"], "refuted")
        fresh[0]["verdict"] = "passed"
        self.assertEqual(validate_exception(base, patch, fresh)["status"], "improved")
        fresh.append({"order": list("bac"), "verdict": "mixed"})
        self.assertEqual(validate_exception(base, patch, fresh)["status"], "inconclusive")

    def test_repair_rejects_opposite_errors_and_excludes_unstable_history(self):
        from scripts.isolate_test_order import repair_orders

        discovery = {"seeds": [41, 42], "orders": [{"order": list("abc"), "verdict": "reproduced"}]}
        challenge = {"orders": [{"order": list("cab"), "verdict": "mixed"}]}
        audit = {
            "orders": [
                {"order": list("acb"), "verdict": "passed"},
                {"order": list("bac"), "verdict": "reproduced"},
            ],
            "rules": [{"operator": "single", "conditions": [["a", "b"]], "status": "refuted"}],
        }
        report = repair_orders(discovery, challenge, audit, 6, 1, lambda *_: self.fail())
        self.assertEqual(report["status"], "no_fit")
        audit["orders"].pop()
        report = repair_orders(discovery, challenge, audit, 6, 1, lambda *_: "passed")
        self.assertEqual(report["excluded_unstable"], 1)
        self.assertEqual(report["population"], 3)
        self.assertNotIn(list("cab"), [row["order"] for row in report["orders"]])
        audit["rules"].clear()
        self.assertEqual(
            repair_orders(discovery, challenge, audit, 6, 1, lambda *_: self.fail())["status"],
            "no_refuted_rules",
        )

    def test_repair_requires_consensus_on_ambiguous_exceptions(self):
        from scripts.isolate_test_order import fit_exception, validate_exception

        base = {"operator": "single", "conditions": [["a", "b"]]}
        patch = fit_exception(
            base,
            [
                {"order": list("abc"), "verdict": "reproduced"},
                {"order": list("cab"), "verdict": "passed"},
            ],
        )
        self.assertEqual(patch["minimal_candidates"], 2)
        self.assertCountEqual(patch["when_all"], [["c", "a"], ["c", "b"]])
        report = validate_exception(base, patch, [{"order": list("acb"), "verdict": "reproduced"}])
        self.assertEqual(report["regression_indices"], [])
        self.assertEqual(report["status"], "inconclusive")
