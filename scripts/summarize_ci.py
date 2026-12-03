"""Render bounded CI report status without replacing GitHub's job conclusion."""

import argparse
import html
import json
from pathlib import Path

from embodied_agent.ci_progress import inspect_progress
from embodied_agent.recovery_json import parse_recovery_json

REPORTS = (
    ("CI environment", "environment.json", ("passed",)),
    ("Core tests", "test-results/tests.json", ("successful",)),
    ("Maintenance lifecycle", "lifecycle/report.json", ("passed",)),
    ("Lifecycle evidence", "verification.json", ("result", "verified")),
    ("Installed wheel", "wheel-check/wheel-verification.json", ("passed",)),
    ("Wheel evidence", "wheel-evidence.json", ("result", "verified")),
    ("Source rebuild", "sdist-check/sdist-verification.json", ("passed",)),
    ("Core artifact consistency", "core-diagnostics.json", ("passed",)),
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
        progress = None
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
        if relative == "test-results/tests.json":
            journal = root / "test-results/progress.jsonl"
            if journal.exists() or journal.is_symlink():
                try:
                    progress = inspect_progress(journal)
                    if not progress["complete"]:
                        status, reason = "incomplete", "Execution or report writing did not finish."
                    elif progress["successful"] is False:
                        status, reason = "failed", "Completed journal records failure."
                    elif status == "failed":
                        status, reason = "invalid", "Journal and test result disagree."
                except (OSError, ValueError, TypeError, KeyError):
                    status, reason = "invalid", "Progress journal is invalid."
        if (
            relative == "test-results/tests.json"
            and (root / "test-results/runner-error.json").exists()
        ):
            status, reason = "failed", "Runner error report exists; overrides test result."
        row = {"stage": label, "report": relative, "status": status, "reason": reason}
        if progress is not None:
            row["progress"] = progress
        rows.append(row)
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
    for row in report["stages"]:
        progress = row.get("progress")
        if progress is not None:
            lines.extend(
                [
                    "",
                    "### Core test progress",
                    "",
                    (
                        f"Phase: {progress['phase']}; started: {progress['started_tests']}; "
                        f"finished: {progress['finished_tests']}."
                    ),
                    "Last recorded elapsed time: " + f"{progress['elapsed_s']:.3f} s.",
                    "Active test: <code>"
                    + html.escape(progress["active_test"] or "none")
                    + "</code>",
                    "This snapshot does not determine whether a process is still running.",
                ]
            )
    lines += [
        "",
        "Missing or incomplete is not passing. Inspect progress.jsonl and job logs.",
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
