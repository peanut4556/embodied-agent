"""Paired MuJoCo retry experiment using synthetic competing localization estimates."""

import argparse
import copy
import json
import math
import random
from pathlib import Path

import mujoco
import numpy as np

from embodied_agent.grasp_quality import GraspQuality
from embodied_agent.grasp_retry import WEIGHTS, fit_retries, retry_index
from embodied_agent.physics import PhysicsWorld


def scenes(training, stress=False):
    rng = random.Random(7151 if training else 9253)
    positions = [0.302, 0.346, 0.384] if training else [0.291, 0.327, 0.359, 0.397]
    profiles = {"aligned": (2, 8), "offset": (49, -8), "opposed": (56, -53), "asymmetric": (71, 16)}
    if stress:
        positions = [0.314, 0.378]
        profiles = {"shared": (55, 48), "overshoot": (49, -94)}
        rng = random.Random(1776)
    for x in positions:
        for yaw in [12, 42] if training else [6, 28, 39]:
            for side in (-1, 1):
                for profile, (first, second) in profiles.items():
                    yield {
                        "profile": profile,
                        "x": x,
                        "yaw": yaw * side,
                        "y": rng.uniform(-0.008, 0.008),
                        "estimates": [
                            x + side * (v + rng.uniform(-4, 4)) / 1000 for v in (first, second)
                        ],
                    }


class EstimatedWorld(PhysicsWorld):
    def locate_block(self):
        if isinstance(self.estimate, tuple):
            return np.array(self.estimate)
        return np.array([self.estimate, 0.0, 0.025])


def execute(world, estimate):
    world.estimate = estimate
    quality = GraspQuality(50)
    for action in ("pick", "place", "settle"):
        if action != "settle":
            world.begin(action, {"object": "red_block", "destination": "box"})
        for _ in range(60 if action == "settle" else 300):
            # Capture contact before tick updates ctrl, score the new command before integration.
            holding = world.holding
            inside = world.inside_box()

            def observe(w, contact=holding, goal=inside):
                quality.observe(contact, w.data.body("red_block").xpos, w.data.ctrl, goal)

            if world.tick(0.02, observe):
                break
        if world.active:
            raise RuntimeError("motion exceeded trial budget")
        if world.error or (action == "pick" and not world.holding):
            break
    evidence = quality.result()
    return {
        "success": bool(evidence["verified_pick_place"] and not world.error),
        "action": action,
        "error": world.error,
        "quality": evidence,
    }


def first_attempt(world, case):
    a = math.radians(case["yaw"]) / 2
    world.data.qpos[5:] = [case["x"], case["y"], 0.026, math.cos(a), 0, 0, math.sin(a)]
    world.data.qvel[5:] = 0
    mujoco.mj_forward(world.model, world.data)
    mujoco.mj_step(world.model, world.data, nstep=100)
    primary, _ = case["estimates"]
    initial = execute(world, primary)
    eligible = (
        initial["action"] == "pick"
        and not world.holding
        and not initial["quality"]["stable_grasp_observed"]
    )
    row = {**case, "initial": initial, "eligible": eligible}
    return row


def run(case, policy=None):
    world = EstimatedWorld(perception="rgbd")
    try:
        row = first_attempt(world, case)
        primary, secondary = case["estimates"]
        if not row["eligible"]:
            return row
        selected = retry_index(policy, primary, secondary) if policy is not None else None
        snapshot = world.data
        branches = []
        for weight in WEIGHTS:
            world.data = copy.copy(snapshot)
            branches.append(execute(world, primary + weight * (secondary - primary)))
        return {**row, "branches": branches, "selected": selected}
    finally:
        world.close()


def summarize(rows):
    eligible = [r for r in rows if r["eligible"]]
    initial = sum(r["initial"]["success"] for r in rows)
    learned = [r["branches"][r["selected"]]["success"] for r in eligible]
    comparisons = {}
    for i, weight in enumerate(WEIGHTS):
        paired = [
            (r["branches"][i]["success"], new) for r, new in zip(eligible, learned, strict=True)
        ]
        comparisons[str(weight)] = {
            "success": initial + sum(old for old, _ in paired),
            "rescued": sum(not old and new for old, new in paired),
            "regressed": sum(old and not new for old, new in paired),
        }
    return {
        "cases": len(rows),
        "eligible": len(eligible),
        "initial": initial,
        "learned": initial + sum(learned),
        "fixed": comparisons,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=False)
    train = [run(case) for case in scenes(True)]
    policy = fit_retries(train)
    print(policy, flush=True)
    (output / "training.json").write_text(
        json.dumps({"weights": WEIGHTS, "policy": policy, "rows": train}, indent=2) + "\n"
    )
    rows = [run(case, policy) for case in scenes(False)]
    scores = summarize(rows)
    print(scores, flush=True)
    stress = [run(case, policy) for case in scenes(False, True)]
    print("stress", summarize(stress))
    (output / "stress.json").write_text(
        json.dumps({"scores": summarize(stress), "rows": stress}, indent=2) + "\n"
    )
    (output / "report.json").write_text(
        json.dumps(
            {
                "mujoco": mujoco.__version__,
                "weights": WEIGHTS,
                "policy": policy,
                "scores": scores,
                "rows": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
