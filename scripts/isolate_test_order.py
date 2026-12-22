"""Reduce a failing test prefix using isolated, fixed-seed unittest runs."""

import argparse
import json
import math
import os
import random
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


def fit_compound_rules(prefix, positions):
    """Fit both directions of each comparison using one bit per stable order."""
    mask = (1 << len(positions)) - 1
    failures = sum(1 << index for index, (_, failed) in enumerate(positions) if failed)
    comparisons = {}
    for left, right in combinations(prefix, 2):
        bits = sum(1 << index for index, (pos, _) in enumerate(positions) if pos[left] < pos[right])
        comparisons[left, right] = bits
        comparisons[right, left] = mask ^ bits
    rules = []
    for (first, a), (second, b) in combinations(comparisons.items(), 2):
        if a & b == failures:
            rules.append(("and", first, second))
        if a | b == failures:
            rules.append(("or", first, second))
    return rules


def predict_order(order, operator, pairs):
    conditions = tuple(order.index(a) < order.index(b) for a, b in pairs)
    failed = any(conditions) if operator == "or" else all(conditions)
    return conditions, "reproduced" if failed else "passed"


def adaptive_challenge(prefix, known, hypotheses, capacity, seeds, trial, result):
    """Choose a balanced split, breaking ties by unseen truth patterns."""
    if len(prefix) > 7:
        raise ValueError("adaptive challenges support up to seven reduced cases")
    pool = [order for order in permutations(prefix) if order not in known]
    remaining = {rule: set() for rule in hypotheses}
    result["selection_steps"] = []
    reason = "budget"
    while len(result["orders"]) < capacity:
        if not remaining:
            reason = "all_refuted"
            break
        if not pool:
            reason = "orders_exhausted"
            break
        best_score = (0, 0)
        choice = None
        for order in pool:
            predicted_failures = novel = 0
            for (operator, pairs), observed in remaining.items():
                pattern, prediction = predict_order(order, operator, pairs)
                predicted_failures += prediction == "reproduced"
                novel += pattern not in observed
            score = (min(predicted_failures, len(remaining) - predicted_failures), novel)
            if score > best_score:
                best_score = score
                choice = order
        if choice is None:
            reason = "no_new_contrast"
            break
        pool.remove(choice)
        before = len(remaining)
        outcomes = [trial(list(choice), seed) for seed in seeds]
        verdict = order_verdict(outcomes)
        result["orders"].append({"order": list(choice), "outcomes": outcomes, "verdict": verdict})
        if verdict in ("passed", "reproduced"):
            for rule in list(remaining):
                pattern, prediction = predict_order(choice, *rule)
                if prediction != verdict:
                    del remaining[rule]
                else:
                    remaining[rule].add(pattern)
        result["selection_steps"].append(
            {
                "rules_before": before,
                "rules_after": len(remaining),
                "minority_predictions": best_score[0],
                "new_patterns": best_score[1],
            }
        )
    result["stop_reason"] = reason


def evaluate_rule(rows, operator, pairs):
    matches = {"passed": 0, "reproduced": 0}
    counterexamples = []
    patterns = set()
    for index, row in enumerate(rows):
        if row["verdict"] not in matches:
            continue
        conditions, predicted = predict_order(row["order"], operator, pairs)
        patterns.add(conditions)
        if predicted == row["verdict"]:
            matches[predicted] += 1
        else:
            counterexamples.append(index)
    status = "insufficient_evidence"
    if counterexamples:
        status = "refuted"
    elif len(patterns) == 2 ** len(pairs) and sum(matches.values()) == len(rows):
        status = "supported"
    return {
        "status": status,
        "matched": matches,
        "counterexample_indices": counterexamples,
        "tested_patterns": len(patterns),
    }


def challenge_orders(discovery, budget, trial, *, compound=False, adaptive=False):
    """Freeze precedence rules before testing them on unseen orders."""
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
    if compound and len(prefix) > 10:
        raise ValueError("compound search supports up to 10 reduced cases")
    combined = fit_compound_rules(prefix, positions) if compound else []
    if not rules and not combined:
        result["status"] = "no_rule_fits" if compound else "no_single_pair_fits"
        return result
    capacity = budget // len(seeds)
    if adaptive:
        hypotheses = [("single", (pair,)) for pair in rules]
        hypotheses.extend((op, (a, b)) for op, a, b in combined)
        adaptive_challenge(prefix, known, hypotheses, capacity, seeds, trial, result)
    else:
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
    result["trials"] = len(result["orders"]) * len(seeds)
    for before, after in rules:
        result["rules"].append(
            {
                "before": before,
                "after": after,
                **evaluate_rule(result["orders"], "single", [(before, after)]),
            }
        )
    if compound:
        result["compound_rules"] = [
            {
                "operator": operator,
                "conditions": [list(first), list(second)],
                **evaluate_rule(result["orders"], operator, [first, second]),
            }
            for operator, first, second in combined
        ]
    result["status"] = (
        "tested"
        if result["orders"]
        else "no_unseen_orders"
        if discovery["complete"]
        else "insufficient_budget"
    )
    return result


