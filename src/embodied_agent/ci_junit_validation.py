"""Bounded validation of the JUnit dialect emitted by the core test runner."""

import re
import xml.etree.ElementTree as ET
from decimal import Decimal


def xml_identity(identity):
    if not isinstance(identity, str) or not identity:
        raise ValueError("nonempty outcome identity required")
    classname, _, name = identity.rpartition(".")

    def clean(value):
        return re.sub(
            r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "\ufffd", value
        )

    return clean(classname), clean(name or identity)


def expected_cases(report):
    cases = {}
    priority = {None: 0, "skipped": 1, "failure": 2, "error": 3}

    def add(identity, kind):
        key = xml_identity(identity)
        if key not in cases or priority[kind] > priority[cases[key]]:
            cases[key] = kind

    for row in report["test_timings"]:
        add(row["test"], None)
    for field, kind in (
        ("failures", "failure"),
        ("errors", "error"),
        ("skipped", "skipped"),
        ("expected_failures", "skipped"),
    ):
        for row in report[field]:
            add(row.get("parent_test", row["test"]), kind)
    for identity in report["unexpected_successes"]:
        add(identity, "failure")
    return cases


def read_time(node):
    value = node.get("time", "")
    if re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,6})?", value) is None:
        raise ValueError("JUnit time must be a nonnegative decimal with at most six places")
    return Decimal(value)


def validate_junit(path, report):
    if path.is_symlink() or not path.is_file():
        raise ValueError("regular JUnit file required")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("JUnit report too large")
    # The writer emits UTF-8 without DTDs. Reject declarations before parsing.
    text = raw.decode("utf-8")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("JUnit DTD and entities are unsupported")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("malformed JUnit XML") from exc
    if root.tag != "testsuites" or not len(root):
        raise ValueError("JUnit testsuites required")
    keys = ("tests", "failures", "errors", "skipped")
    totals = dict.fromkeys(keys, 0)
    core_count = None
    names = set()
    expected = expected_cases(report)
    actual = {}
    policy_cases = []
    expected_times = {
        xml_identity(row["test"]): Decimal(f"{row['duration_s']:.6f}")
        for row in report["test_timings"]
    }
    total_time = Decimal(0)

    def check_counts(node, counts):
        for key in keys:
            value = node.get(key, "")
            if re.fullmatch(r"0|[1-9][0-9]*", value) is None or int(value) != counts[key]:
                raise ValueError(f"JUnit {key} count mismatch")

    for suite in root:
        name = suite.get("name")
        if suite.tag != "testsuite" or name not in ("core", "ci-policy") or name in names:
            raise ValueError("invalid or duplicate JUnit suite")
        names.add(name)
        counts = dict.fromkeys(keys, 0)
        identities = set()
        suite_time = Decimal(0)
        for case in suite:
            if case.tag != "testcase" or not case.get("name") or case.get("classname") is None:
                raise ValueError("invalid JUnit case")
            identity = (case.get("classname"), case.get("name"))
            if identity in identities:
                raise ValueError("duplicate JUnit case")
            identities.add(identity)
            duration = read_time(case)
            expected_time = (
                expected_times.get(identity, Decimal(0)) if name == "core" else Decimal(0)
            )
            if duration != expected_time:
                raise ValueError("JUnit case time disagrees with JSON")
            suite_time += duration
            outcomes = list(case)
            if len(outcomes) > 1 or any(
                node.tag not in ("failure", "error", "skipped") for node in outcomes
            ):
                raise ValueError("invalid JUnit outcome nodes")
            outcome = outcomes[0].tag if outcomes else None
            if name == "core":
                actual[identity] = outcome
            else:
                if identity[0] != "ci.policy" or outcome != "failure":
                    raise ValueError("invalid JUnit policy case")
                policy_cases.append(identity[1])
            counts["tests"] += 1
            if outcomes:
                counts[
                    {"failure": "failures", "error": "errors", "skipped": "skipped"}[
                        outcomes[0].tag
                    ]
                ] += 1
        if abs(read_time(suite) - suite_time) > Decimal("0.000001"):
            raise ValueError("JUnit suite time disagrees with case sum")
        total_time += read_time(suite)
        check_counts(suite, counts)
        if name == "core":
            core_count = counts["tests"]
        for key in keys:
            totals[key] += counts[key]
    if abs(read_time(root) - total_time) > Decimal("0.000001"):
        raise ValueError("JUnit root time disagrees with suite sum")
    check_counts(root, totals)
    if list(actual.items()) != list(expected.items()):
        raise ValueError("JUnit identities or outcomes disagree with JSON")
    if policy_cases != report["policy"]["issues"]:
        raise ValueError("JUnit policy identities disagree with JSON")
    if core_count is None or core_count < report["tests_run"]:
        raise ValueError("JUnit lacks executed core cases")
    if report["successful"] and core_count != report["tests_run"]:
        raise ValueError("JUnit core case count disagrees with successful report")
    if (totals["failures"] == 0 and totals["errors"] == 0) != report["successful"]:
        raise ValueError("JUnit conclusion disagrees with JSON")
    return totals
