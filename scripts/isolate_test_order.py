"""Reduce a failing test prefix using isolated, fixed-seed unittest runs."""

import argparse
import json
import math
import os
import subprocess
import sys
from itertools import chain, combinations, permutations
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


def order_verdict(values):
    if all(value == "reproduced" for value in values):
        return "reproduced"
    if all(value == "passed" for value in values):
        return "passed"
    return "mixed" if set(values) <= {"passed", "reproduced"} else "inconclusive"


def challenge_orders(discovery, budget, trial):
    """Freeze single precedence rules before testing them on unseen orders."""
    rows = discovery["orders"]
    seeds = discovery["seeds"]
    prefix = rows[0]["order"]
    known = {tuple(row["order"]) for row in rows}
    stable = [row for row in rows if row["verdict"] in ("passed", "reproduced")]
    result = {"budget": budget, "trials": 0, "rules": [], "orders": []}
    if {row["verdict"] for row in stable} != {"passed", "reproduced"}:
        result["status"] = "missing_contrast"
        return result
    positions = [
        ({case: i for i, case in enumerate(row["order"])}, row["verdict"] == "reproduced")
        for row in stable
    ]
    # The original prefix always reproduces, so it determines each direction.
    rules = [
        (a, b)
        for a, b in combinations(prefix, 2)
        if all((pos[a] < pos[b]) == failed for pos, failed in positions)
    ]
    if not rules:
        result["status"] = "no_single_pair_fits"
        return result
    capacity = budget // len(seeds)
    # Swap candidate endpoints in both directions before filling the remaining budget.
    candidates = {}
    for a, b in rules:
        if len(candidates) >= capacity:
            break
        for base in (prefix, list(reversed(prefix))):
            swapped = base.copy()
            i, j = swapped.index(a), swapped.index(b)
            swapped[i], swapped[j] = swapped[j], swapped[i]
            order = tuple(swapped)
            if order not in known:
                candidates[order] = None
            if len(candidates) >= capacity:
                break
    for order in permutations(prefix):
        if len(candidates) >= capacity:
            break
        if order not in known:
            candidates[order] = None
    for order in candidates:
        outcomes_by_seed = [trial(list(order), seed) for seed in seeds]
        result["orders"].append(
            {
                "order": list(order),
                "outcomes": outcomes_by_seed,
                "verdict": order_verdict(outcomes_by_seed),
            }
        )
    result["trials"] = len(candidates) * len(seeds)
    for before, after in rules:
        mismatches = []
        confirmed = {"passed": 0, "reproduced": 0}
        for index, row in enumerate(result["orders"]):
            order = row["order"]
            predicted = "reproduced" if order.index(before) < order.index(after) else "passed"
            if row["verdict"] in confirmed:
                if row["verdict"] == predicted:
                    confirmed[predicted] += 1
                else:
                    mismatches.append(index)
        status = "insufficient_evidence"
        if mismatches:
            status = "refuted"
        elif all(confirmed.values()) and sum(confirmed.values()) == len(candidates):
            status = "supported"
        result["rules"].append(
            {
                "before": before,
                "after": after,
                "status": status,
                "matched": confirmed,
                "counterexample_indices": mismatches,
            }
        )
    result["status"] = (
        "tested"
        if candidates
        else "no_unseen_orders"
        if discovery["complete"]
        else "insufficient_budget"
    )
    return result


def explore_orders(prefix, controls, budget, trial):
    """Reuse paired controls and spend additional trials only on unseen orders."""
    seeds = [row["seed"] for row in controls["controls"]]
    known = {tuple(prefix): ["reproduced"] * len(seeds)}
    for variant in controls["variants"]:
        if variant["operation"] == "swap":
            left, right = variant["cases"]
            start = prefix.index(left)
            order = prefix.copy()
            order[start : start + 2] = [right, left]
            known[tuple(order)] = [row["outcome"] for row in variant["results"]]
    reused = len(known)
    remaining = budget
    for order in chain([tuple(reversed(prefix))], permutations(prefix)):
        if remaining < len(seeds):
            break
        if order in known:
            continue
        known[order] = [trial(list(order), seed) for seed in seeds]
        remaining -= len(seeds)

    outcomes_by_order = []
    reproductions = []
    passes = set()
    for order, values in known.items():
        verdict = order_verdict(values)
        if verdict == "reproduced":
            reproductions.append(order)
        elif verdict == "passed":
            passes.add(order)
        outcomes_by_order.append({"order": list(order), "outcomes": values, "verdict": verdict})

    # An adjacent swap leaves every other pairwise ordering intact.
    contrasts = {}
    for order in reproductions:
        for index in range(len(order) - 1):
            left, right = order[index : index + 2]
            swapped = order[:index] + (right, left) + order[index + 2 :]
            if swapped in passes:
                contrasts.setdefault((left, right), []).append(list(order))
    pairs = []
    for (left, right), examples in sorted(contrasts.items()):
        pairs.append(
            {
                "before": left,
                "after": right,
                "failing_orders": examples,
                "consistent_in_all_reproductions": all(
                    order.index(left) < order.index(right) for order in reproductions
                ),
            }
        )
    total = math.factorial(len(prefix))
    return {
        "seeds": seeds,
        "possible_orders": total,
        "tested_orders": len(known),
        "complete": len(known) == total,
        "reused_orders": reused,
        "additional_trials": budget - remaining,
        "reproduced_orders": len(reproductions),
        "passed_orders": len(passes),
        "orders": outcomes_by_order,
        "adjacent_contrasts": pairs,
    }


def isolate(
    source,
    parent,
    test,
    output,
    seed,
    budget,
    timeout,
    *,
    control_seeds=0,
    control_budget=60,
    permutation_budget=0,
    challenge_budget=0,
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
                    if permutation_budget:
                        result["status"] = "exploring_orders"
                        save()
                        result["permutations"] = explore_orders(
                            best, controls, permutation_budget, trial
                        )
                        if challenge_budget:
                            result["status"] = "challenging_orders"
                            save()
                            result["challenge"] = challenge_orders(
                                result["permutations"], challenge_budget, trial
                            )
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
    parser.add_argument(
        "--permutation-budget",
        type=int,
        default=0,
        help="additional process budget for complete cross-seed order comparisons",
    )
    parser.add_argument(
        "--challenge-budget",
        type=int,
        default=0,
        help="extra process budget to challenge discovered order rules on unseen permutations",
    )
    args = parser.parse_args()
    if args.challenge_budget < 0 or (args.challenge_budget and not args.permutation_budget):
        parser.error("a positive challenge budget requires --permutation-budget")
    if args.permutation_budget < 0 or (args.permutation_budget and not args.control_seeds):
        parser.error("a positive permutation budget requires --control-seeds")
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
            permutation_budget=args.permutation_budget,
            challenge_budget=args.challenge_budget,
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
                "challenge": result.get("challenge"),
                "consistent_pairs": [
                    [pair["before"], pair["after"]]
                    for pair in result.get("permutations", {}).get("adjacent_contrasts", [])
                    if pair["consistent_in_all_reproductions"]
                ],
                "permutation_summary": {
                    key: value
                    for key, value in result.get("permutations", {}).items()
                    if key not in ("orders", "adjacent_contrasts")
                },
            }
        )
    )
    return 0 if result["status"] == "confirmed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
