"""Bounded validation of the JUnit dialect emitted by the core test runner."""

import re
import xml.etree.ElementTree as ET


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
        for case in suite:
            if case.tag != "testcase" or not case.get("name") or case.get("classname") is None:
                raise ValueError("invalid JUnit case")
            identity = (case.get("classname"), case.get("name"))
            if identity in identities:
                raise ValueError("duplicate JUnit case")
            identities.add(identity)
            outcomes = list(case)
            if len(outcomes) > 1 or any(
                node.tag not in ("failure", "error", "skipped") for node in outcomes
            ):
                raise ValueError("invalid JUnit outcome nodes")
            counts["tests"] += 1
            if outcomes:
                counts[
                    {"failure": "failures", "error": "errors", "skipped": "skipped"}[
                        outcomes[0].tag
                    ]
                ] += 1
        check_counts(suite, counts)
        if name == "core":
            core_count = counts["tests"]
        for key in keys:
            totals[key] += counts[key]
    check_counts(root, totals)
    if core_count is None or core_count < report["tests_run"]:
        raise ValueError("JUnit lacks executed core cases")
    if report["successful"] and core_count != report["tests_run"]:
        raise ValueError("JUnit core case count disagrees with successful report")
    if (totals["failures"] == 0 and totals["errors"] == 0) != report["successful"]:
        raise ValueError("JUnit conclusion disagrees with JSON")
    return totals
