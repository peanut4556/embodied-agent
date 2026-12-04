"""Run the core CI stages locally, preserving logs and stopping at first failure."""

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from embodied_agent.ci_pipeline_contract import CONTRACT, validate_success


class PipelineInterrupted(KeyboardInterrupt):
    def __init__(self, signum):
        super().__init__(f"pipeline interrupted by signal {signum}")
        self.signum = signum


def handle_termination(signum, frame):
    raise PipelineInterrupted(signum)


def exit_code(report):
    if report.get("cancelled"):
        return 128 + report["signal"]
    return 0 if report["passed"] else 1


def run_logged(args, *, cwd, env, stdout, timeout=300):
    """Bound a stage and clean its POSIX process group on timeout/interruption."""
    grouped = os.name == "posix"
    process = subprocess.Popen(
        args, cwd=cwd, env=env, stdout=stdout, stderr=subprocess.STDOUT, start_new_session=grouped
    )
    try:
        code = process.wait(timeout=timeout)
        return subprocess.CompletedProcess(args, code)
    except BaseException:
        # Cleanup also applies to Ctrl-C; never swallow the original interruption.
        try:
            if grouped:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                process.terminate()
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            if grouped:
                # The parent may have exited while a descendant ignored SIGTERM.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif process.poll() is None:
                process.kill()
            process.wait()
        raise


