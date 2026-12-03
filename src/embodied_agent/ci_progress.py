"""Append-only core-test progress, for diagnosis rather than success authority."""

import json
import time
from pathlib import Path

from embodied_agent.recovery_json import parse_recovery_json


class ProgressJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.sequence = 0
        self.started = time.monotonic()
        # Reserve the journal before any test code runs.
        self.path.open("x", encoding="utf-8").close()

    def record(self, event, **fields):
        self.sequence += 1
        row = dict(
            sequence=self.sequence, event=event, elapsed_s=time.monotonic() - self.started, **fields
        )
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")


def inspect_progress(path):
    """Read bounded complete lines; reject malformed or inconsistent histories."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("journal symlink rejected")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("journal too large")
    truncated = bool(raw and not raw.endswith(b"\n"))
    lines = raw.splitlines()
    if truncated:
        lines = lines[:-1]
    active = None
    started = finished = 0
    phase = "empty"
    successful = None
    for index, line in enumerate(lines, 1):
        row = parse_recovery_json(line.decode("utf-8"))
        if (
            not isinstance(row, dict)
            or type(row.get("sequence")) is not int
            or row["sequence"] != index
        ):
            raise ValueError("invalid journal sequence")
        event = row.get("event")
        if event == "suite_started" and phase == "empty":
            phase = "running"
        elif event == "case_started" and phase == "running" and active is None:
            active = row.get("test")
            if not isinstance(active, str) or not active:
                raise ValueError("test ID required")
            started += 1
        elif event == "case_finished" and phase == "running" and active is not None:
            if row.get("test") != active:
                raise ValueError("mismatched completed test")
            active = None
            finished += 1
        elif event == "suite_finished" and phase == "running" and active is None:
            phase = "reporting"
        elif event == "reports_complete" and phase == "reporting":
            successful = row.get("successful")
            if type(successful) is not bool:
                raise ValueError("boolean result required")
            phase = "complete"
        else:
            raise ValueError("invalid journal transition")
    return {
        "phase": phase,
        "complete": phase == "complete" and not truncated,
        "successful": successful,
        "started_tests": started,
        "finished_tests": finished,
        "active_test": active,
        "truncated_tail": truncated,
    }
