"""Repeat manifest tests with observed fail/pass/fail subtests in fresh Python processes."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from embodied_agent.ci_artifact_io import read_artifact
from embodied_agent.ci_comparison import (
    compare_many,
    failure_events,
    load_report,
    negative_event_counts,
    skip_records,
    success_event_counts,
)
from embodied_agent.recovery_json import parse_recovery_json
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


def recheck(comparison, output, attempts, timeout, *, resume=False, verify_only=False):
    import fcntl

    if not (resume or verify_only):
        output.mkdir(parents=True, exist_ok=False)
    descriptor = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run_locked(comparison, output, attempts, timeout, resume, verify_only)
    finally:
        os.close(descriptor)


def record_attempt(summary, targets, folder, index):
    if folder.is_symlink():
        raise ValueError("linked attempt directory")
    report, digest = load_report(folder / "tests.json")
    if "successful_subtests" not in report:
        raise ValueError("missing success evidence")
    summary["attempts"].append(
        {"run": index, "folder": folder.name, "successful": report["successful"], "sha256": digest}
    )
    for result, row in zip(summary["targets"], observations(report, targets), strict=True):
        result["runs"].append(row)
        result["outcome"] = classify(result["runs"])


def restore(summary, targets, output):
    saved = parse_recovery_json(read_artifact(output / "recheck.json").decode("utf-8"))
    if not isinstance(saved, dict) or not isinstance(saved.get("attempts"), list):
        raise TypeError("invalid recheck checkpoint")
    attempts = saved["attempts"]
    if len(attempts) > summary["planned_attempts"]:
        raise ValueError("too many attempts")
    for index, attempt in enumerate(attempts, 1):
        name = attempt.get("folder") if isinstance(attempt, dict) else None
        if not isinstance(name, str) or not re.fullmatch(rf"run-{index}(-retry-[0-9]+)?", name):
            raise ValueError("invalid attempt directory")
        record_attempt(summary, targets, output / name, index)
    if not targets:
        if attempts:
            raise ValueError("unexpected attempts without targets")
    elif saved.get("status") == "incomplete":
        if len(attempts) == summary["planned_attempts"] or not isinstance(saved.get("error"), str):
            raise ValueError("invalid interrupted attempt")
        summary.update(status="incomplete", failed_attempt=len(attempts) + 1, error=saved["error"])
    elif len(attempts) == summary["planned_attempts"] and saved.get("status") == "completed":
        summary["status"] = "completed"
    if json.dumps(saved, sort_keys=True) != json.dumps(summary, sort_keys=True):
        raise ValueError("checkpoint inputs, targets or recorded evidence disagree")


def run_locked(comparison, output, attempts, timeout, resume, verify_only):
    targets = sorted(
        {
            (item["parent_test"], item["test"])
            for item in comparison["subtest_recurrences"]
            if item["all_intervening_runs_passed"]
        }
    )
    parents = sorted({parent for parent, _ in targets})
    results = [{"parent_test": parent, "test": test, "runs": []} for parent, test in targets]
    summary = {
        "schema": 2,
        "baseline_sha256": comparison.get("baseline_sha256", []),
        "current_sha256": comparison.get("current_sha256"),
        "manifest_sha256": hashlib.sha256(
            Path("config/ci-core-tests.txt").read_bytes()
        ).hexdigest(),
        "status": "running" if targets else "no_candidates",
        "planned_attempts": attempts,
        "parents": parents,
        "targets": results,
        "attempts": [],
    }
    path = output / "recheck.json"

    def save():
        with tempfile.NamedTemporaryFile(mode="w", dir=output, delete=False) as temp:
            json.dump(summary, temp, indent=2)
            temp.write("\n")
        Path(temp.name).replace(path)

    if resume or verify_only:
        restore(summary, targets, output)
        if verify_only:
            print(
                json.dumps(
                    {
                        "verified": True,
                        "status": summary["status"],
                        "completed_attempts": len(summary["attempts"]),
                    }
                )
            )
            return 0
    else:
        save()
    if not targets:
        return 0
    if summary["status"] == "incomplete":
        summary.pop("error")
        summary.pop("failed_attempt")
        summary["status"] = "running"
    for index in range(len(summary["attempts"]) + 1, attempts + 1):
        folder = output / f"run-{index}"
        retry = 0
        while os.path.lexists(folder) or os.path.lexists(folder.with_suffix(".log")):
            retry += 1
            folder = output / f"run-{index}-retry-{retry}"
        try:
            with folder.with_suffix(".log").open("x") as log:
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
            record_attempt(summary, targets, folder, index)
        except (subprocess.SubprocessError, OSError, TypeError, ValueError) as exc:
            summary.update(status="incomplete", failed_attempt=index, error=str(exc))
            save()
            return 3
        save()
    if summary["status"] != "completed":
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--resume", action="store_true")
    modes.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not 2 <= args.attempts <= 20 or args.timeout < 1:
        parser.error("expected 2–20 attempts and a positive timeout in seconds")
    try:
        comparison = compare_many(args.baseline, args.current)
        return recheck(
            comparison,
            args.output,
            args.attempts,
            args.timeout,
            resume=args.resume,
            verify_only=args.verify_only,
        )
    except (OSError, ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
