"""Estimate shared x translation from a fixed tray in a vertical depth image."""

import math

import numpy as np


def tray_offset(depth, camera_x, camera_z, fovy):
    """Use the two 90 mm-high parallel wall tops near the horizontal image midline."""
    if (
        depth.ndim != 2
        or min(depth.shape) < 20
        or not all(map(math.isfinite, (camera_x, camera_z, fovy)))
        or not 0 < fovy < 180
    ):
        raise ValueError("invalid vertical camera")
    height, width = depth.shape
    strip = depth[height // 2 - height // 20 : height // 2 + height // 20]
    top = np.isfinite(strip) & (np.abs(camera_z - strip - 0.09) < 0.003)
    columns = np.flatnonzero(top.sum(axis=0) >= 0.75 * len(strip))
    runs = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
    scale = (camera_z - 0.09) * 2 * math.tan(math.radians(fovy) / 2) / height
    if len(runs) != 2 or not all(0.005 <= len(run) * scale <= 0.016 for run in runs):
        return None
    left, right = [float(camera_x + (run.mean() + 0.5 - width / 2) * scale) for run in runs]
    if abs(right - left - 0.19) > 0.004:
        return None
    return (left + right) / 2 - 0.64


def route(target, offset, failed_x):
    """Abstain on unusable references. Never pass the injected error to the controller."""
    if (
        target is None
        or len(target) != 3
        or not all(map(math.isfinite, target))
        or not 0.20 <= target[0] <= 0.49
        or abs(target[1]) > 0.015
        or not 0.02 <= target[2] <= 0.03
        or not math.isfinite(failed_x)
        or offset is None
        or not math.isfinite(offset)
        or abs(offset) > 0.08
    ):
        return "abstain", None
    guide = target[0] - offset
    if not 0.20 <= guide <= 0.49:
        return "abstain", None
    if abs(offset) <= 0.006:
        guide = target[0]
    # The empty grasp constrains plausible target locations in this bounded tabletop task.
    if 0.035 <= abs(guide - failed_x) <= 0.095:
        return "direct", (guide, *target[1:])
    return "probe", (guide, *target[1:])