def missed_order_limit(population, sampled):
    """Largest counterexample count still giving >= 5% chance of zero hits."""
    total = math.comb(population, sampled)
    low, high = 0, population - sampled
    while low < high:
        mid = (low + high + 1) // 2
        if 20 * math.comb(population - mid, sampled) >= total:
            low = mid
        else:
            high = mid - 1
    return low


def audit_orders(discovery, challenge, budget, sample_seed, trial):
    """Freeze the survivors and sample unused permutations without replacement."""
    rules = [
        rule
        for rule in challenge["rules"] + challenge.get("compound_rules", [])
        if rule["status"] == "supported"
    ]
    seeds = discovery["seeds"]
    result = {"budget": budget, "sample_seed": sample_seed, "orders": [], "rules": [], "trials": 0}
    if not rules:
        return {**result, "status": "no_supported_rules"}
    used = {tuple(row["order"]) for row in discovery["orders"] + challenge["orders"]}
    pool = [order for order in permutations(discovery["orders"][0]["order"]) if order not in used]
    result["population"] = len(pool)
    if not pool:
        return {**result, "status": "no_unseen_orders"}
    count = min(len(pool), budget // len(seeds))
    if not count:
        return {**result, "status": "insufficient_budget"}
    result["seeds"] = seeds
    result["remaining"] = len(pool) - count
    limit = missed_order_limit(len(pool), count)
    selected = random.Random(sample_seed).sample(pool, count)
    for order in selected:
        outcomes_by_seed = [trial(list(order), seed) for seed in seeds]
        result["orders"].append(
            {
                "order": list(order),
                "outcomes": outcomes_by_seed,
                "verdict": order_verdict(outcomes_by_seed),
            }
        )
    result["trials"] = count * len(seeds)
    for rule in rules:
        operator = rule.get("operator", "single")
        pairs = rule["conditions"] if "conditions" in rule else [[rule["before"], rule["after"]]]
        evidence = evaluate_rule(result["orders"], operator, pairs)
        if evidence["counterexample_indices"]:
            status = "refuted"
        elif sum(evidence["matched"].values()) < count:
            status = "inconclusive"
        else:
            status = "all_sampled_matched"
            evidence["counterexamples_upper_95"] = limit
        result["rules"].append(
            {"operator": operator, "conditions": pairs, **evidence, "status": status}
        )
    result["status"] = "completed"
    return result


def fit_exception(rule, rows):
    """Find the shortest conjunction that fixes every stable error without regressions."""
    predictions = [
        predict_order(row["order"], rule["operator"], rule["conditions"])[1] for row in rows
    ]
    errors = [i for i, row in enumerate(rows) if row["verdict"] != predictions[i]]
    targets = {rows[i]["verdict"] for i in errors}
    if len(targets) != 1:
        return None
    target = targets.pop()
    # Rows already predicted as target cannot be affected by this override.
    protected = [
        row["order"]
        for row, prediction in zip(rows, predictions, strict=True)
        if prediction != target and row["verdict"] == prediction
    ]
    masks = {}
    for a, b in combinations(rows[errors[0]]["order"], 2):
        if all(rows[i]["order"].index(a) < rows[i]["order"].index(b) for i in errors):
            masks[a, b] = sum(
                1 << i for i, order in enumerate(protected) if order.index(a) < order.index(b)
            )
    for width in range(1, 4):
        fits = []
        for pairs in combinations(masks, width):
            hits = (1 << len(protected)) - 1
            for pair in pairs:
                hits &= masks[pair]
            if not hits:
                fits.append(pairs)
        if fits:
            # Apply the override only where every equally short fit agrees.
            consensus = dict.fromkeys(chain.from_iterable(fits))
            return {
                "override": target,
                "when_all": [list(pair) for pair in consensus],
                "first_candidate": [list(pair) for pair in fits[0]],
                "minimal_candidates": len(fits),
                "training_errors_fixed": len(errors),
            }
    return None


def validate_exception(base, patch, rows):
    wins, losses, old_errors, new_errors, unknown = [], [], [], [], []
    for i, row in enumerate(rows):
        observed = row["verdict"]
        if observed not in ("passed", "reproduced"):
            unknown.append(i)
            continue
        order = row["order"]
        before = predict_order(order, base["operator"], base["conditions"])[1]
        after = (
            patch["override"]
            if all(order.index(a) < order.index(b) for a, b in patch["when_all"])
            else before
        )
        if before != observed:
            old_errors.append(i)
        if after != observed:
            new_errors.append(i)
        if before != after:
            (wins if after == observed else losses).append(i)
    status = "refuted" if new_errors else "inconclusive" if unknown or not wins else "improved"
    return {
        "status": status,
        "baseline_errors": old_errors,
        "repaired_errors": new_errors,
        "fixed_indices": wins,
        "regression_indices": losses,
        "unstable_indices": unknown,
    }


def repair_orders(discovery, challenge, audit, budget, sample_seed, trial):
    """Freeze one correction per refuted rule before drawing a fresh holdout."""
    seeds = discovery["seeds"]
    history = discovery["orders"] + challenge["orders"] + audit["orders"]
    stable = [row for row in history if row["verdict"] in ("passed", "reproduced")]
    result = {
        "budget": budget,
        "sample_seed": sample_seed,
        "seeds": seeds,
        "trials": 0,
        "orders": [],
        "rules": [],
        "excluded_unstable": len(history) - len(stable),
    }
    for index, rule in enumerate(audit["rules"]):
        if rule["status"] != "refuted":
            continue
        patch = fit_exception(rule, stable)
        result["rules"].append(
            {
                "audit_rule_index": index,
                "status": "untested" if patch else "no_fit",
                **(patch or {}),
            }
        )
    if not result["rules"]:
        return {**result, "status": "no_refuted_rules"}
    candidates = [r for r in result["rules"] if r["status"] == "untested"]
    if not candidates:
        return {**result, "status": "no_fit"}
    used = {tuple(row["order"]) for row in history}
    pool = [o for o in permutations(history[0]["order"]) if o not in used]
    result["population"] = len(pool)
    count = min(len(pool), budget // len(seeds))
    if not count:
        return {**result, "status": "insufficient_budget" if pool else "no_unseen_orders"}
    for order in random.Random(sample_seed).sample(pool, count):
        values = [trial(list(order), seed) for seed in seeds]
        result["orders"].append(
            {"order": list(order), "outcomes": values, "verdict": order_verdict(values)}
        )
    result["trials"] = count * len(seeds)
    for patch in candidates:
        base = audit["rules"][patch["audit_rule_index"]]
        patch.update(validate_exception(base, patch, result["orders"]))
    return {**result, "status": "completed"}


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
    compound=False,
    adaptive=False,
    audit_budget=0,
    audit_seed=0,
    repair_budget=0,
    repair_seed=1,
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
                                result["permutations"],
                                challenge_budget,
                                trial,
                                compound=compound,
                                adaptive=adaptive,
                            )
                            if audit_budget:
                                result["status"] = "auditing_orders"
                                save()
                                result["audit"] = audit_orders(
                                    result["permutations"],
                                    result["challenge"],
                                    audit_budget,
                                    audit_seed,
                                    trial,
                                )
                                if repair_budget:
                                    result["status"] = "repairing_orders"
                                    save()
                                    result["repair"] = repair_orders(
                                        result["permutations"],
                                        result["challenge"],
                                        result["audit"],
                                        repair_budget,
                                        repair_seed,
                                        trial,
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
    parser.add_argument(
        "--compound-rules",
        action="store_true",
        help="challenge two precedence conditions joined by AND or OR",
    )
    parser.add_argument(
        "--adaptive-challenge",
        action="store_true",
        help="prioritize rule disagreements and uncovered truth patterns (up to seven cases)",
    )
    parser.add_argument(
        "--audit-budget",
        type=int,
        default=0,
        help="additional trials for random unseen orders after adaptive selection",
    )
    parser.add_argument(
        "--audit-seed", type=int, default=0, help="reproducible permutation sampling seed"
    )
    parser.add_argument(
        "--repair-budget",
        type=int,
        default=0,
        help="fresh trials to validate exception rules learned from audit counterexamples",
    )
    parser.add_argument(
        "--repair-seed", type=int, default=1, help="sampling seed for repair validation"
    )
    args = parser.parse_args()
    if args.repair_budget < 0 or (args.repair_budget and not args.audit_budget):
        parser.error("a positive repair budget requires --audit-budget")
    if args.audit_budget < 0 or (args.audit_budget and not args.adaptive_challenge):
        parser.error("a positive audit budget requires --adaptive-challenge")
    if args.adaptive_challenge and not args.challenge_budget:
        parser.error("--adaptive-challenge requires --challenge-budget")
    if args.compound_rules and not args.challenge_budget:
        parser.error("--compound-rules requires --challenge-budget")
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
            compound=args.compound_rules,
            adaptive=args.adaptive_challenge,
            audit_budget=args.audit_budget,
            audit_seed=args.audit_seed,
            repair_budget=args.repair_budget,
            repair_seed=args.repair_seed,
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
                "audit": result.get("audit"),
                "repair": result.get("repair"),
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
