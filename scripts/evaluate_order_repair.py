"""Exhaustively vary hidden pair conditions on a four-case synthetic fixture."""

import json
from collections import Counter
from itertools import combinations, permutations

from scripts.isolate_test_order import audit_orders, repair_orders, validate_exception


def evaluate():
    known = ["alms", "lams", "amls", "alsm", "smla", "amsl", "aslm", "lasm", "lmas"]
    universe = ["".join(p) for p in permutations("alms")]
    baseline = {o for o in universe if o.index("a") < o.index("l") and o.index("m") < o.index("s")}
    rows = [
        {"order": list(o), "verdict": "reproduced" if o in baseline else "passed"} for o in known
    ]
    discovery = {"seeds": [41, 42], "orders": rows[:5]}
    challenge = {
        "orders": rows[5:],
        "rules": [],
        "compound_rules": [
            {"operator": "and", "conditions": [["a", "l"], ["m", "s"]], "status": "supported"}
        ],
    }
    # Count distinct observable behaviours once, including equivalent clauses.
    behaviours = set()
    for width in range(1, 4):
        for clause in combinations(list(permutations("alms", 2)), width):
            hits = {o for o in universe if all(o.index(a) < o.index(b) for a, b in clause)}
            for failures in (baseline | hits, baseline - hits):
                changes = failures ^ baseline
                if changes and changes.isdisjoint(known):
                    behaviours.add(frozenset(failures))
    counts = Counter()
    for failures in behaviours:

        def trial(order, seed, failures=failures):
            return "reproduced" if "".join(order) in failures else "passed"

        for seed in range(20):
            audit = audit_orders(discovery, challenge, 12, seed, trial)
            report = repair_orders(discovery, challenge, audit, 18, 1, trial)
            if report["status"] != "completed":
                counts[report["status"]] += 1
                continue
            (patch,) = report["rules"]
            first = validate_exception(
                audit["rules"][0], {**patch, "when_all": patch["first_candidate"]}, report["orders"]
            )
            counts["first_improved"] += first["status"] == "improved"
            counts["first_errors"] += len(first["repaired_errors"])
            counts["first_with_regression"] += bool(first["regression_indices"])
            counts[patch["status"]] += 1
            counts["with_regression"] += bool(patch["regression_indices"])
            counts["baseline_errors"] += len(patch["baseline_errors"])
            counts["repaired_errors"] += len(patch["repaired_errors"])
    return {"behaviours": len(behaviours), "runs": len(behaviours) * 20, **counts}


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True))
