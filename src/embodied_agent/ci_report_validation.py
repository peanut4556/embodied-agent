"""Validate the internal consistency of core runner reports and inventories."""

import hashlib
import json
import math


def integer(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def identity(value):
    if not isinstance(value, str) or not value:
        raise ValueError("nonempty test identity required")
    return value


def digest(ids):
    return hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()


def validate_report(report):
    if type(report.get("schema")) is not int or report["schema"] != 1:
        raise ValueError("unsupported test report schema")
    count = integer(report.get("tests_run"), "tests_run")
    for key in ("successful", "unittest_successful"):
        if type(report.get(key)) is not bool:
            raise ValueError(f"{key} must be boolean")
    matches = report.get("execution_inventory_matches")
    if "execution_inventory_matches" not in report or (
        matches is not None and type(matches) is not bool
    ):
        raise ValueError("invalid execution inventory result")
    for key, detail in (
        ("failures", "traceback"),
        ("errors", "traceback"),
        ("expected_failures", "traceback"),
        ("skipped", "reason"),
    ):
        rows = report.get(key)
        if not isinstance(rows, list):
            raise TypeError(f"{key} must be a list")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get(detail), str):
                raise TypeError(f"invalid {key} entry")
            identity(row.get("test"))
    unexpected = report.get("unexpected_successes")
    if not isinstance(unexpected, list):
        raise TypeError("unexpected successes must be a list")
    for item in unexpected:
        identity(item)
    timings = report.get("test_timings")
    if not isinstance(timings, list) or len(timings) != count:
        raise ValueError("timing count disagrees with tests_run")
    ids = []
    for row in timings:
        if not isinstance(row, dict):
            raise TypeError("invalid timing entry")
        ids.append(identity(row.get("test")))
        duration = row.get("duration_s")
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
            raise ValueError("invalid test duration")
    timed = set(ids)
    if len(timed) != len(ids):
        raise ValueError("duplicate executed test identity")
    if "successful_subtests" in report:
        rows = report["successful_subtests"]
        if not isinstance(rows, list):
            raise TypeError("successful_subtests must be a list")
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise TypeError("invalid successful subtest entry")
            parent = identity(row.get("parent_test"))
            key = (parent, identity(row.get("test")))
            if parent not in timed or key in seen:
                raise ValueError("unknown parent or duplicate successful subtest")
            if integer(row.get("count"), "successful subtest count") == 0:
                raise ValueError("successful subtest count must be positive")
            seen.add(key)
    non_skipped = integer(report.get("non_skipped_test_cases"), "non_skipped_test_cases")
    if non_skipped > count or count - non_skipped > len(report["skipped"]):
        raise ValueError("inconsistent non-skipped test count")
    policy = report.get("policy")
    if not isinstance(policy, dict):
        raise TypeError("policy object required")
    limit = integer(policy.get("max_skips"), "max_skips")
    issues = []
    if matches is False:
        issues.append("execution_inventory_mismatch")
    if non_skipped == 0:
        issues.append("no_non_skipped_test_cases")
    if len(report["skipped"]) > limit:
        issues.append("skip_budget_exceeded")
    if policy.get("issues") != issues:
        raise ValueError("policy issues disagree with recorded facts")
    framework = not (report["failures"] or report["errors"] or unexpected)
    if report["unittest_successful"] != framework or report["successful"] != (
        framework and not issues
    ):
        raise ValueError("success flags disagree with outcomes or policy")
    return ids


def validate_inventory(report):
    if type(report.get("schema")) is not int or report["schema"] != 1:
        raise ValueError("unsupported inventory schema")
    modules = report.get("modules")
    if not isinstance(modules, list) or not modules:
        raise ValueError("nonempty module inventory required")
    ids, names = [], []
    for row in modules:
        if not isinstance(row, dict):
            raise TypeError("invalid module inventory")
        names.append(identity(row.get("module")))
        tests = row.get("test_ids")
        if not isinstance(tests, list) or not tests:
            raise ValueError("nonempty test list required")
        if integer(row.get("test_count"), "test_count") != len(tests):
            raise ValueError("module test count mismatch")
        ids.extend(identity(item) for item in tests)
    if len(set(names)) != len(names) or len(set(ids)) != len(ids):
        raise ValueError("duplicate module or test identity")
    if integer(report.get("planned_tests"), "planned_tests") != len(ids):
        raise ValueError("planned test count mismatch")
    if report.get("test_ids_sha256") != digest(ids):
        raise ValueError("inventory digest disagrees with its contents")
    return ids
