"""Create an anonymized manifest fragment for one manually configured node."""

import argparse
import json
import os
import platform
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


_PROFILE_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _read_limit(path: Path) -> int | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if value == "max":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _read_cpu_limit_cores(path: Path) -> float | None:
    try:
        quota, period = path.read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return None
    if quota == "max":
        return None
    try:
        return int(quota) / int(period)
    except (ValueError, ZeroDivisionError):
        return None


def build_profile(profile_label: str) -> dict[str, Any]:
    """Return host capacity data without user, hostname, address, or credentials."""
    if not _PROFILE_LABEL.fullmatch(profile_label):
        raise ValueError(
            "profile label must use lowercase letters, digits, and hyphens only"
        )

    profile: dict[str, Any] = {
        "schema_version": 1,
        "profile_label": profile_label,
        "captured_at": datetime.now(UTC).isoformat(),
        "system": {
            "os": platform.system(),
            "release": platform.release(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
        },
        "resources": {
            "logical_cpu_count": os.cpu_count(),
            "cgroup_cpu_limit_cores": _read_cpu_limit_cores(
                Path("/sys/fs/cgroup/cpu.max")
            ),
            "cgroup_memory_limit_bytes": _read_limit(Path("/sys/fs/cgroup/memory.max")),
        },
    }
    return profile


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-label", required=True)
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON to a new file. Without it, print JSON to standard output.",
    )
    args = parser.parse_args()

    profile = build_profile(args.profile_label)
    payload = json.dumps(profile, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(payload, end="")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        file.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
