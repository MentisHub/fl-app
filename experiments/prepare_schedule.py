"""Print a reproducible randomized schedule; this does not launch runs."""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path


CONDITIONS = ("C0", "C1", "C2", "C3")


def prepare(plan_path: Path) -> dict[str, object]:
    with plan_path.open("rb") as file:
        plan = tomllib.load(file)

    repetitions = plan["plan"]["repetitions"]
    seed_base = plan["plan"]["seed-base"]
    scenarios = sorted(plan["scenarios"])
    if repetitions < 1 or not scenarios:
        raise ValueError("plan must define repetitions and scenarios")

    pairs = [
        (scenario, repetition)
        for scenario in scenarios
        for repetition in range(1, repetitions + 1)
    ]
    pairs.sort(
        key=lambda pair: hashlib.sha256(
            f"{seed_base}:{pair[0]}:{pair[1]}:pair".encode()
        ).digest()
    )
    cells = []
    for scenario, repetition in pairs:
        conditions = sorted(
            CONDITIONS,
            key=lambda condition: hashlib.sha256(
                f"{seed_base}:{scenario}:{repetition}:{condition}".encode()
            ).digest(),
        )
        for order, condition in enumerate(conditions, start=1):
            cells.append(
                {
                    "condition": condition,
                    "scenario": scenario,
                    "repetition": repetition,
                    "seed": seed_base + repetition - 1,
                    "order_within_pair": order,
                    "experiment_id": (
                        f'{plan["plan"]["name"]}-{condition}-{scenario}-'
                        f'r{repetition:02d}'
                    ),
                }
            )

    return {
        "schema_version": 1,
        "randomization": {
            "algorithm": (
                "sort scenario/repetition pairs by SHA-256(seed_base:scenario:"
                "repetition:pair); sort conditions within each pair by SHA-256("
                "seed_base:scenario:repetition:condition)"
            ),
            "seed": seed_base,
            "pairing": "same scenario and repetition share a seed across C0-C3",
        },
        "cells": cells,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path(__file__).with_name("experiment-plan.toml"))
    parser.add_argument("--output", type=Path, help="create a new frozen schedule without overwriting")
    args = parser.parse_args()
    contents = json.dumps(prepare(args.plan), sort_keys=True, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as file:
            file.write(contents)
        print(f"frozen_schedule={args.output} sha256={hashlib.sha256(contents.encode()).hexdigest()}")
    else:
        print(contents, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
