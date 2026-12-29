"""Run the remaining four-condition pilot cells serially, stopping on any gap."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from experiments.orchestrate import load_inventory, run_node
from experiments.run_pilot import run_one

_SCENARIOS = ("normal", "label-corruption", "client-delay", "client-failure")
_JOBS = (
    *(("C3", scenario, 2) for scenario in _SCENARIOS),
    ("C3", "normal", 3),  # r01-v3 is a smoke run without pre-run ServerApp image provenance.
    *(("C1", scenario, 1) for scenario in _SCENARIOS),
    *(("C0", scenario, 1) for scenario in _SCENARIOS),
    ("C2", "normal", 5),
    ("C2", "label-corruption", 1),
    ("C2", "client-delay", 5),
    ("C2", "client-failure", 1),
    ("C0", "normal", 5),
    ("C0", "label-corruption", 5),
    ("C0", "client-delay", 5),
    ("C0", "client-failure", 5),
)
_PROJECT = "2fc4fe4c-23bd-422b-8adc-c54ce5192d02"


def _project_state() -> tuple[int, int]:
    query = ("select "
             "(select count(*) from platform.training_runs where project_id='" + _PROJECT +
             "' and status='RUNNING'),"
             "(select count(*) from platform.nodes where project_id='" + _PROJECT +
             "' and status='READY' and flower_node_id is not null)")
    response = subprocess.run(
        ["docker", "exec", "supabase-db", "psql", "-U", "postgres", "-d", "postgres",
         "-Atqc", query],
        capture_output=True, text=True, timeout=30, check=True,
    )
    return tuple(map(int, response.stdout.strip().split("|")))


def _ensure_role(inventory: Path, condition: str) -> None:
    role = "native" if condition in {"C0", "C2"} else "observability"
    active, ready = _project_state()
    if active or ready != 3:
        raise RuntimeError("three ready nodes and no active run are required before a pilot")
    ssh, nodes = load_inventory(inventory)
    observations = []
    for node in nodes:
        _, success, output = run_node(ssh, node, "preflight")
        if not success:
            raise RuntimeError(f"node {node.label} preflight failed")
        evidence = json.loads(output)
        observations.append((evidence["supernode"]["status"],
                             evidence["supernode"]["image_id"],
                             evidence["declared_images"][role]))
    if all(status == "running" and observed == desired
           for status, observed, desired in observations):
        return
    if any(status != "running" for status, _, _ in observations):
        raise RuntimeError("at least one SuperNode is not running")
    change = subprocess.run(
        [sys.executable, "-m", "experiments.orchestrate", "--inventory", str(inventory),
         "--parallelism", "3", "--image-role", role, "replace"],
        capture_output=True, text=True, timeout=240,
    )
    if change.returncode:
        raise RuntimeError("SuperNode image replacement failed")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        active, ready = _project_state()
        if active == 0 and ready == 3:
            print(f"SuperNodes selected role={role}", flush=True)
            return
        time.sleep(5)
    raise TimeoutError("replaced SuperNodes did not become ready")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--fab-file", required=True, type=Path)
    parser.add_argument("--fab-metadata", required=True, type=Path)
    parser.add_argument(
        "--start", choices=[f"{condition}-{scenario}-r{repetition:02d}"
                            for condition, scenario, repetition in _JOBS],
        help="Resume at this cell after separately verifying earlier archived pilots",
    )
    args = parser.parse_args()
    start = next(
        (index for index, (condition, scenario, repetition) in enumerate(_JOBS)
         if f"{condition}-{scenario}-r{repetition:02d}" == args.start), 0,
    )
    if start:
        print(f"resuming at {_JOBS[start]}; earlier pilots are not revalidated", flush=True)
    for condition, scenario, repetition in _JOBS[start:]:
        _ensure_role(args.inventory, condition)
        run_dir = args.runs_dir / f"pilot-{condition}-{scenario}-r{repetition:02d}"
        print(f"starting {condition} {scenario} repetition={repetition}", flush=True)
        run_one(run_dir, args.plan, args.inventory, args.fab_file,
                args.fab_metadata, condition, scenario, repetition)
        print(f"validated {condition} {scenario} repetition={repetition}", flush=True)
    print(f"validated {len(_JOBS) - start} queued pilot executions", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
