"""Measure the added value of compliant probing over tray-only correction."""

import argparse
import copy
import json
import random
from pathlib import Path

import mujoco
import numpy as np

from embodied_agent.retry_view import confirm_target
from embodied_agent.tactile_retry import probe
from embodied_agent.tray_reference import route, tray_offset
from scripts.evaluate_active_retry import render
from scripts.evaluate_grasp_retry import EstimatedWorld, execute, first_attempt


def design(validation=False):
    rng = random.Random(76013 if validation else 90587)
    for i in range(20):
        x = rng.uniform(0.295, 0.39)
        case = {
            "x": x,
            "y": rng.uniform(-0.011, 0.011),
            "yaw": rng.uniform(-45, 45),
            "estimates": [
                x
                + rng.choice([-1, 1])
                * (rng.uniform(0.043, 0.083) if validation else rng.uniform(0.051, 0.075)),
                None,
            ],
        }
        shift = (-1 if i % 2 else 1) * rng.uniform(0.038, 0.062)
        yield case, shift, rng.uniform(-0.018, 0.018)


def reference(world, shift):
    camera = world.model.camera("perception")
    mujoco.mj_forward(world.model, world.data)
    renderer = world.camera_renderer
    renderer.update_scene(world.data, camera="perception")
    renderer.enable_depth_rendering()
    try:
        depth = renderer.render()
    finally:
        renderer.disable_depth_rendering()
    return tray_offset(depth, camera.pos[0] + shift, camera.pos[2], camera.fovy[0])


def evaluate(world, case, shift, residual):
    world.reset()
    initial = first_attempt(world, case)
    if not initial["eligible"]:
        return {"case": initial}
    snapshot = world.data

    def locate(view):
        world.data = copy.copy(snapshot)
        return render(world, view)

    decision = confirm_target(locate)
    world.data = copy.copy(snapshot)
    results = {"case": initial, "decision": decision, "conditions": {}}
    for group, common, local in (
        ("clean", 0, 0),
        ("drift", shift, residual),
        ("local_only", 0, shift),
    ):
        world.data = copy.copy(snapshot)
        offset = reference(world, common)
        raw = decision["target"]
        target = None if raw is None else (raw[0] + common + local, *raw[1:])
        if target and not 0.20 <= target[0] <= 0.49:
            target = None
        action, guide = route(target, offset, case["estimates"][0])
        row = {"common": common, "local": local, "offset": offset, "action": action}
        results["conditions"][group] = row
        if target is None:
            continue

        def branch(point):
            world.data = copy.copy(snapshot)
            return execute(world, point)["success"]

        row["vision"] = branch(target)
        if guide is None:
            continue
        row["reference"] = branch(guide)
        for name, compliant in (("original", False), ("soft", True)):
            world.data = copy.copy(snapshot)
            peak = 0.0

            def observe():
                nonlocal peak
                peak = max(peak, float(np.linalg.norm(world.data.qpos[5:8] - snapshot.qpos[5:8])))

            result = probe(
                world,
                target,
                compliant=compliant,
                guide=guide[0] if compliant else None,
                observe=observe,
            )
            row[name] = result
            result["peak_mm"] = peak * 1000
            result["success"] = (
                result["target"] is not None and execute(world, result["target"])["success"]
            )
        row["selected"] = row["soft"]["success"] if action == "probe" else row["reference"]
    return results


def summarize(rows, group):
    initial = sum(r["case"]["initial"]["success"] for r in rows)
    trials = [r["conditions"][group] for r in rows if "conditions" in r]
    scores = {
        "cases": len(rows),
        "eligible": len(trials),
        "initial": initial,
        "probed": sum(t["action"] == "probe" for t in trials),
        "abstained": sum(t["action"] == "abstain" for t in trials),
    }
    for key in ("vision", "reference", "selected"):
        scores[key] = initial + sum(t.get(key, False) for t in trials)
    for key in ("original", "soft", "selected"):
        values = [
            t["soft" if key == "selected" else key]
            for t in trials
            if "soft" in t and (key != "selected" or t["action"] == "probe")
        ]
        if key != "selected":
            scores[key] = initial + sum(v["success"] for v in values)
        scores[key + "_metrics"] = {
            "peak_n": max((v["peak_normal_n"] for v in values), default=None),
            "peak_mm": max((v["peak_mm"] for v in values), default=None),
            "force_stops": sum(v["status"] == "force_limit" for v in values),
            "total_seconds": sum(v["seconds"] for v in values),
        }
    return scores


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--validation", action="store_true")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    world = EstimatedWorld(perception="rgbd", perception_size_mode="oriented")
    rows = []
    try:
        for case, shift, residual in design(args.validation):
            rows.append(evaluate(world, case, shift, residual))

    finally:
        world.close()
    scores = {k: summarize(rows, k) for k in ("clean", "drift", "local_only")}
    print(scores)
    (output / "report.json").write_text(
        json.dumps(
            {
                "validation": args.validation,
                "mujoco": mujoco.__version__,
                "scores": scores,
                "rows": rows,
            },
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
