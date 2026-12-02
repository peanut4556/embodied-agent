"""Check pinned CI tool metadata without installing or importing those tools."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import sys
from pathlib import Path


def inspect(requirements):
    with Path(requirements).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("CI requirements file too large")
    pins = {}
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)", line)
        if not match:
            raise ValueError("only exact tool pins supported")
        name = re.sub(r"[-_.]+", "-", match[1]).lower()
        if name in pins:
            raise ValueError("duplicate tool pin")
        pins[name] = match[2]
    if not pins:
        raise ValueError("empty tool requirements")
    tools = []
    for name in sorted(set(pins) | {"pip"}):
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = None
        expected = pins.get(name)
        status = (
            "missing"
            if installed is None
            else (
                "matched"
                if expected == installed
                else "unconstrained"
                if expected is None
                else "mismatch"
            )
        )
        tools.append({"name": name, "expected": expected, "installed": installed, "status": status})
    supported = sys.version_info >= (3, 12)
    return {
        "schema": 1,
        "passed": supported and all(r["status"] in ("matched", "unconstrained") for r in tools),
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.system(),
        "machine": platform.machine(),
        "python_supported": supported,
        "requirements_sha256": hashlib.sha256(raw).hexdigest(),
        "tools": tools,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", default="requirements/ci.txt")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = inspect(args.requirements)
    with Path(args.output).open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)
