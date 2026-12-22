"""Offline selection of a single retry from paired physical rollouts."""

from math import isfinite

WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)


def band(primary, secondary):
    if not all(isfinite(x) and 0.20 <= x <= 0.49 for x in (primary, secondary)):
        raise ValueError("invalid tabletop estimate")
    return "wide" if abs(primary - secondary) >= 0.08 else "near"


def fit_retries(rows):
    """Prefer the smallest intervention on ties. Never tune on a successful pick."""
    policy = {}
    for group in ("near", "wide"):
        samples = [row for row in rows if row["eligible"] and band(*row["estimates"]) == group]
        scores = [
            sum(row["branches"][i]["success"] for row in samples) for i in range(len(WEIGHTS))
        ]
        best = scores.index(max(scores))
        policy[group] = {
            "samples": len(samples),
            "scores": scores,
            "index": best if len(samples) >= 4 and scores[best] > scores[0] else 0,
        }
    return policy


def retry_index(policy, primary, secondary):
    return policy[band(primary, secondary)]["index"]
