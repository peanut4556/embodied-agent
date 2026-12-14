"""Run the explicit CI test manifest and persist structured unittest outcomes."""

import argparse
import hashlib
import html
import json
import re
import sys
import time
import traceback
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from embodied_agent.ci_progress import ProgressJournal


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def load_suite(manifest):
    with Path(manifest).open("rb") as stream:
        data = stream.read(65537)
    raw = data.decode("utf-8")
    if len(data) > 65536:
        raise ValueError("manifest exceeds 64 KiB byte limit")
    names = raw.split()
    if (
        not names
        or len(names) > 256
        or len(names) != len(set(names))
        or any(re.fullmatch(r"test_[a-z0-9_]+", name) is None for name in names)
    ):
        raise ValueError("manifest requires unique test module names")
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    inventory = []
    owners = {}
    ordered_ids = []
    for name in names:
        module_suite = loader.loadTestsFromName(name)
        if loader.errors:
            raise ValueError(f"module could not be loaded: {name}\n" + "\n".join(loader.errors))
        if module_suite.countTestCases() == 0:
            raise ValueError(f"module contains no test cases: {name}")
        ids = list(test_ids(module_suite))
        if len(ids) != module_suite.countTestCases():
            raise ValueError(f"inconsistent test enumeration: {name}")
        for identity in ids:
            if not isinstance(identity, str) or not identity:
                raise ValueError("nonempty string test ID required")
            if identity in owners:
                raise ValueError(f"duplicate test ID {identity}: {owners[identity]} and {name}")
            owners[identity] = name
        ordered_ids.extend(ids)
        inventory.append({"module": name, "test_count": len(ids), "test_ids": ids})
        suite.addTests(module_suite)
    suite.ci_inventory = {
        "schema": 1,
        "manifest_sha256": hashlib.sha256(data).hexdigest(),
        "python": sys.version,
        "modules": inventory,
        "planned_tests": suite.countTestCases(),
        "test_ids_sha256": hashlib.sha256(
            json.dumps(ordered_ids, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    return suite


class TimedResult(unittest.TextTestResult):
    """Time each top-level test, including setup/teardown and its subtests."""

    def __init__(self, *args, progress=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.progress = progress
        self.timings = []
        self.successful_subtests = Counter()
        self.skipped_cases = 0
        self._current_test = None

    def startTest(self, test):
        super().startTest(test)
        self._started_at = time.monotonic()
        self._current_test = test
        if self.progress is not None:
            self.progress.record("case_started", test=test.id())

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is None:
            self.successful_subtests[test.id(), subtest.id()] += 1

    def addSkip(self, test, reason):
        if test is self._current_test:
            self.skipped_cases += 1
        super().addSkip(test, reason)

    def stopTest(self, test):
        self.timings.append({"test": test.id(), "duration_s": time.monotonic() - self._started_at})
        super().stopTest(test)
        if self.progress is not None:
            self.progress.record("case_finished", test=test.id())


def xml_text(value):
    """Replace characters forbidden by XML 1.0, including lone surrogates."""
    return re.sub(
        r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "\ufffd", str(value)
    )


def normalize_junit_outcomes(case):
    """Use one outcome per parent case, retaining every recorded event as text."""
    outcomes = [child for child in case if child.tag in ("error", "failure", "skipped")]
    if len(outcomes) < 2:
        return
    kind = next(
        tag for tag in ("error", "failure", "skipped") if any(node.tag == tag for node in outcomes)
    )
    details = []
    for node in outcomes:
        details.append(f"[{node.tag}] {node.get('message', '')}\n{node.text or ''}")
        case.remove(node)
    combined = ET.SubElement(
        case, kind, message=f"{len(outcomes)} recorded outcomes; classified as {kind}"
    )
    combined.text = "\n\n".join(details)


def write_junit(output, result=None, *, policy_issues=(), runner_error=None):
    """Export top-level cases; fixture and policy failures remain explicit."""
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="core")
    cases = {}

    def case(identity, duration=0):
        if identity not in cases:
            classname, _, name = identity.rpartition(".")
            cases[identity] = ET.SubElement(
                suite,
                "testcase",
                classname=xml_text(classname),
                name=xml_text(name or identity),
                time=f"{duration:.6f}",
            )
        return cases[identity]

    def outcome(test, kind, message, detail=""):
        # unittest subtests expose their parent; keep CI counts at top-level cases.
        identity = getattr(test, "test_case", test).id()
        node = ET.SubElement(case(identity), kind, message=xml_text(message))
        node.text = xml_text(detail)

    if result is not None:
        for row in result.timings:
            case(row["test"], row["duration_s"])
        for test, trace in result.failures:
            outcome(test, "failure", test.id(), trace)
        for test, trace in result.errors:
            outcome(test, "error", test.id(), trace)
        for test, reason in result.skipped:
            outcome(test, "skipped", reason)
        for test, trace in result.expectedFailures:
            outcome(test, "skipped", "expected failure", trace)
        for test in result.unexpectedSuccesses:
            outcome(test, "failure", "unexpected success")
    if policy_issues:
        policy = ET.SubElement(root, "testsuite", name="ci-policy")
        for issue in policy_issues:
            item = ET.SubElement(policy, "testcase", classname="ci.policy", name=issue, time="0")
            ET.SubElement(item, "failure", message=issue)
    if runner_error is not None:
        item = ET.SubElement(
            suite, "testcase", classname="ci.runner", name=runner_error["phase"], time="0"
        )
        node = ET.SubElement(item, "error", message=xml_text(runner_error["cause_type"]))
        node.text = xml_text(runner_error["traceback"])
    totals = {key: 0 for key in ("tests", "failures", "errors", "skipped")}
    elapsed = 0.0
    for group in root:
        counts = {"tests": len(group), "failures": 0, "errors": 0, "skipped": 0}
        duration = sum(float(item.get("time")) for item in group)
        for item in group:
            normalize_junit_outcomes(item)
            for kind, key in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
                counts[key] += item.find(kind) is not None
        group.attrib.update({key: str(value) for key, value in counts.items()})
        group.set("time", f"{duration:.6f}")
        for key in totals:
            totals[key] += counts[key]
        elapsed += duration
    root.attrib.update({key: str(value) for key, value in totals.items()})
    root.set("time", f"{elapsed:.6f}")
    ET.indent(root)
    ET.ElementTree(root).write(Path(output) / "junit.xml", encoding="utf-8", xml_declaration=True)


def run_suite(suite, output, *, max_skips=0):
    _validate_max_skips(max_skips)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    return _run_suite(suite, output, max_skips=max_skips)


def _validate_max_skips(value):
    if type(value) is not int or value < 0:
        raise ValueError("max_skips must be a nonnegative integer")


def _run_suite(suite, output, *, max_skips=0):
    planned = list(test_ids(suite)) if hasattr(suite, "ci_inventory") else None
    started = time.monotonic()
    progress = ProgressJournal(output / "progress.jsonl")
    progress.record("suite_started")

    def result_factory(*args, **kwargs):
        return TimedResult(*args, progress=progress, **kwargs)

    result = unittest.TextTestRunner(verbosity=2, resultclass=result_factory).run(suite)
    progress.record("suite_finished")
    policy_issues = []
    inventory_matches = None if planned is None else planned == [r["test"] for r in result.timings]
    if inventory_matches is False:
        policy_issues.append("execution_inventory_mismatch")
    non_skipped = result.testsRun - result.skipped_cases
    if non_skipped == 0:
        policy_issues.append("no_non_skipped_test_cases")
    if len(result.skipped) > max_skips:
        policy_issues.append("skip_budget_exceeded")
    report = {
        "schema": 1,
        "successful": result.wasSuccessful() and not policy_issues,
        "unittest_successful": result.wasSuccessful(),
        "execution_inventory_matches": inventory_matches,
        "policy": {"max_skips": max_skips, "issues": policy_issues},
        "non_skipped_test_cases": non_skipped,
        "tests_run": result.testsRun,
        "duration_s": time.monotonic() - started,
        "failures": [
            {"test": t.id(), "parent_test": getattr(t, "test_case", t).id(), "traceback": trace}
            for t, trace in result.failures
        ],
        "errors": [
            {"test": t.id(), "parent_test": getattr(t, "test_case", t).id(), "traceback": trace}
            for t, trace in result.errors
        ],
        "skipped": [
            {"test": t.id(), "parent_test": getattr(t, "test_case", t).id(), "reason": reason}
            for t, reason in result.skipped
        ],
        "expected_failures": [
            {"test": t.id(), "parent_test": getattr(t, "test_case", t).id(), "traceback": trace}
            for t, trace in result.expectedFailures
        ],
        "unexpected_successes": [t.id() for t in result.unexpectedSuccesses],
        "successful_subtests": [
            {"parent_test": parent, "test": child, "count": count}
            for (parent, child), count in sorted(result.successful_subtests.items())
        ],
        "test_timings": result.timings,
        "slowest_tests": sorted(result.timings, key=lambda r: (-r["duration_s"], r["test"]))[:10],
    }
    (output / "tests.json").write_text(json.dumps(report, indent=2) + "\n")
    write_junit(output, result, policy_issues=policy_issues)
    lines = [
        "## Core regression results",
        "",
        f"Result: {'PASS' if report['successful'] else 'FAIL'}",
        "",
        (
            f"Tests: {result.testsRun}; failures: {len(result.failures)}; "
            f"errors: {len(result.errors)}; skipped: {len(result.skipped)}; "
            f"unexpected successes: {len(result.unexpectedSuccesses)}."
        ),
        "",
        "Detailed test identifiers and tracebacks are in tests.json; JUnit consumers can use junit.xml.",
    ]
    lines.extend(
        [
            "",
            "Policy issues: " + (", ".join(policy_issues) or "none"),
            f"Skip budget: {max_skips}; non-skipped test cases: {non_skipped}.",
        ]
    )
    lines.extend(["", "### Slowest completed tests", ""])
    for row in report["slowest_tests"]:
        lines.append(f"- {row['duration_s']:.3f} s — <code>{html.escape(row['test'])}</code>")
    (output / "summary.md").write_text("\n".join(lines) + "\n")
    progress.record("reports_complete", successful=report["successful"])
    return report


def run_manifest(manifest, output, *, max_skips=0):
    """Reserve a fresh directory before loading tests; never overwrite old evidence."""
    _validate_max_skips(max_skips)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    phase = "load"
    try:
        suite = load_suite(manifest)
        (output / "test-inventory.json").write_text(json.dumps(suite.ci_inventory, indent=2) + "\n")
        phase = "execute_or_report"
        return 0 if _run_suite(suite, output, max_skips=max_skips)["successful"] else 1
    except Exception as exc:  # noqa: BLE001 - runner boundary records all ordinary failures
        # Ordinary unittest failures already appear in tests.json. This records
        # runner-level exceptions; forced exits and KeyboardInterrupt propagate.
        report = {
            "schema": 1,
            "successful": False,
            "phase": phase,
            "cause_type": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
        (output / "runner-error.json").write_text(json.dumps(report, indent=2) + "\n")
        write_junit(output, runner_error=report)
        (output / "summary.md").write_text(
            "## Core regression results\n\nResult: RUNNER ERROR\n\n"
            "The suite did not complete normally. See runner-error.json and the job log.\n"
        )
        return 3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="config/ci-core-tests.txt")
    parser.add_argument("--output", required=True)
    parser.add_argument("--max-skips", type=int, default=0)
    args = parser.parse_args()
    if args.max_skips < 0:
        parser.error("--max-skips must be nonnegative")
    return run_manifest(args.manifest, args.output, max_skips=args.max_skips)


if __name__ == "__main__":
    raise SystemExit(main())
