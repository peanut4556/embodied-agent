"""Required business-stage sequence for the current local core CI pipeline."""

CONTRACT = "core-ci-v1"
STAGES = (
    "environment",
    "lint",
    "format",
    "tests",
    "core-diagnostics",
    "lifecycle",
    "evidence",
    "build",
    "wheel-check",
    "wheel-evidence",
    "sdist-build",
    "sdist-check",
    "wheel-comparison",
)


def validate_success(records):
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError("pipeline records must be objects")
    if [row.get("name") for row in records] != list(STAGES):
        raise ValueError("successful pipeline must contain every required stage in order")
    for row in records:
        if row.get("started") is not True:
            raise ValueError("successful stage must have started")
        if type(row.get("exit_code")) is not int or row["exit_code"] != 0:
            raise ValueError("successful stage must have zero exit code")
        if any(row.get(key) for key in ("timed_out", "interrupted", "budget_exhausted", "skipped")):
            raise ValueError("successful stage contains failure or skip state")
