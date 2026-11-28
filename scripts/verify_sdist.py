"""Rebuild a trusted local sdist outside the checkout and verify its installed wheel."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from .verify_wheel import verify
else:
    from verify_wheel import verify


def rebuild(sdist, output):
    sdist = Path(sdist).resolve()
    if not sdist.is_file() or not sdist.name.endswith(".tar.gz"):
        raise ValueError("a local .tar.gz source distribution is required")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    wheels = output / "wheels"
    wheels.mkdir()
    report = {
        "passed": False,
        "sdist": sdist.name,
        "sdist_sha256": hashlib.sha256(sdist.read_bytes()).hexdigest(),
    }
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    try:
        with tempfile.TemporaryDirectory(prefix="embodied-sdist-") as directory:
            child = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "pip",
                    "wheel",
                    "--no-index",
                    "--no-deps",
                    "--no-build-isolation",
                    "--no-cache-dir",
                    "--wheel-dir",
                    str(wheels),
                    str(sdist),
                ],
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        report["build"] = {
            "exit_code": child.returncode,
            "stdout": child.stdout,
            "stderr": child.stderr,
        }
        if child.returncode:
            raise RuntimeError("source distribution rebuild failed")
        built = list(wheels.glob("*.whl"))
        if len(built) != 1:
            raise ValueError("expected exactly one rebuilt wheel")
        result = verify(built[0], output / "installed-check")
        report["wheel_sha256"] = result["wheel_sha256"]
        report["passed"] = result["passed"]
    except Exception as exc:
        report["failure"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        (output / "sdist-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdist", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps({"passed": rebuild(args.sdist, args.output)["passed"]}))
