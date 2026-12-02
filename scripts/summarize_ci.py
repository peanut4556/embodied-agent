"""Render bounded CI report status without replacing GitHub's job conclusion."""

import argparse
import json
from pathlib import Path

from embodied_agent.recovery_json import parse_recovery_json

REPORTS = (
    ("CI environment", "environment.json", ("passed",)),
    ("Core tests", "test-results/tests.json", ("successful",)),
    ("Maintenance lifecycle", "lifecycle/report.json", ("passed",)),
    ("Lifecycle evidence", "verification.json", ("result", "verified")),
    ("Installed wheel", "wheel-check/wheel-verification.json", ("passed",)),
    ("Wheel evidence", "wheel-evidence.json", ("result", "verified")),
    ("Source rebuild", "sdist-check/sdist-verification.json", ("passed",)),
    ("Wheel payload comparison", "wheel-comparison.json", ("result", "equivalent")),
)


def read_report(path):
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("report too large")
    return parse_recovery_json(raw.decode("utf-8"))


def collect(root, job_status="unknown"):
    if job_status not in ("success", "failure", "cancelled", "unknown"):
        raise ValueError("invalid job status")
    root = Path(root)
    rows = []
    for label, relative, keys in REPORTS:
        path = root / relative
        status = "missing"
        reason = "No report; stage may not have run."
        try:
            if path.is_symlink():
                raise ValueError("report symlink rejected")
            if path.exists():
                report = read_report(path)
                value = report
                if keys[0] == "result" and report.get("ok") is not True:
                    raise ValueError("unsuccessful or invalid envelope")
                for key in keys:
                    value = value[key]
                if type(value) is not bool:
                    raise ValueError("result flag must be boolean")
                status = "passed" if value else "failed"
                reason = "Recorded result flag."
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            status, reason = "invalid", "Report could not be parsed or validated."
        if (
            relative == "test-results/tests.json"
            and (root / "test-results/runner-error.json").exists()
        ):
            status, reason = "failed", "Runner error report exists; overrides test result."
        rows.append({"stage": label, "report": relative, "status": status, "reason": reason})
    return {
        "schema": 1,
        "job_status_before_summary": job_status,
        "all_reports_passed": all(r["status"] == "passed" for r in rows),
        "stages": rows,
    }


def render(report):
    lines = [
        "## CI stage overview",
        "",
        "Job status before summary: **" + report["job_status_before_summary"] + "**",
        "",
        "| Stage | Recorded status | Report |",
        "| --- | --- | --- |",
    ]
    for row in report["stages"]:
        lines.append(f"| {row['stage']} | {row['status']} | `{row['report']}` |")
    lines += [
        "",
        "Missing is not passing. Invalid reports require inspection of the job logs.",
        "This overview reads result flags; GitHub job status remains authoritative.",
        "Lint/build steps without JSON reports are visible in the job log.",
        "Test timing details remain in test-results/summary.md and tests.json.",
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--job-status", default="unknown")
    args = parser.parse_args()
    root = Path(args.directory)
    root.mkdir(parents=True, exist_ok=True)
    report = collect(root, args.job_status)
    (root / "overview.json").write_text(json.dumps(report, indent=2) + "\n")
    print(render(report))


if __name__ == "__main__":
    main()
