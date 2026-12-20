"""Reduce a failing test prefix using isolated, fixed-seed unittest runs."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from embodied_agent.ci_comparison import failure_events, load_report, outcomes, traceback_digest
from scripts.recheck_subtests import check_environment, environment_snapshot, observations


def signature(report, parent, test):
    return sorted(
        (category, traceback_digest(trace))
        for category, identity, trace in failure_events(report).get(parent, [])
        if identity == test
    )


def reduce_prefix(prefix, reproduces):
    """Try contiguous deletions, then individual deletions until none succeed."""
    width = max(1, len(prefix) // 2)
    while width:
        start = 0
        while start < len(prefix):
            candidate = prefix[:start] + prefix[start + width :]
            if candidate and reproduces(candidate):
                prefix = candidate
                start = 0
            else:
                start += width
        width //= 2
    return prefix


def order_controls(prefix, seeds, budget, trial):
    """Compare deletions and adjacent swaps against two controls under each seed."""
    variants = []
    for name in prefix:
        variants.append({"operation": "remove", "cases": [name], "results": []})
    for index in range(len(prefix) - 1):
        variants.append({"operation": "swap", "cases": prefix[index : index + 2], "results": []})
    per_seed = 2 + len(variants) if len(prefix) > 1 else 2
    batches = []
    for seed in seeds:
        if (len(batches) + 1) * per_seed > budget:
            break
        alone = trial([], seed)
        replay = trial(prefix, seed)
        valid = alone == "passed" and replay == "reproduced"
        batches.append({"seed": seed, "alone": alone, "replay": replay, "valid": valid})
        for index, variant in enumerate(variants):
            if variant["operation"] == "remove":
                candidate = prefix[:index] + prefix[index + 1 :]
            else:
                position = index - len(prefix)
                candidate = prefix.copy()
                candidate[position : position + 2] = reversed(variant["cases"])
            outcome = trial(candidate, seed) if candidate else alone
            variant["results"].append({"seed": seed, "outcome": outcome, "valid_control": valid})
    for variant in variants:
        outcomes = [row["outcome"] for row in variant["results"] if row["valid_control"]]
        variant["passed"] = outcomes.count("passed")
        variant["reproduced"] = outcomes.count("reproduced")
        variant["inconclusive"] = len(outcomes) - variant["passed"] - variant["reproduced"]
        if len(outcomes) != len(seeds) or variant["inconclusive"]:
            variant["conclusion"] = "insufficient_evidence"
        elif variant["passed"] == len(seeds):
            variant["conclusion"] = "passed_after_change"
        elif variant["reproduced"] == len(seeds):
            variant["conclusion"] = "failure_persisted"
        else:
            variant["conclusion"] = "mixed"
    return {
        "requested_seeds": len(seeds),
        "completed_seeds": len(batches),
        "valid_seeds": sum(batch["valid"] for batch in batches),
        "trials_per_seed": per_seed,
        "budget": budget,
        "controls": batches,
        "variants": variants,
    }


def isolate(
    source, parent, test, output, seed, budget, timeout, *, control_seeds=0, control_budget=60
):
    report, digest = load_report(source)
    expected = signature(report, parent, test)
    ids = [row["test"] for row in report["test_timings"]]
    if not expected or parent not in ids:
        raise ValueError("target requires a timed parent and matching failure in the source report")
    prefix = ids[: ids.index(parent)]
    output.mkdir(parents=True, exist_ok=False)
    snapshot = environment_snapshot()
    result = {
        "schema": 1,
        "source_sha256": digest,
        "parent_test": parent,
        "test": test,
        "hash_seed": seed,
        "trial_budget": budget,
        "timeout_seconds": timeout,
        "original_prefix": prefix,
        "expected_failures": expected,
        "status": "running",
        "trials": [],
    }
    path = output / "isolation.json"

    def save():
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(result, indent=2) + "\n")
        temp.replace(path)

    def trial(before, trial_seed=seed):
        check_environment(snapshot, environment_snapshot())
        folder = output / f"trial-{len(result['trials']) + 1}"
        selected = [*before, parent]
        with folder.with_suffix(".log").open("x") as log:
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from scripts.recheck_subtests import worker; worker()",
                    str(folder),
                    str(trial_seed),
                    "ordered",
                ],
                input=json.dumps(selected),
                env=dict(os.environ, PYTHONHASHSEED=str(trial_seed)),
                text=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=True,
            )
        check_environment(snapshot, environment_snapshot())
        actual, checksum = load_report(folder / "tests.json")
        if [row["test"] for row in actual["test_timings"]] != selected:
            raise ValueError("executed order differs from requested order")
        observed = signature(actual, parent, test)
        row = next(observations(actual, [(parent, test)]))
        if observed == expected:
            outcome = "reproduced"
        elif observed:
            outcome = "different_failure"
        elif (
            parent == test
            and outcomes(actual).get(parent) == "passed"
            or row["successes"]
            and not row["skips"]
        ):
            outcome = "passed"
        else:
            outcome = "inconclusive"
        result["trials"].append(
            {
                "folder": folder.name,
                "hash_seed": trial_seed,
                "prefix": before,
                "outcome": outcome,
                "sha256": checksum,
                "observed_tracebacks": observed,
                **row,
            }
        )
        save()
        return outcome

    save()
    try:
        baseline = trial([])
        if baseline != "passed":
            result["status"] = "fails_alone" if baseline == "reproduced" else "inconclusive"
        elif not prefix or trial(prefix) != "reproduced":
            result["status"] = "prefix_not_reproduced"
        else:
            best = prefix

            def reproduces(candidate):
                nonlocal best
                if len(result["trials"]) >= budget - 2:
                    raise StopIteration
                if trial(candidate) == "reproduced":
                    best = candidate
                    return True
                return False

            try:
                reduce_prefix(prefix, reproduces)
                result["search_complete"] = True
            except StopIteration:
                result["search_complete"] = False
            result["reduced_prefix"] = best
            control = trial([])
            repeat = trial(best)
            result["status"] = (
                "confirmed" if control == "passed" and repeat == "reproduced" else "unstable"
            )
            if control_seeds and result["status"] == "confirmed":
                result["status"] = "checking_controls"
                save()
                controls = order_controls(
                    best, range(seed, seed + control_seeds), control_budget, trial
                )
                result["order_controls"] = controls
                if controls["completed_seeds"] < control_seeds:
                    result["status"] = "control_budget_exhausted"
                elif controls["valid_seeds"] < control_seeds:
                    result["status"] = "unstable"
                else:
                    result["status"] = "confirmed"
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        result.update(status="incomplete", error=str(exc))
        save()
        raise
    save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", nargs=2, required=True, metavar=("PARENT", "TEST"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--budget", type=int, default=24)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument(
        "--control-seeds",
        type=int,
        default=0,
        help="repeat deletion and swap controls over this many consecutive hash seeds",
    )
    parser.add_argument(
        "--control-budget",
        type=int,
        default=60,
        help="additional process limit for whole control batches",
    )
    args = parser.parse_args()
    if (
        not 0 <= args.control_seeds <= 20
        or args.seed + args.control_seeds > 2**32
        or args.control_budget < 1
    ):
        parser.error(
            "expected 0–20 control seeds within the 32-bit range and a positive control budget"
        )
    if not 1 <= args.seed < 2**32 or args.budget < 4 or args.timeout < 1:
        parser.error("expected a positive 32-bit seed, at least four trials and a positive timeout")
    try:
        result = isolate(
            args.source,
            *args.target,
            args.output,
            args.seed,
            args.budget,
            args.timeout,
            control_seeds=args.control_seeds,
            control_budget=args.control_budget,
        )
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 3
    print(
        json.dumps(
            {
                "status": result["status"],
                "trials": len(result["trials"]),
                "reduced_prefix": result.get("reduced_prefix"),
                "order_controls": result.get("order_controls"),
            }
        )
    )
    return 0 if result["status"] == "confirmed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
