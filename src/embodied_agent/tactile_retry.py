"""Offline tabletop probe. The controller never queries the object's pose or ID."""

import math

import mujoco
import numpy as np


def corrected_target(vision, edges):
    if len(edges) != 2 or not all(map(math.isfinite, edges)):
        return None
    left, right = edges
    # Two 25 mm finger half-lengths plus the projected cube width.
    center = (left + right) / 2
    if not (0.085 <= right - left <= 0.126 and abs(center - vision[0]) <= 0.080):
        return None
    return (center, vision[1], vision[2])


def probe(
    world,
    vision,
    *,
    stop=lambda: False,
    observe=None,
    fast_release=True,
    compliant=False,
    guide=None,
):
    if world.active:
        raise ValueError("busy world")
    if (
        vision is None
        or len(vision) != 3
        or not all(map(math.isfinite, vision))
        or not (
            0.20 <= vision[0] <= 0.49 and abs(vision[1]) <= 0.015 and 0.020 <= vision[2] <= 0.030
        )
    ):
        return {"status": "invalid_vision", "target": None, "edges": [], "seconds": 0.0}
    if guide is not None and (
        not compliant
        or not math.isfinite(guide)
        or not 0.20 <= guide <= 0.49
        or abs(guide - vision[0]) > 0.08
    ):
        raise ValueError("invalid probe guide")
    model, data = world.model, world.data
    fingers = {model.geom(name).id for name in ("finger_left", "finger_right")}
    start = data.time
    edges = []
    dt = model.opt.timestep

    peak_force = 0.0
    wrench = np.zeros(6)

    def contact():
        nonlocal peak_force
        touching = False
        total = 0.0
        for i, c in enumerate(data.contact):
            if c.geom1 in fingers or c.geom2 in fingers:
                touching = True
                mujoco.mj_contactForce(model, data, i, wrench)
                total += abs(wrench[0])
        peak_force = max(total, peak_force)
        return touching

    def finish(status, target=None):
        world.begin("stop", {})
        return {
            "status": status,
            "target": target,
            "edges": edges,
            "seconds": data.time - start,
            "peak_normal_n": peak_force,
        }

    if contact():
        return finish("initial_contact")
    center = vision[0] if guide is None else guide
    radius = 0.15
    for side in (1, -1):
        outer = max(0.20, center - radius) if side == 1 else min(0.50, center + radius)
        limit = min(0.50, max(0.20, center + side * 0.05))
        height = 0.030 if compliant else 0.055
        for phase, x, z, duration in [
            ("approach", outer, 0.16, 1.1),
            ("lower", outer, height, 0.8),
            ("scan", limit, height, abs(outer - limit) / (0.024 if compliant else 0.04)),
            ("retreat", outer, height, 0.8),
            ("lift", outer, 0.16, 0.8),
        ]:
            origin = data.site("tip").xpos[[0, 2]].copy()
            if phase == "retreat":
                x = min(0.50, max(0.20, origin[0] - 0.025 * side))
            if phase == "lift":
                x = origin[0]
            steps = math.ceil(duration / dt)
            for step in range(1, steps + 1):
                if stop():
                    return finish("stopped")
                if data.time - start >= 19:
                    return finish("timeout")
                t = step / steps
                if phase == "retreat" and fast_release:
                    # Back away immediately instead of easing in against the cube.
                    t = 1 - (1 - t) ** 4
                elif phase != "scan":
                    t = t * t * (3 - 2 * t)
                target = origin + (np.array([x, z]) - origin) * t
                data.ctrl[:3] = world.ik(*target)
                if compliant and phase == "scan":
                    # Keep the original damping and reduce position feedback during search.
                    data.ctrl[:3] = data.qpos[:3] + 0.35 * (data.ctrl[:3] - data.qpos[:3])
                data.ctrl[3:] = 0
                mujoco.mj_step(model, data)
                if observe:
                    observe()
                if contact():
                    if peak_force > 10:
                        return finish("force_limit")
                    if phase == "scan":
                        edges.append(float(data.site("tip").xpos[0]))
                        break
                    if phase != "retreat" or step * dt > 0.12:
                        return finish("unexpected_contact")
            else:
                if phase == "scan":
                    return finish("no_contact")
    target = corrected_target(vision, edges)
    return finish("confirmed" if target else "inconsistent", target)
