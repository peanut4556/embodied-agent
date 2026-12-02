"""Versioned contracts shared by wheel acceptance and offline evidence checks."""

import hashlib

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


CURRENT_SCENARIO = "resolved-task-v5"


def contract(scenario=None):
    extended = scenario is not None
    if extended and scenario not in (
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
    if scenario in ("admission-denial-v3", "interrupted-task-v4", "resolved-task-v5"):
        stages_expected += ("prepare-admission-denial", "denied-task", "denied-task-replay")
        artifacts_expected |= {
            "managed-state/budget.json.operations/"
            + hashlib.sha256(b"installed-denied-1").hexdigest()
            + ".json"
        }
    if scenario in ("interrupted-task-v4", "resolved-task-v5"):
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
    if scenario == "resolved-task-v5":
        stages_expected += (
            "installed-inspect-pending",
            "installed-reject-stale-close",
            "installed-close-pending",
            "installed-inspect-closed",
            "installed-closed-retry",
        )
    return stages_expected, frozenset(artifacts_expected)


def expected_exit(name):
    if name in (
        "conflicting-task",
        "installed-reject-repeat-recovery",
        "installed-reject-stale-close",
    ):
        return 3
    if name in ("denied-task", "denied-task-replay"):
        return 1
    return 23 if name == "installed-process-exit" else 0


def assert_complete(steps, scenario):
    names, _ = contract(scenario)
    if len(steps) != len(names):
        raise ValueError("wheel acceptance stage count mismatch")
    for row, name in zip(steps, names, strict=True):
        if (
            row.get("name") != name
            or type(row.get("exit_code")) is not int
            or type(row.get("expected_exit_code")) is not int
            or row["exit_code"] != expected_exit(name)
            or row["expected_exit_code"] != expected_exit(name)
        ):
            raise ValueError("wheel acceptance stage contract mismatch")
