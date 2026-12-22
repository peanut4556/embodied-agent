"""Paired post-miss rendered RGB-D recovery, on frozen simulator snapshots."""

import argparse
import copy
import json
import random
from pathlib import Path

import mujoco

from embodied_agent.grasp_retry import WEIGHTS, fit_retries, retry_index
from embodied_agent.physics import PhysicsWorld
from embodied_agent.retry_view import confirm_target
from scripts.evaluate_grasp_retry import EstimatedWorld, execute, first_attempt, scenes


def cases():
    for case in scenes(False, True):
        if case["profile"] == "shared":
            yield "shared", case
    rng = random.Random(42179)
    for _ in range(16):
        x = rng.uniform(0.295, 0.388)
        side = rng.choice((-1, 1))
        case = {
            "x": x,
            "y": rng.uniform(-0.012, 0.012),
            "yaw": rng.uniform(-45, 45),
            "estimates": [
                x + side * rng.uniform(0.041, 0.075),
                x + side * rng.uniform(-0.085, 0.069),
            ],
        }
        for fault in ("clean", "missing", "biased", "left_bias", "common_bias", "blackout"):
            yield fault, case


def render(world, view):
    camera = world.model.camera("perception")
    original = camera.pos.copy()
    try:
        camera.pos[:] = {
            "primary": (0.4, 0, 1.2),
            "left": (0.31, 0.30, 1.2),
            "right": (0.39, -0.30, 1.2),
        }[view]
        mujoco.mj_forward(world.model, world.data)
        return PhysicsWorld.locate_block(world)
    finally:
        camera.pos[:] = original


def run(world, case, policy, fault):
    world.reset()
    row = first_attempt(world, case)
    row["fault"] = fault
    if not row["eligible"]:
        return row
    snapshot = world.data
    a, b = case["estimates"]
    weight = WEIGHTS[retry_index(policy, a, b)]

    def branch(target):
        if target is None:
            return {"success": False, "action": "abstain"}
        world.data = copy.copy(snapshot)
        return execute(world, target)

    def locate(view):
        if fault == "blackout" or (view == "primary" and fault == "missing"):
            raise ValueError("simulated unavailable frame")
        world.data = copy.copy(snapshot)
        point = render(world, view)
        if (
            fault == "common_bias"
            or (view == "left" and fault == "left_bias")
            or (view == "primary" and fault == "biased")
        ):
            point[0] += 0.055
        return point

    decision = confirm_target(locate)
    first = decision["observations"][0].get("xyz")
    row.update(
        decision=decision,
        baseline=branch(a + weight * (b - a)),
        single=branch(first),
        lateral=branch(decision["observations"][1].get("xyz")),
        active=branch(decision["target"]),
    )
    return row


def summary(rows):
    retries = [r for r in rows if r["eligible"]]
    initial = sum(r["initial"]["success"] for r in rows)
    result = {
        "cases": len(rows),
        "initial": initial,
        "eligible": len(retries),
        "third_view": sum(len(r["decision"]["observations"]) == 3 for r in retries),
        "abstained": sum(r["active"]["action"] == "abstain" for r in retries),
    }
    for name in ("baseline", "single", "lateral", "active"):
        result[name] = initial + sum(r[name]["success"] for r in retries)
        if name != "active":
            result["rescued_vs_" + name] = sum(
                r["active"]["success"] and not r[name]["success"] for r in retries
            )
            result["lost_vs_" + name] = sum(
                not r["active"]["success"] and r[name]["success"] for r in retries
            )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--training", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    training = json.loads(args.training.read_text())
    policy = training["policy"]
    if list(WEIGHTS) != training["weights"] or policy != fit_retries(training["rows"]):
        raise ValueError("training policy mismatch")
    args.output.mkdir(parents=True, exist_ok=False)
    world = EstimatedWorld(perception="rgbd", perception_size_mode="oriented")
    try:
        rows = [run(world, case, policy, fault) for fault, case in cases()]
    finally:
        world.close()
    scores = {
        fault: summary([r for r in rows if r["fault"] == fault])
        for fault in sorted({r["fault"] for r in rows})
    }
    print(scores)
    report = {"mujoco": mujoco.__version__, "policy": policy, "scores": scores, "rows": rows}
    (args.output / "report.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
