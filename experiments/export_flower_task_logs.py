"""Export raw Flower task logs for one run as protected JSONL."""

import argparse
import os
import subprocess
from pathlib import Path

_QUERY = r"""
import json
import sqlite3
import sys

run_id = int(sys.argv[1])
connection = sqlite3.connect('file:/data/state.db?mode=ro', uri=True)
for timestamp, task_id, log in connection.execute(
    'SELECT l.timestamp,l.task_id,l.log FROM task_logs l '
    'JOIN task t ON t.task_id=l.task_id WHERE t.run_id=? ORDER BY l.timestamp,l.task_id',
    (run_id,),
):
    print(json.dumps({
        'timestamp': timestamp,
        'task_id': str(task_id % (1 << 64)),
        'log': log,
    }, sort_keys=True))
"""


def export(flower_run_id: int, output: Path) -> int:
    if flower_run_id < 1 or flower_run_id > 2**64 - 1:
        raise ValueError("Flower run ID must be an unsigned 64-bit positive integer")
    signed_id = flower_run_id if flower_run_id < 2**63 else flower_run_id - 2**64
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        result = subprocess.run(
            ["docker", "exec", "superlink", "python", "-c", _QUERY, str(signed_id)],
            stdout=file, stderr=subprocess.PIPE, timeout=120,
        )
    if result.returncode:
        raise RuntimeError("Flower task log export failed")
    with output.open("rb") as file:
        return sum(1 for _ in file)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flower-run-id", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    count = export(args.flower_run_id, args.output)
    print(f"Exported {count} raw Flower task log records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
