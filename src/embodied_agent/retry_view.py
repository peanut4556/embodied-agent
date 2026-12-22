"""One synchronous, bounded multi-view check after an empty grasp."""

import math
from itertools import combinations


def confirm_target(locate):
    """Require an unambiguous agreeing pair, requesting a third view only on demand."""
    observations = []
    valid = {}
    for view in ("primary", "left", "right"):
        try:
            point = tuple(float(v) for v in locate(view))
            if len(point) != 3 or not all(map(math.isfinite, point)):
                raise ValueError("invalid position")
            x, y, z = point
            if not (0.20 <= x <= 0.49 and abs(y) <= 0.015 and 0.020 <= z <= 0.030):
                raise ValueError("outside retry region")
        except (ValueError, TypeError, OverflowError) as exc:
            observations.append({"view": view, "error": str(exc)[:256]})
        else:
            valid[view] = point
            observations.append({"view": view, "xyz": point})
        if len(valid) == 2 and math.dist(*valid.values()) <= 0.006:
            break
    pairs = [(a, b) for a, b in combinations(valid, 2) if math.dist(valid[a], valid[b]) <= 0.006]
    target = None
    if len(pairs) == 1:
        a, b = pairs[0]
        target = tuple((u + v) / 2 for u, v in zip(valid[a], valid[b], strict=True))
    return {
        "target": target,
        "observations": observations,
        "pairs": pairs,
        "status": "confirmed" if target else "ambiguous" if pairs else "insufficient",
    }