def run(output, *, total_timeout=900, stage_timeout=300, summary_timeout=10):
    for value in (total_timeout, stage_timeout, summary_timeout):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("CI time budgets must be finite positive seconds")
    started = time.monotonic()
    deadline = started + total_timeout
    root = Path(__file__).resolve().parents[1]
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(str(root / p) for p in ("src", ".", "tests", "tests/physics")),
        PYTHONUNBUFFERED="1",
    )
    python = sys.executable
    records = []
    report = {
        "passed": False,
        "stage_contract": CONTRACT,
        "python": sys.version,
        "stages": records,
        "budgets_s": {"total": total_timeout, "stage": stage_timeout, "summary": summary_timeout},
    }

    def cancelled(exc):
        report.update(passed=False, cancelled=True, signal=getattr(exc, "signum", signal.SIGINT))

    def stage(name, args, *, finalizer=False):
        if name == "overview" and report.get("cancelled"):
            records.append({"name": name, "started": False, "skipped": "pipeline_cancelled"})
            return
        log = output / (name + ".log")
        row = {"name": name, "command": [str(a) for a in args], "log": log.name}
        records.append(row)
        stage_started = time.monotonic()
        remaining = max(0, deadline - stage_started)
        row["remaining_total_s"] = remaining
        allowed = (
            summary_timeout if name == "overview" or finalizer else min(stage_timeout, remaining)
        )
        row["timeout_s"] = allowed
        row["started"] = False
        try:
            if allowed <= 0:
                row["budget_exhausted"] = True
                raise TimeoutError("total CI budget exhausted before stage launch")
            row["started"] = True
            with log.open("w") as stream:
                child = run_logged(
                    row["command"],
                    cwd=root,
                    env=env,
                    stdout=stream,
                    timeout=allowed,
                )
            row["exit_code"] = child.returncode
            if child.returncode:
                raise RuntimeError(f"{name} failed")
        except KeyboardInterrupt:
            row["interrupted"] = True
            raise
        except subprocess.TimeoutExpired:
            row["timed_out"] = True
            row["cleanup_scope"] = "posix_process_group" if os.name == "posix" else "direct_process"
            raise
        finally:
            row["duration_s"] = time.monotonic() - stage_started

    def diagnose_tests(*, finalizer=False):
        try:
            stage(
                "core-diagnostics",
                [
                    python,
                    "-m",
                    "embodied_agent.ci_diagnostics",
                    "--directory",
                    output / "test-results",
                ],
                finalizer=finalizer,
            )
        finally:
            # Preserve nonzero-exit diagnostics too; a timeout may leave partial JSON.
            log = output / "core-diagnostics.log"
            if log.exists():
                (output / "core-diagnostics.json").write_bytes(log.read_bytes())

    def wheel(directory):
        paths = list(directory.glob("*.whl"))
        if len(paths) != 1:
            raise ValueError("expected exactly one wheel")
        return paths[0]

    try:
        stage(
            "environment",
            [python, "scripts/check_ci_environment.py", "--output", output / "environment.json"],
        )
        stage("lint", [python, "-m", "ruff", "check", "src/embodied_agent", "scripts", "tests"])
        stage(
            "format",
            [python, "-m", "ruff", "format", "--check", "src/embodied_agent", "scripts", "tests"],
        )
        stage("tests", [python, "scripts/run_core_ci.py", "--output", output / "test-results"])
        diagnose_tests()
        stage(
            "lifecycle",
            [
                python,
                "scripts/validate_recalibration_lifecycle.py",
                "--output",
                output / "lifecycle",
            ],
        )
        stage(
            "evidence",
            [
                python,
                "-m",
                "embodied_agent.recalibration_evidence",
                "--directory",
                output / "lifecycle",
                "--source-root",
                root,
                "--check-stage-results",
            ],
        )
        # JSON-only stdout is retained as a report as well as in the stage log.
        (output / "verification.json").write_bytes((output / "evidence.log").read_bytes())
        stage(
            "build",
            [
                python,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                output / "wheels",
                ".",
            ],
        )
        direct = wheel(output / "wheels")
        stage(
            "wheel-check",
            [
                python,
                "scripts/verify_wheel.py",
                "--wheel",
                direct,
                "--output",
                output / "wheel-check",
            ],
        )
        stage(
            "wheel-evidence",
            [
                python,
                "-m",
                "embodied_agent.wheel_evidence",
                "--wheel",
                direct,
                "--directory",
                output / "wheel-check",
            ],
        )
        (output / "wheel-evidence.json").write_bytes((output / "wheel-evidence.log").read_bytes())
        stage(
            "sdist-build",
            [
                python,
                "-c",
                "import sys; from setuptools.build_meta import build_sdist; build_sdist(sys.argv[1])",
                output / "sdist",
            ],
        )
        archives = list((output / "sdist").glob("*.tar.gz"))
        if len(archives) != 1:
            raise ValueError("expected exactly one source archive")
        stage(
            "sdist-check",
            [
                python,
                "scripts/verify_sdist.py",
                "--sdist",
                archives[0],
                "--output",
                output / "sdist-check",
            ],
        )
        stage(
            "wheel-comparison",
            [
                python,
                "-m",
                "embodied_agent.wheel_comparison",
                "--reference",
                direct,
                "--rebuilt",
                wheel(output / "sdist-check/wheels"),
            ],
        )
        (output / "wheel-comparison.json").write_bytes(
            (output / "wheel-comparison.log").read_bytes()
        )
        if time.monotonic() > deadline:
            raise TimeoutError("total CI budget exceeded")
        validate_success(records)
        report["passed"] = True
    except KeyboardInterrupt as exc:
        cancelled(exc)
    except Exception as exc:  # noqa: BLE001 - persist failures for local CI callers
        report["failure"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        tests_started = any(row["name"] == "tests" and row.get("started") for row in records)
        diagnosed = any(row["name"] == "core-diagnostics" for row in records)
        if tests_started and not diagnosed and not report.get("cancelled"):
            try:
                diagnose_tests(finalizer=True)
            except KeyboardInterrupt as exc:
                cancelled(exc)
            except Exception as exc:  # noqa: BLE001 - retain the original test-stage failure
                report["diagnostic_failure"] = {"type": type(exc).__name__, "message": str(exc)}
        try:
            (output / "pipeline-before-summary.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            stage(
                "overview",
                [
                    python,
                    "scripts/summarize_ci.py",
                    "--directory",
                    output,
                    "--job-status",
                    "success" if report["passed"] else "failure",
                ],
            )
        except KeyboardInterrupt as exc:
            cancelled(exc)
        except Exception as exc:  # noqa: BLE001 - preserve earlier stage failure
            report["passed"] = False
            report["summary_failure"] = {"type": type(exc).__name__, "message": str(exc)}
        report["duration_s"] = time.monotonic() - started
        (output / "local-ci.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--total-timeout", type=float, default=900)
    parser.add_argument("--stage-timeout", type=float, default=300)
    parser.add_argument("--summary-timeout", type=float, default=10)
    args = parser.parse_args()
    previous_handler = signal.signal(signal.SIGTERM, handle_termination)
    try:
        result = run(
            args.output,
            total_timeout=args.total_timeout,
            stage_timeout=args.stage_timeout,
            summary_timeout=args.summary_timeout,
        )
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "cancelled": result.get("cancelled", False),
                "stages": len(result["stages"]),
            }
        )
    )
    raise SystemExit(exit_code(result))
