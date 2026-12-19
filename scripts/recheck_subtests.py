"""Repeat manifest tests with observed fail/pass/fail subtests in fresh Python processes."""

import argparse
import json
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from embodied_agent.ci_comparison import (
    compare_many,
    failure_events,
    load_report,
    negative_event_counts,
    skip_records,
    success_event_counts,
)
from scripts.run_core_ci import load_suite, run_suite


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def run_selected(parents, output):
    suite = load_suite("config/ci-core-tests.txt")
    selected = [case for case in cases(suite) if case.id() in parents]
    missing = parents - {case.id() for case in selected}
    if missing:
        raise ValueError(f"Tests absent from current core manifest: {sorted(missing)}")
    run_suite(unittest.TestSuite(selected), output)


def worker():
    run_selected(set(json.load(sys.stdin)), Path(sys.argv[1]))


def observations(report, targets):
    negatives = negative_event_counts(failure_events(report))
    successes = success_event_counts(report)
    skips = Counter()
    for (parent, test, _reason), count in skip_records(report).items():
        skips[parent, test] += count
    for key in targets:
        yield {
            "successes": successes.get(key, 0),
            "skips": skips[key],
            "failures": negatives[(*key, "failures")],
            "errors": negatives[(*key, "errors")],
        }


def classify(rows):
    failed = any(row["failures"] or row["errors"] for row in rows)
    passed = any(
        row["successes"] and not (row["skips"] or row["failures"] or row["errors"]) for row in rows
    )
    if failed:
        return "pass_and_failure" if passed else "failure_observed"
    return (
        "success_only"
        if all(row["successes"] and not row["skips"] for row in rows)
        else "inconclusive"
    )


def recheck(comparison, output, attempts, timeout):
    targets = sorted(
        {
            (item["parent_test"], item["test"])
            for item in comparison["subtest_recurrences"]
            if item["all_intervening_runs_passed"]
        }
    )
    parents = sorted({parent for parent, _ in targets})
    output.mkdir(parents=True, exist_ok=False)
    results = [{"parent_test": parent, "test": test, "runs": []} for parent, test in targets]
    summary = {
        "schema": 1,
        "status": "running" if targets else "no_candidates",
        "planned_attempts": attempts,
        "parents": parents,
        "targets": results,
        "attempts": [],
    }
    path = output / "recheck.json"

    def save():
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(summary, indent=2) + "\n")
        temp.replace(path)

    save()
    if not targets:
        return 0
    for index in range(1, attempts + 1):
        folder = output / f"run-{index}"
        try:
            with (output / f"run-{index}.log").open("w") as log:
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "from scripts.recheck_subtests import worker; worker()",
                        str(folder),
                    ],
                    input=json.dumps(parents),
                    text=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=True,
                )
            report, digest = load_report(folder / "tests.json")
        except (subprocess.SubprocessError, OSError, TypeError, ValueError) as exc:
            summary.update(status="incomplete", failed_attempt=index, error=str(exc))
            save()
            return 3
        summary["attempts"].append(
            {"run": index, "successful": report["successful"], "sha256": digest}
        )
        for result, row in zip(results, observations(report, targets), strict=True):
            result["runs"].append(row)
            result["outcome"] = classify(result["runs"])
        save()
    summary["status"] = "completed"
    save()
    return int(
        any(not attempt["successful"] for attempt in summary["attempts"])
        or any(result["outcome"] != "success_only" for result in results)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="append", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if not 2 <= args.attempts <= 20 or args.timeout < 1:
        parser.error("expected 2–20 attempts and a positive timeout in seconds")
    try:
        comparison = compare_many(args.baseline, args.current)
        return recheck(comparison, args.output, args.attempts, args.timeout)
    except (OSError, ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
