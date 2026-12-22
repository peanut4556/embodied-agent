"""Paired fresh rendered vision vs physical edge probing after an empty grasp."""

import argparse
import copy
import json
import random
from pathlib import Path

import mujoco
import numpy as np

from embodied_agent.retry_view import confirm_target
from embodied_agent.tactile_retry import probe
from scripts.evaluate_active_retry import cases, render
from scripts.evaluate_grasp_retry import EstimatedWorld, execute, first_attempt


def design():
    for fault, case in cases():
        if fault == "common_bias":
            yield "regression", case, 0.055
    rng = random.Random(60792)
    for i in range(24):
        x = rng.uniform(0.286, 0.394)
        case = {
            "x": x,
            "y": rng.uniform(-0.012, 0.012),
            "yaw": rng.uniform(-45, 45),
            "estimates": [x + rng.choice([-1, 1]) * rng.uniform(0.043, 0.079), x],
        }
        yield "clean", case, 0.0
        yield "shifted", case, (-1 if i % 2 else 1) * rng.uniform(0.035, 0.073)


def run(world, case, bias, *, fast_release=True):
    world.reset()
    row = first_attempt(world, case)
    row["bias"] = bias
    if not row["eligible"]:
        return row
    snapshot = world.data

    def locate(view):
        world.data = copy.copy(snapshot)
        point = render(world, view)
        point[0] += bias
        return point

    decision = confirm_target(locate)
    row["decision"] = decision
    target = decision["target"]
    if target is None:
        return row
    world.data = copy.copy(snapshot)
    row["vision"] = execute(world, target)
    world.data = copy.copy(snapshot)
    # Displacement is evaluated only, never returned to the motion controller.
    initial = snapshot.qpos[5:8].copy()
    maximum = 0.0

    def observe():
        nonlocal maximum
        maximum = max(maximum, float(np.linalg.norm(world.data.qpos[5:8] - initial)))

    result = probe(world, target, observe=observe, fast_release=fast_release)
    row["probe"] = result
    row["max_displacement_mm"] = maximum * 1000
    row["vision_error_mm"] = 1000 * abs(target[0] - initial[0])
    if result["target"] is not None:
        row["probe_error_mm"] = 1000 * abs(result["target"][0] - world.data.qpos[5])
        row["touch"] = execute(world, result["target"])
    return row


def summarize(rows):
    trials = [r for r in rows if "probe" in r]
    pairs = [(r["vision"]["success"], r.get("touch", {}).get("success", False)) for r in trials]
    initial = sum(r["initial"]["success"] for r in rows)
    return {
        "cases": len(rows),
        "initial": initial,
        "eligible": sum(r["eligible"] for r in rows),
        "probed": len(trials),
        "confirmed": sum("touch" in r for r in trials),
        "vision": initial + sum(a for a, _ in pairs),
        "touch": initial + sum(b for _, b in pairs),
        "rescued": sum(b and not a for a, b in pairs),
        "lost": sum(a and not b for a, b in pairs),
        "max_displacement_mm": max((r["max_displacement_mm"] for r in trials), default=None),
        "peak_normal_n": max((r["probe"]["peak_normal_n"] for r in trials), default=None),
        "max_error_mm": max((r["probe_error_mm"] for r in trials if "touch" in r), default=None),
        "mean_probe_seconds": sum(r["probe"]["seconds"] for r in trials) / len(trials)
        if trials
        else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--slow-release", action="store_true")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    world = EstimatedWorld(perception="rgbd", perception_size_mode="oriented")
    groups = {}
    try:
        for group, case, bias in design():
            groups.setdefault(group, []).append(
                run(world, case, bias, fast_release=not args.slow_release)
            )
    finally:
        world.close()
    scores = {name: summarize(rows) for name, rows in groups.items()}
    print(scores)
    report = {
        "fast_release": not args.slow_release,
        "mujoco": mujoco.__version__,
        "scores": scores,
        "groups": groups,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
