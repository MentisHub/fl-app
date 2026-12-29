"""Render one reproducible Flower run from experiment-plan.toml."""

import argparse
import json
import re
import tomllib
from pathlib import Path


CONDITIONS = {"C0", "C1", "C2", "C3"}
SCENARIO_KEYS = {"normal", "label-corruption", "client-delay", "client-failure"}
IMAGE_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


def render(plan_path: Path, condition: str, scenario: str, repetition: int) -> dict[str, object]:
    with plan_path.open("rb") as file:
        plan = tomllib.load(file)

    if condition not in CONDITIONS:
        raise ValueError("condition must be C0, C1, C2, or C3")
    if scenario not in SCENARIO_KEYS:
        raise ValueError(f"scenario must be one of {sorted(SCENARIO_KEYS)}")
    if repetition < 1 or repetition > plan["plan"]["repetitions"]:
        raise ValueError("repetition is outside the configured plan")

    # C0 and C2 use upstream Flower; C2 still emits FL App metrics.
    image_kind = "native" if condition in {"C0", "C2"} else "observability"
    image = plan["images"][image_kind]
    if not isinstance(image, str) or not IMAGE_PATTERN.fullmatch(image):
        raise ValueError("experiment images must be pinned by a full sha256 image ID")

    config = dict(plan["training"])
    config.update(plan["scenarios"][scenario])
    config.update(
        {
            "experiment-id": (
                f'{plan["plan"]["name"]}-{condition}-{scenario}-r{repetition:02d}'
            ),
            "experiment-condition": condition,
            "experiment-seed": plan["plan"]["seed-base"] + repetition - 1,
        }
    )

    return {"image": image, "run_config": config}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path(__file__).with_name("experiment-plan.toml"))
    parser.add_argument("--condition", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--repetition", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(render(args.plan, args.condition, args.scenario, args.repetition), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

