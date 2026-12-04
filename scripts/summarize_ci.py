"""Render bounded CI report status without replacing GitHub's job conclusion."""

import argparse
import html
import json
import math
from pathlib import Path

from embodied_agent.ci_pipeline_contract import CONTRACT, STAGES, validate_success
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


LOCAL_STAGE_REPORTS = {
    "environment.json": "environment",
    "test-results/tests.json": "tests",
    "lifecycle/report.json": "lifecycle",
    "verification.json": "evidence",
    "wheel-check/wheel-verification.json": "wheel-check",
    "wheel-evidence.json": "wheel-evidence",
    "sdist-check/sdist-verification.json": "sdist-check",
    "core-diagnostics.json": "core-diagnostics",
    "wheel-comparison.json": "wheel-comparison",
}
LOCAL_STAGES = frozenset(STAGES)


def execution_rows(stages):
    rows = []
    seen = set()
    for stage in stages:
        name = stage.get("name")
        if not isinstance(name, str) or name not in LOCAL_STAGES or name in seen:
            raise ValueError("unknown or duplicate pipeline stage")
        seen.add(name)
        code = stage.get("exit_code")
        if code is not None and type(code) is not int:
            raise ValueError("invalid stage exit code")
        for key in ("started", "interrupted", "timed_out", "budget_exhausted"):
            if key in stage and type(stage[key]) is not bool:
                raise ValueError(f"{name}: {key} must be boolean")
        terminal = [
            key
            for key in ("interrupted", "timed_out", "budget_exhausted")
            if stage.get(key) is True
        ]
        if len(terminal) > 1 or (terminal and code is not None):
            raise ValueError(f"{name}: conflicting terminal results")
        if stage.get("started") is False and (
            code is not None or stage.get("timed_out") or stage.get("interrupted")
        ):
            raise ValueError(f"{name}: unstarted stage has execution result")
        if stage.get("budget_exhausted") is True and stage.get("started") is True:
            raise ValueError(f"{name}: exhausted launch budget but stage started")
        for key in ("duration_s", "timeout_s", "remaining_total_s"):
            if key in stage:
                value = stage[key]
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError(f"{name}: invalid {key}")
        if stage.get("started") is True and stage.get("timeout_s") == 0:
            raise ValueError(f"{name}: started with zero timeout")
        state = "unknown"
        if stage.get("started") is False:
            state = "not_started"
        elif stage.get("interrupted") is True:
            state = "interrupted"
        elif stage.get("timed_out") is True:
            state = "timed_out"
        elif stage.get("budget_exhausted") is True:
            state = "budget_exhausted"
        elif code is not None:
            state = "passed" if code == 0 else "failed"
        rows.append({"stage": name, "state": state, "log": name + ".log", "exit_code": code})
    return rows


