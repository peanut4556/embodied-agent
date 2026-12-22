"""Re-evaluate the frozen grid policy under continuous localization errors."""

import argparse
import hashlib
import json
import random
from pathlib import Path

from embodied_agent.grasp_retry import WEIGHTS, fit_retries
from scripts.evaluate_grasp_retry import run, summarize


def validation_cases():
    rng = random.Random(65173)
    for _ in range(48):
        x = rng.uniform(0.296, 0.389)
        side = rng.choice((-1, 1))
        yield {
            "x": x,
            "y": rng.uniform(-0.012, 0.012),
            "yaw": rng.uniform(-45, 45),
            "estimates": [
                x + side * rng.uniform(0.038, 0.074),
                x + side * rng.uniform(-0.085, 0.062),
            ],
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--training", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = args.training.read_bytes()
    report = json.loads(raw)
    policy = report["policy"]
    if report["weights"] != list(WEIGHTS) or policy != fit_retries(report["rows"]):
        raise ValueError("training policy mismatch")
    with args.output.open("x") as stream:
        rows = [run(case, policy) for case in validation_cases()]
        scores = summarize(rows)
        print(scores)
        json.dump(
            {
                "training_sha256": hashlib.sha256(raw).hexdigest(),
                "policy": policy,
                "scores": scores,
                "rows": rows,
            },
            stream,
            indent=2,
        )


if __name__ == "__main__":
    main()
