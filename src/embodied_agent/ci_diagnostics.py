"""Read core CI artifacts without executing tests or changing their reports."""

import argparse
import json
from pathlib import Path

from embodied_agent.ci_progress import inspect_progress
from embodied_agent.recovery_json import parse_recovery_json


def read_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular report file")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("report too large")
    value = parse_recovery_json(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise TypeError("report object required")
    return value


def diagnose(directory):
    """Directory is the test-results folder, not the entire pipeline directory."""
    root = Path(directory)
    result = {
        "schema": 1,
        "status": "missing",
        "issues": [],
        "progress": None,
        "inventory_checked": False,
        "next_step": "Inspect the test stage log.",
    }

    def conclude(status, issue, action):
        result.update(status=status, next_step=action)
        if issue:
            result["issues"].append(issue)
        return result

    try:
        if root.is_symlink():
            raise ValueError("result directory symlink rejected")
        error = root / "runner-error.json"
        if error.exists() or error.is_symlink():
            report = read_json(error)
            if report.get("successful") is not False:
                raise ValueError("invalid runner failure flag")
            return conclude(
                "failed", "runner_error", "Inspect runner-error.json and its traceback."
            )
        journal = root / "progress.jsonl"
        if not journal.exists() and not journal.is_symlink():
            return conclude(
                "missing", "progress_missing", "Inspect stage logs; this may be a legacy report."
            )
        progress = inspect_progress(journal)
        result["progress"] = progress
        if not progress["complete"]:
            return conclude(
                "incomplete",
                "reports_not_complete",
                "Inspect the active test and stage log; confirm the process state before rerunning.",
            )
        path = root / "tests.json"
        if not path.exists() and not path.is_symlink():
            return conclude(
                "incomplete", "test_report_missing", "Recover the complete artifact archive."
            )
        report = read_json(path)
        if type(report.get("successful")) is not bool:
            raise ValueError("boolean test result required")
        count = report.get("tests_run")
        if type(count) is not int or count < 0:
            raise ValueError("nonnegative test count required")
        if count != progress["finished_tests"] or count != progress["started_tests"]:
            raise ValueError("test count disagrees with journal")
        if report["successful"] != progress["successful"]:
            raise ValueError("test result disagrees with journal")
        inventory = root / "test-inventory.json"
        if inventory.exists() or inventory.is_symlink():
            planned = read_json(inventory)
            if type(planned.get("planned_tests")) is not int or planned["planned_tests"] < 0:
                raise ValueError("invalid planned test count")
            matches = (
                planned["planned_tests"] == count
                and planned.get("test_ids_sha256") == progress["started_ids_sha256"]
            )
            result["inventory_checked"] = True
            if not matches:
                # Legitimate fixture failures may prevent planned tests from starting.
                if report["successful"]:
                    raise ValueError("successful result disagrees with inventory")
                result["issues"].append("execution_inventory_mismatch")
        if not report["successful"]:
            return conclude(
                "failed",
                "test_or_policy_failure",
                "Inspect tests.json failures, errors and policy issues.",
            )
        if count == 0:
            raise ValueError("empty execution cannot pass")
        return conclude(
            "passed",
            None,
            "Core test artifacts agree; inspect the pipeline result for other stages.",
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["detail"] = str(exc)
        return conclude(
            "invalid",
            "artifact_inconsistent_or_invalid",
            "Inspect original artifacts and logs; do not infer success.",
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, help="test-results directory")
    args = parser.parse_args(argv)
    result = diagnose(args.directory)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "passed" else 3 if result["status"] == "invalid" else 1


if __name__ == "__main__":
    raise SystemExit(main())