def read_report(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("regular report required")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("report too large")
    return parse_recovery_json(raw.decode("utf-8"))


def failure_details(relative, report):
    """Extract bounded diagnostic excerpts, without interpreting traceback causes."""
    details = []

    def add(kind, value):
        if isinstance(value, str) and value and len(details) < 6:
            details.append({"kind": kind, "text": value[:500], "truncated": len(value) > 500})

    if not isinstance(report, dict):
        return details
    if relative == "environment.json":
        tools = report.get("tools")
        if isinstance(tools, list):
            for tool in tools:
                if (
                    isinstance(tool, dict)
                    and tool.get("status") in ("missing", "mismatch")
                    and all(
                        tool.get(k) is None or isinstance(tool.get(k), str)
                        for k in ("name", "expected", "installed")
                    )
                ):
                    add(
                        "tool",
                        f"{tool.get('name')}: expected={tool.get('expected')}, installed={tool.get('installed')} ({tool['status']})",
                    )
        if report.get("python_supported") is False:
            add("python", "Python version is below the supported minimum.")
    elif relative == "test-results/tests.json":
        for category in ("failures", "errors", "unexpected_successes"):
            entries = report.get(category)
            if isinstance(entries, list):
                for item in entries:
                    add(category, item.get("test") if isinstance(item, dict) else item)
        policy = report.get("policy")
        if isinstance(policy, dict) and isinstance(policy.get("issues"), list):
            for issue in policy["issues"]:
                add("policy", issue)
    elif relative == "test-results/runner-error.json":
        add("phase", report.get("phase"))
        add("exception", report.get("cause_type"))
        trace = report.get("traceback")
        if isinstance(trace, str) and trace.strip():
            add("traceback_tail", trace.rstrip().splitlines()[-1])
    elif relative == "core-diagnostics.json":
        issues = report.get("issues")
        if isinstance(issues, list):
            for issue in issues:
                add("issue", issue)
        add("detail", report.get("detail"))
    return details


def pipeline_context(root):
    path = root / "pipeline-before-summary.json"
    if not path.exists() and not path.is_symlink():
        return None
    try:
        report = read_report(path)
        if not isinstance(report, dict) or type(report.get("passed")) is not bool:
            raise ValueError("invalid pipeline snapshot")
        stages = report.get("stages")
        if not isinstance(stages, list) or not all(isinstance(row, dict) for row in stages):
            raise ValueError("invalid stage list")
        if report.get("stage_contract", CONTRACT) != CONTRACT:
            raise ValueError("unsupported pipeline stage contract")
        execution = execution_rows(stages)
        if report["passed"]:
            validate_success(stages)
        details = []
        for key in ("failure", "diagnostic_failure"):
            error = report.get(key)
            if error is not None:
                if not isinstance(error, dict) or not all(
                    isinstance(error.get(k), str) for k in ("type", "message")
                ):
                    raise ValueError("invalid failure record")
                details.append(
                    {"kind": key, "text": (error["type"] + ": " + error["message"])[:500]}
                )
        if "cancelled" in report and type(report["cancelled"]) is not bool:
            raise ValueError("cancelled must be boolean")
        if report["passed"] and (
            report.get("cancelled")
            or details
            or not execution
            or any(row["state"] != "passed" for row in execution)
        ):
            raise ValueError("pipeline success conflicts with execution or failure records")
        failed = next(
            (
                row
                for row in stages
                if row.get("timed_out") is True
                or row.get("budget_exhausted") is True
                or row.get("interrupted") is True
                or (type(row.get("exit_code")) is int and row["exit_code"] != 0)
            ),
            None,
        )
        stage = failed.get("name") if failed else None
        if stage is not None and not isinstance(stage, str):
            raise ValueError("invalid stage name")
        return {
            "status": "cancelled"
            if report.get("cancelled")
            else "passed"
            if report["passed"]
            else "failed",
            "stage": stage[:100] if stage else None,
            "execution": execution,
            "details": details,
        }
    except (OSError, ValueError, TypeError) as exc:
        return {
            "status": "invalid",
            "stage": None,
            "details": [{"kind": "validation_error", "text": str(exc)[:500]}],
        }


def collect(root, job_status="unknown"):
    if job_status not in ("success", "failure", "cancelled", "unknown"):
        raise ValueError("invalid job status")
    root = Path(root)
    rows = []
    for label, relative, keys in REPORTS:
        path = root / relative
        progress = None
        details = []
        evidence = relative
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
                if not value:
                    details = failure_details(relative, report)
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
            evidence = "test-results/runner-error.json"
            try:
                details = failure_details(evidence, read_report(root / evidence))
            except (OSError, ValueError, TypeError):
                details = []
                reason += " Runner error details are unreadable."
        row = {"stage": label, "report": relative, "status": status, "reason": reason}
        if status != "passed":
            row.update(details=details, evidence=evidence)
        if progress is not None:
            row["progress"] = progress
        rows.append(row)
    pipeline = pipeline_context(root)
    if pipeline and pipeline["status"] != "invalid":
        execution = {item["stage"]: item for item in pipeline["execution"]}
        for row in rows:
            stage = LOCAL_STAGE_REPORTS[row["report"]]
            recorded = execution.get(stage)
            row["execution"] = recorded["state"] if recorded else "not_recorded"
            if row["status"] == "missing":
                row["reason"] = "No report; local stage was " + row["execution"] + "."
    return {
        "schema": 1,
        "pipeline": pipeline,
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
    pipeline = report.get("pipeline")
    if pipeline is not None:
        lines.extend(
            [
                "",
                "### Local pipeline before summary",
                "",
                "Snapshot status: " + pipeline["status"] + ".",
                "First recorded failing stage: <code>"
                + html.escape(pipeline["stage"] or "unknown")
                + "</code>.",
            ]
        )
        if pipeline.get("execution"):
            lines.extend(["", "| Local stage | Execution | Log |", "| --- | --- | --- |"])
            for entry in pipeline["execution"]:
                lines.append(f"| {entry['stage']} | {entry['state']} | `{entry['log']}` |")
            lines.append(
                "Log names are expected locations, not proof the file exists. Missing stage records do not prove a stage was skipped."
            )
        for item in pipeline["details"]:
            lines.append("<pre>" + html.escape(item["kind"] + ": " + item["text"]) + "</pre>")
        lines.append(
            "Evidence: pipeline-before-summary.json; final outcome: local-ci.json. The snapshot excludes summary execution."
        )
    problems = [r for r in report["stages"] if r["status"] in ("failed", "invalid", "incomplete")]
    if problems:
        lines.extend(
            [
                "",
                "### Failure inspection",
                "",
                "These are recorded observations, not an inferred root cause.",
            ]
        )
        for row in problems:
            lines.extend(
                [
                    "",
                    "#### " + row["stage"],
                    "",
                    row.get("reason", "Inspect the stage log."),
                    "",
                    "Evidence: <code>"
                    + html.escape(row.get("evidence", row["report"]))
                    + "</code>.",
                ]
            )
            for detail in row.get("details", []):
                text = detail["kind"] + ": " + detail["text"]
                if detail["truncated"]:
                    text += " [truncated]"
                lines.append("<pre>" + html.escape(text) + "</pre>")
            lines.append("Inspect the evidence file and corresponding stage log before rerunning.")
    missing = sum(row["status"] == "missing" for row in report["stages"])
    if missing:
        lines.extend(
            [
                "",
                f"Missing reports: {missing}; stages may not have run or artifacts may be incomplete.",
            ]
        )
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
    markdown = render(report)
    (root / "overview.md").write_text(markdown, encoding="utf-8")
    print(markdown, end="")


if __name__ == "__main__":
    main()
