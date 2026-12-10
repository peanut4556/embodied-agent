"""Compare validated core test reports; timing changes are advisory observations."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from embodied_agent.ci_artifact_io import read_artifact
from embodied_agent.ci_report_validation import validate_report
from embodied_agent.recovery_json import parse_recovery_json


def load_report(path):
    raw = read_artifact(path)
    report = parse_recovery_json(raw.decode("utf-8"))
    if not isinstance(report, dict):
        raise TypeError("test report object required")
    validate_report(report)
    return report, hashlib.sha256(raw).hexdigest()


def outcomes(report):
    result = {row["test"]: "passed" for row in report["test_timings"]}
    # Priority is explicit; it is not a chronological reconstruction.
    for field, state in (
        ("expected_failures", "expected_failure"),
        ("skipped", "skipped"),
        ("unexpected_successes", "unexpected_success"),
        ("failures", "failure"),
        ("errors", "error"),
    ):
        for row in report[field]:
            identity = row.get("parent_test", row["test"]) if isinstance(row, dict) else row
            if not isinstance(identity, str) or not identity:
                raise ValueError("invalid parent test identity")
            result[identity] = state
    return result


def compare(baseline, current, *, min_increase_s=0.05, min_ratio=2.0):
    for value in (min_increase_s, min_ratio):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("comparison thresholds must be finite positive numbers")
    if min_ratio <= 1:
        raise ValueError("min_ratio must exceed one")
    old, old_hash = load_report(baseline)
    new, new_hash = load_report(current)
    before, after = outcomes(old), outcomes(new)
    common = sorted(before.keys() & after.keys())
    old_times = {row["test"]: row["duration_s"] for row in old["test_timings"]}
    new_times = {row["test"]: row["duration_s"] for row in new["test_timings"]}
    slower = []
    for identity in sorted(old_times.keys() & new_times.keys()):
        previous, latest = old_times[identity], new_times[identity]
        increase = latest - previous
        if increase >= min_increase_s and latest >= previous * min_ratio:
            ratio = latest / previous if previous else None
            if ratio is not None and not math.isfinite(ratio):
                ratio = None
            slower.append(
                {
                    "test": identity,
                    "baseline_s": previous,
                    "current_s": latest,
                    "increase_s": increase,
                    "ratio": ratio,
                }
            )
    slower.sort(key=lambda row: (-row["increase_s"], row["test"]))
    return {
        "schema": 1,
        "comparison_complete": True,
        "baseline_sha256": old_hash,
        "current_sha256": new_hash,
        "baseline_successful": old["successful"],
        "current_successful": new["successful"],
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "outcome_changes": [
            {"test": identity, "before": before[identity], "after": after[identity]}
            for identity in common
            if before[identity] != after[identity]
        ],
        "policy_before": old["policy"]["issues"],
        "policy_after": new["policy"]["issues"],
        "slower_tests": slower,
        "thresholds": {"min_increase_s": min_increase_s, "min_ratio": min_ratio},
        "timing_scope": "Single-run observations; not a statistical performance regression verdict.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--min-increase-s", type=float, default=0.05)
    parser.add_argument("--min-ratio", type=float, default=2.0)
    args = parser.parse_args(argv)
    try:
        report = compare(
            args.baseline,
            args.current,
            min_increase_s=args.min_increase_s,
            min_ratio=args.min_ratio,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"schema": 1, "comparison_complete": False, "error": str(exc)}))
        return 3
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
