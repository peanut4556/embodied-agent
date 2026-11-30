"""Offline integrity check for the fixed installed-wheel acceptance scenario."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .budget_checkpoint import digest, fields
from .recalibration_evidence import _hash_files, _read
from .recovery_json import parse_recovery_json

STAGES = (
    "install",
    "package-and-asset",
    "embodied-agent-help",
    "embodied-evidence-audit-help",
    "embodied-checkpoint-help",
    "mock-task",
    "create-budget",
    "checkpointed-task",
    "duplicate-task",
    "conflicting-task",
    "inspect-budget",
    "inject-budget-drift",
    "installed-diagnosis",
    "installed-preview",
    "installed-recovery",
    "installed-recovery-status",
    "installed-reject-repeat-recovery",
)
RECEIPT = hashlib.sha256(b"installed-task-1").hexdigest() + ".json"
ARTIFACTS = {
    "managed-state/budget.json",
    "managed-state/recovery-plan.json",
    "managed-state/budget.json.operations/" + RECEIPT,
}


def verify(directory, wheel):
    root = Path(directory).resolve()
    path = root / "wheel-verification.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("report must be a regular non-symlink file")
    raw = _read(path)
    report = parse_recovery_json(raw.decode("utf-8"))
    extended = "scenario" in report
    fields(
        report,
        "passed wheel wheel_sha256 steps managed_artifact_sha256"
        + (" scenario" if extended else ""),
    )
    if extended and report["scenario"] not in (
        "recovered-task-v2",
        "admission-denial-v3",
        "interrupted-task-v4",
        "resolved-task-v5",
    ):
        raise ValueError("unknown wheel scenario")
    stages_expected = STAGES + (
        (
            "old-task-after-recovery",
            "new-task-after-recovery",
            "new-task-replay",
            "post-recovery-budget",
        )
        if extended
        else ()
    )
    artifacts_expected = ARTIFACTS | (
        {
            "managed-state/budget.json.operations/"
            + hashlib.sha256(b"installed-task-2").hexdigest()
            + ".json"
        }
        if extended
        else set()
    )
    if report.get("scenario") in ("admission-denial-v3", "interrupted-task-v4", "resolved-task-v5"):
        stages_expected += ("prepare-admission-denial", "denied-task", "denied-task-replay")
        artifacts_expected |= {
            "managed-state/budget.json.operations/"
            + hashlib.sha256(b"installed-denied-1").hexdigest()
            + ".json"
        }
    if report.get("scenario") in ("interrupted-task-v4", "resolved-task-v5"):
        stages_expected += (
            "installed-process-exit",
            "installed-pending-retry",
            "installed-crash-budget",
        )
        artifacts_expected |= {
            "managed-state/budget.json.operations/"
            + hashlib.sha256(b"installed-crash-1").hexdigest()
            + ".json"
        }
    if report.get("scenario") == "resolved-task-v5":
        stages_expected += (
            "installed-inspect-pending",
            "installed-reject-stale-close",
            "installed-close-pending",
            "installed-inspect-closed",
            "installed-closed-retry",
        )
    if type(report["passed"]) is not bool:
        raise TypeError("passed must be boolean")
    digest(report["wheel_sha256"])
    if not isinstance(report["wheel"], str) or Path(report["wheel"]).name != report["wheel"]:
        raise ValueError("invalid wheel name")
    manifest = report["managed_artifact_sha256"]
    if not isinstance(manifest, dict) or set(manifest) != artifacts_expected:
        raise ValueError("incomplete or unexpected managed artifacts")
    for checksum in manifest.values():
        digest(checksum)
    stages = report["steps"]
    if not isinstance(stages, list) or len(stages) != len(stages_expected):
        raise ValueError("incomplete wheel acceptance")
    issues = []
    for row, name in zip(stages, stages_expected, strict=True):
        fields(row, "name exit_code expected_exit_code stdout stderr")
        if (
            row["name"] != name
            or type(row["exit_code"]) is not int
            or type(row["expected_exit_code"]) is not int
            or not isinstance(row["stdout"], str)
            or not isinstance(row["stderr"], str)
        ):
            raise ValueError("invalid wheel stage")
        expected = 3 if name in ("conflicting-task", "installed-reject-repeat-recovery") else 0
        if name in ("denied-task", "denied-task-replay"):
            expected = 1
        if name == "installed-process-exit":
            expected = 23
        if name == "installed-reject-stale-close":
            expected = 3
        if row["exit_code"] != expected or row["expected_exit_code"] != expected:
            issues.append(name)
    artifacts = _hash_files(root, manifest)
    wheel = Path(wheel)
    if wheel.is_symlink() or not wheel.is_file():
        raise ValueError("wheel must be a regular non-symlink file")
    # Stream with a fixed upper bound; never unpack or execute the wheel.
    checksum = hashlib.sha256()
    size = 0
    with wheel.open("rb") as stream:
        while chunk := stream.read(1_048_576):
            size += len(chunk)
            if size > 128 * 1_048_576:
                raise ValueError("wheel exceeds 128 MiB limit")
            checksum.update(chunk)
    wheel_matches = checksum.hexdigest() == report["wheel_sha256"]
    return {
        "verified": report["passed"]
        and not issues
        and wheel_matches
        and all(row["status"] == "matched" for row in artifacts),
        "scope": "wheel_and_managed_file_integrity_and_stage_exit_codes",
        "authenticated": False,
        "wheel_matches": wheel_matches,
        "report_sha256": hashlib.sha256(raw).hexdigest(),
        "stage_issues": issues,
        "artifacts": artifacts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--wheel", required=True)
    args = parser.parse_args()
    try:
        result = verify(args.directory, args.wheel)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"ok": False, "cause_type": type(exc).__name__}), file=sys.stderr)
        return 3
    print(json.dumps({"ok": True, "result": result}))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
