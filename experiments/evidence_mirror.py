"""Pull one sealed laboratory cohort's cell evidence into a dedicated local copy.

The mirror is strictly one-way and read-only towards the laboratory: the only
remote commands it issues list and hash existing files, it never writes,
renames, or removes anything on the source, and it never opens a cell that is
not terminal, so an active, mutable training directory is never read. It also
never deletes or rewrites anything at the destination.

Source contract
---------------
``--source-cohort`` is the cohort directory on the laboratory host, that is the
directory whose ``results`` subdirectory was passed to ``experiments.run_main``
as ``--runs-dir``::

    <source-cohort>/results/<experiment-id>/     cell evidence
    <source-cohort>/invalid-runs.jsonl           terminal invalid ledger

Eligibility, decided from the source alone
------------------------------------------
``validated``   ``results/<id>/main-validation.json`` exists and its
                ``experiment_id`` names ``<id>``
``invalid``     ``<id>`` appears in ``invalid-runs.jsonl`` with status
                ``invalid-main-run``
``incomplete``  every other cell directory: excluded, never copied, and never
                reclassified (an incomplete attempt stays incomplete)

Promotion, all-or-nothing per cell
----------------------------------
Cell members are transferred into a private staging tree. Every member must
reproduce the SHA-256 the source reported for it, and a validated cell must
additionally reproduce the sealed provenance recorded in ``main-validation.json``
(``manifest_sha256``, ``metrics_sha256``, and the ``artifacts_sha256`` digest
computed by ``experiments.run_main``). Only then is the complete staged cell
directory moved onto the destination with one atomic rename, so a cell directory
at the destination is either absent or complete. An existing destination cell is
never modified: it is accepted only when every source member is present with the
reported hash and it carries no extra member; anything else is refused.

A lost connection never removes a local file. It leaves the already promoted
cells intact, records the outstanding cells in the mirror state, and exits with
status 2 so the next cycle repeats only transfer and check work.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from experiments.run_main import _artifact_digest
from experiments.bounded_command import OutputLimitExceeded, run_bounded

_RUNS_DIRECTORY = "results"
_INVALID_LEDGER = "invalid-runs.jsonl"
_CONTROL_DIRECTORY = ".evidence-mirror"
_STATE_FILE = "state.json"
_STAGING_DIRECTORY = "staging"

_CELL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_SAFE_MEMBER = re.compile(r"[A-Za-z0-9._-]{1,128}")
_SSH_TARGET = re.compile(r"[A-Za-z0-9._@:-]{1,255}")
_SAFE_PATH = re.compile(r"[A-Za-z0-9._/-]{1,512}")
_SHA256 = re.compile(r"[0-9a-f]{64}")

_MAX_CELLS = 1024
_MAX_CELL_MEMBERS = 512
_MAX_MEMBER_BYTES = 512 * 1024 * 1024
_MAX_CELL_BYTES = 1024 * 1024 * 1024
_MAX_INVENTORY_BYTES = 8 * 1024 * 1024
_INVENTORY_TIMEOUT = 600.0
_TRANSFER_TIMEOUT = 600.0

# Executed by python3 on the laboratory host with the cohort root as argv[1].
# It only reads: it lists members, hashes them, and parses the invalid ledger.
# Every path it emits is then re-validated locally before it reaches a command.
_INVENTORY = '''
import hashlib
import json
import os
import re
import sys

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
MAX_CELLS = 1024
MAX_CELL_MEMBERS = 512
MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_CELL_BYTES = 1024 * 1024 * 1024
CHUNK = 1024 * 1024


def refuse(message):
    sys.stdout.write(json.dumps({"error": message}) + "\\n")
    raise SystemExit(3)


def digest(path, limit):
    value = hashlib.sha256()
    total = 0
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            total += len(block)
            if total > limit:
                refuse("a source member exceeds the mirror size bound")
            value.update(block)
    return value.hexdigest(), total


def members(cell):
    found = []
    irregular = 0
    total = 0
    for directory, subdirectories, names in os.walk(cell, followlinks=False):
        kept = []
        for name in subdirectories:
            if os.path.islink(os.path.join(directory, name)):
                irregular += 1
            else:
                kept.append(name)
        subdirectories[:] = kept
        for name in names:
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                irregular += 1
                continue
            relative = os.path.relpath(path, cell).replace(os.sep, "/")
            value, size = digest(path, MAX_MEMBER_BYTES)
            total += size
            if len(found) >= MAX_CELL_MEMBERS or total > MAX_CELL_BYTES:
                refuse("a cell exceeds the mirror member or byte bound")
            found.append({"relative_path": relative, "bytes": size, "sha256": value})
    found.sort(key=lambda entry: entry["relative_path"])
    return found, irregular


def ledger(path):
    invalid = set()
    summary = {"present": False, "bytes": 0, "sha256": None}
    malformed = 0
    if not os.path.isfile(path):
        return invalid, summary, malformed
    value, size = digest(path, MAX_MEMBER_BYTES)
    summary = {"present": True, "bytes": size, "sha256": value}
    with open(path, "r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not isinstance(record, dict) or record.get("status") != "invalid-main-run":
                continue
            for key in ("artifact_dir", "experiment_id"):
                candidate = record.get(key)
                if isinstance(candidate, str) and NAME.fullmatch(candidate):
                    invalid.add(candidate)
    return invalid, summary, malformed


def main():
    root = sys.argv[1]
    runs = os.path.join(root, "results")
    if not os.path.isdir(runs):
        refuse("cohort root has no results directory")
    invalid, ledger_summary, malformed = ledger(os.path.join(root, "invalid-runs.jsonl"))
    cells = []
    incomplete = []
    irregular = 0
    ignored = 0
    for name in sorted(os.listdir(runs)):
        cell = os.path.join(runs, name)
        if not NAME.fullmatch(name):
            ignored += 1
            continue
        if os.path.islink(cell) or not os.path.isdir(cell):
            ignored += 1
            continue
        state = None
        marker_path = os.path.join(cell, "main-validation.json")
        if os.path.isfile(marker_path):
            try:
                with open(marker_path, "r", encoding="utf-8") as stream:
                    marker = json.load(stream)
            except (ValueError, OSError):
                marker = None
            if isinstance(marker, dict) and marker.get("experiment_id") == name:
                state = "validated"
        if state is None and name in invalid:
            state = "invalid"
        if state is None:
            incomplete.append(name)
            continue
        found, odd = members(cell)
        if state == "validated" and odd:
            refuse("a validated cell contains a non-regular member")
        irregular += odd
        if len(cells) >= MAX_CELLS:
            refuse("the cohort exceeds the mirror cell bound")
        cells.append({"name": name, "state": state, "files": found})
    sys.stdout.write(json.dumps({
        "schema_version": 1,
        "cohort_root": root,
        "runs_directory": "results",
        "ledger": ledger_summary,
        "cells": cells,
        "incomplete_cells": incomplete,
        "ignored_directories": ignored,
        "non_regular_members": irregular,
        "malformed_ledger_lines": malformed,
    }, sort_keys=True) + "\\n")


main()
'''


class MirrorRefused(RuntimeError):
    """The source or the destination contradicted the mirror contract."""


class MirrorUnavailable(RuntimeError):
    """The transport to the laboratory host is unavailable right now."""


@dataclass(frozen=True)
class SshTarget:
    host: str
    port: int
    key: Path
    known_hosts: Path


def _ssh_options(target: SshTarget) -> list[str]:
    return [
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        # A stalled transport must die on its own: without keepalives a dead
        # SCP connection stays ESTABLISHED with zero bytes and blocks the whole
        # mirror invocation, delaying every later sealed cell.
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=4",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={target.known_hosts}",
        "-o", "IdentitiesOnly=yes",
        "-i", str(target.key),
    ]


def _validate_target(target: SshTarget) -> None:
    if not _SSH_TARGET.fullmatch(target.host) or target.host.startswith("-"):
        raise MirrorRefused("SSH host is not a plain [user@]host name")
    if not 0 < target.port < 65536:
        raise MirrorRefused("SSH port is outside its range")
    for label, path in (("key", target.key), ("known_hosts", target.known_hosts)):
        if not path.is_file():
            raise MirrorRefused(f"SSH {label} file not found: {path}")


def _validate_cohort_root(value: str) -> str:
    value = value.rstrip("/")
    if not value or not value.startswith("/") or not _SAFE_PATH.fullmatch(value):
        raise MirrorRefused("source cohort root must be an absolute path without shell characters")
    if any(part in ("", ".", "..") for part in value.split("/")[1:]):
        raise MirrorRefused("source cohort root must be an absolute canonical path")
    return value


def _safe_member(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise MirrorRefused("source inventory member path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts:
        raise MirrorRefused("source inventory member path is invalid")
    for part in path.parts:
        if part in (".", "..") or part.startswith("-") or not _SAFE_MEMBER.fullmatch(part):
            raise MirrorRefused("source inventory member path escapes its cell")
    return path.as_posix()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _run(
    command: list[str], *, stdin: bytes | None, timeout: float, stdout: bool,
    file_size_limit: int | None = None,
) -> tuple[int, bytes]:
    try:
        result = run_bounded(
            command, input=stdin, timeout=timeout,
            max_stdout_bytes=_MAX_INVENTORY_BYTES if stdout else 0,
            file_size_limit=file_size_limit,
        )
    except OutputLimitExceeded as error:
        raise MirrorRefused("source command output exceeds the mirror size bound") from error
    except subprocess.TimeoutExpired as error:
        raise MirrorUnavailable("a laboratory command timed out") from error
    except OSError as error:
        raise MirrorUnavailable(
            f"transport to the laboratory host failed ({type(error).__name__})") from error
    return result.returncode, result.stdout


def _inventory(target: SshTarget, cohort_root: str) -> dict:
    command = [
        "ssh", *_ssh_options(target), "-p", str(target.port), target.host,
        shlex.join(["python3", "-", cohort_root]),
    ]
    code, payload = _run(command, stdin=_INVENTORY.encode("utf-8"),
                         timeout=_INVENTORY_TIMEOUT, stdout=True)
    if len(payload) > _MAX_INVENTORY_BYTES:
        raise MirrorRefused("source inventory exceeds the mirror size bound")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        document = None
    if isinstance(document, dict) and "error" in document:
        raise MirrorRefused("the laboratory host refused the source inventory")
    if code == 255:
        raise MirrorUnavailable("SSH connection to the laboratory host failed")
    if code:
        raise MirrorRefused("source inventory command failed")
    return _validate_inventory(document, cohort_root)


def _validate_inventory(document: object, cohort_root: str) -> dict:
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise MirrorRefused("source inventory is not a supported document")
    if document.get("cohort_root") != cohort_root or document.get("runs_directory") != _RUNS_DIRECTORY:
        raise MirrorRefused("source inventory answered for a different cohort root")
    values = document.get("cells")
    if not isinstance(values, list) or len(values) > _MAX_CELLS:
        raise MirrorRefused("source inventory cell list is invalid")
    cells = []
    names: set[str] = set()
    for value in values:
        if not isinstance(value, dict):
            raise MirrorRefused("source inventory cell is invalid")
        name = value.get("name")
        state = value.get("state")
        members = value.get("files")
        if not isinstance(name, str) or not _CELL_NAME.fullmatch(name) or name in names:
            raise MirrorRefused("source inventory cell name is invalid or duplicated")
        names.add(name)
        if state not in ("validated", "invalid"):
            raise MirrorRefused("source inventory cell state is invalid")
        if not isinstance(members, list) or len(members) > _MAX_CELL_MEMBERS:
            raise MirrorRefused("source inventory member list is invalid")
        files = []
        seen: set[str] = set()
        for member in members:
            if not isinstance(member, dict):
                raise MirrorRefused("source inventory member is invalid")
            relative = _safe_member(member.get("relative_path"))
            size = member.get("bytes")
            digest = member.get("sha256")
            if relative in seen:
                raise MirrorRefused("source inventory member is duplicated")
            seen.add(relative)
            if type(size) is not int or not 0 <= size <= _MAX_MEMBER_BYTES:
                raise MirrorRefused("source inventory member size is invalid")
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                raise MirrorRefused("source inventory member hash is invalid")
            files.append({"relative_path": relative, "bytes": size, "sha256": digest})
        if sum(member["bytes"] for member in files) > _MAX_CELL_BYTES:
            raise MirrorRefused("source inventory cell exceeds the mirror byte bound")
        cells.append({"name": name, "state": state, "files": files})
    ledger = document.get("ledger")
    if not isinstance(ledger, dict) or type(ledger.get("present")) is not bool:
        raise MirrorRefused("source inventory ledger summary is invalid")
    if ledger["present"] and (
        type(ledger.get("bytes")) is not int
        or not isinstance(ledger.get("sha256"), str)
        or not _SHA256.fullmatch(ledger["sha256"])
    ):
        raise MirrorRefused("source inventory ledger summary is incomplete")
    incomplete = document.get("incomplete_cells")
    ignored = document.get("ignored_directories")
    if not isinstance(incomplete, list) or any(
        not isinstance(name, str) or not _CELL_NAME.fullmatch(name) for name in incomplete
    ):
        raise MirrorRefused("source inventory incomplete list is invalid")
    if type(ignored) is not int or ignored < 0:
        raise MirrorRefused("source inventory ignored count is invalid")
    malformed = document.get("malformed_ledger_lines")
    if type(malformed) is not int or malformed < 0:
        raise MirrorRefused("source inventory malformed ledger count is invalid")
    return {
        "cells": cells,
        "incomplete_cells": incomplete,
        "ignored_directories": ignored,
        "ledger": ledger,
        "malformed_ledger_lines": malformed,
    }


def _pull(remote: str, local: Path, target: SshTarget, expected_bytes: int) -> None:
    command = [
        "scp", "-q", *_ssh_options(target), "-P", str(target.port),
        f"{target.host}:{remote}", str(local),
    ]
    code, _ = _run(
        command, stdin=None, timeout=_TRANSFER_TIMEOUT, stdout=False,
        file_size_limit=expected_bytes)
    if code == 255:
        raise MirrorUnavailable("SCP connection to the laboratory host failed")
    if code:
        raise MirrorRefused("a source member could not be transferred")


def _stage_cell(staged: Path, cell: dict, source_prefix: str, target: SshTarget) -> None:
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(mode=0o700, parents=True)
    for member in cell["files"]:
        local = staged / member["relative_path"]
        local.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _pull(f"{source_prefix}/{member['relative_path']}", local, target, member["bytes"])
        if local.stat().st_size != member["bytes"]:
            raise MirrorRefused(f"a transferred member changed size: {cell['name']}")
        local.chmod(0o600)
        if _sha256_file(local) != member["sha256"]:
            raise MirrorRefused(f"a transferred member disagrees with the source hash: {cell['name']}")


def _verify_sealed_cell(cell_dir: Path, name: str) -> str:
    try:
        marker = json.loads((cell_dir / "main-validation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise MirrorRefused(f"validated cell has no readable marker: {name}") from error
    if (not isinstance(marker, dict) or marker.get("schema_version") != 1
            or marker.get("experiment_id") != name):
        raise MirrorRefused(f"validated cell marker is inconsistent: {name}")
    for key, filename in (("manifest_sha256", "manifest.json"),
                          ("metrics_sha256", "api-metrics.json")):
        recorded = marker.get(key)
        if not isinstance(recorded, str) or not _SHA256.fullmatch(recorded):
            raise MirrorRefused(f"validated cell marker lacks {key}: {name}")
        if _sha256_file(cell_dir / filename) != recorded:
            raise MirrorRefused(f"sealed {filename} was not reproduced: {name}")
    artifacts = marker.get("artifacts_sha256")
    if not isinstance(artifacts, str) or not _SHA256.fullmatch(artifacts):
        raise MirrorRefused(f"validated cell marker lacks artifacts_sha256: {name}")
    if _artifact_digest(cell_dir) != artifacts:
        raise MirrorRefused(f"sealed artifact digest was not reproduced: {name}")
    return artifacts


def _require_identical_cell(cell_dir: Path, cell: dict) -> str:
    if not cell_dir.is_dir():
        raise MirrorRefused(f"destination cell is not a directory: {cell['name']}")
    present = {path.relative_to(cell_dir).as_posix()
               for path in cell_dir.rglob("*") if path.is_file()}
    expected = {member["relative_path"] for member in cell["files"]}
    if present != expected:
        raise MirrorRefused(f"destination cell does not match the source members: {cell['name']}")
    for member in cell["files"]:
        if _sha256_file(cell_dir / member["relative_path"]) != member["sha256"]:
            raise MirrorRefused(f"destination member disagrees with the source: {cell['name']}")
    if cell["state"] == "validated":
        return _verify_sealed_cell(cell_dir, cell["name"])
    return ""


def _promote_cell(cell: dict, source_prefix: str, destination: Path, staging: Path,
                  target: SshTarget) -> tuple[str, str]:
    """Return the outcome and the sealed digest (empty for invalid cells)."""
    destination_cell = destination / _RUNS_DIRECTORY / cell["name"]
    if destination_cell.exists():
        return "verified", _require_identical_cell(destination_cell, cell)
    staged = staging / cell["name"]
    try:
        _stage_cell(staged, cell, source_prefix, target)
        sealed = _verify_sealed_cell(staged, cell["name"]) if cell["state"] == "validated" else ""
        destination_cell.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.replace(staged, destination_cell)
        except OSError as error:
            raise MirrorRefused(f"destination cell could not be promoted: {cell['name']}") from error
    except BaseException:
        if staged.exists():
            shutil.rmtree(staged)
        raise
    return "transferred", sealed


def _require_bound_destination(state_path: Path, target: SshTarget, cohort_root: str) -> None:
    if not state_path.is_file():
        return
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise MirrorRefused("destination mirror state is unreadable") from error
    source = state.get("source", {}) if isinstance(state, dict) else {}
    if source.get("host") != target.host or source.get("cohort_root") != cohort_root:
        raise MirrorRefused("destination is already bound to a different source cohort")


def _write_state(state_path: Path, target: SshTarget, cohort_root: str, inventory: dict,
                 records: dict, pending: list[str], status: str) -> None:
    payload = {
        "schema_version": 1,
        "source": {"host": target.host, "cohort_root": cohort_root,
                   "runs_directory": _RUNS_DIRECTORY},
        "updated_at_utc": datetime.now(UTC).isoformat(),
        "status": status,
        "ledger": inventory["ledger"],
        "malformed_ledger_lines": inventory["malformed_ledger_lines"],
        "ignored_directories": inventory["ignored_directories"],
        "incomplete_cells": inventory["incomplete_cells"],
        "pending_cells": pending,
        "cells": records,
    }
    temporary = state_path.with_name(state_path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, state_path)


def mirror(target: SshTarget, cohort_root: str, destination: Path) -> dict:
    _validate_target(target)
    cohort_root = _validate_cohort_root(cohort_root)
    if destination.exists() and not destination.is_dir():
        raise MirrorRefused(f"destination is not a directory: {destination}")
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    control = destination / _CONTROL_DIRECTORY
    if control.exists() and not control.is_dir():
        raise MirrorRefused(f"destination control path is not a directory: {control}")
    staging = control / _STAGING_DIRECTORY
    staging.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_path = control / _STATE_FILE
    _require_bound_destination(state_path, target, cohort_root)

    inventory = _inventory(target, cohort_root)
    source_prefix = f"{cohort_root}/{_RUNS_DIRECTORY}"
    cells = inventory["cells"]
    records: dict[str, dict] = {}
    pending: list[str] = []
    status = "complete"
    transferred = 0
    verified = 0
    members = 0
    total_bytes = 0
    detail = ""
    for index, cell in enumerate(cells):
        try:
            outcome, sealed = _promote_cell(
                cell, f"{source_prefix}/{cell['name']}", destination, staging, target)
        except MirrorUnavailable as error:
            status = "pending"
            detail = str(error)
            pending = [entry["name"] for entry in cells[index:]]
            break
        if outcome == "transferred":
            transferred += 1
        else:
            verified += 1
        members += len(cell["files"])
        total_bytes += sum(member["bytes"] for member in cell["files"])
        records[cell["name"]] = {
            "state": cell["state"],
            "outcome": outcome,
            "members": len(cell["files"]),
            "bytes": sum(member["bytes"] for member in cell["files"]),
            "sealed_artifacts_sha256": sealed or None,
        }

    runs = destination / _RUNS_DIRECTORY
    retained = 0
    if runs.is_dir():
        known = {cell["name"] for cell in cells}
        retained = sum(1 for path in runs.iterdir()
                       if path.is_dir() and path.name not in known)
    _write_state(state_path, target, cohort_root, inventory, records, pending, status)
    return {
        "status": status,
        "detail": detail,
        "destination": str(destination),
        "host": target.host,
        "cohort_root": cohort_root,
        "eligible": len(cells),
        "transferred": transferred,
        "verified": verified,
        "members": members,
        "bytes": total_bytes,
        "pending": pending,
        "incomplete": inventory["incomplete_cells"],
        "ignored_directories": inventory["ignored_directories"],
        "retained": retained,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pull one sealed laboratory cohort's cell evidence to a local copy.")
    parser.add_argument("--ssh-host", required=True,
                        help="SSH [user@]host of the laboratory coordinator")
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument("--ssh-key", required=True, type=Path,
                        help="dedicated SSH identity file (never copied)")
    parser.add_argument("--known-hosts", required=True, type=Path,
                        help="pre-verified known_hosts file")
    parser.add_argument("--source-cohort", required=True,
                        help="absolute cohort directory on the laboratory host")
    parser.add_argument("--destination", required=True, type=Path,
                        help="dedicated local destination directory")
    args = parser.parse_args()

    target = SshTarget(host=args.ssh_host, port=args.ssh_port,
                       key=args.ssh_key, known_hosts=args.known_hosts)
    try:
        summary = mirror(target, args.source_cohort, args.destination)
    except MirrorUnavailable as error:
        print(f"mirror_pending host={args.ssh_host} source={args.source_cohort} "
              f"reason={error}", flush=True)
        return 2
    except MirrorRefused as error:
        print(f"mirror_refused host={args.ssh_host} source={args.source_cohort} "
              f"reason={error}", flush=True)
        return 1
    if summary["status"] == "pending":
        print(f"mirror_pending host={summary['host']} source={summary['cohort_root']} "
              f"destination={summary['destination']} pending={len(summary['pending'])} "
              f"reason={summary['detail']}", flush=True)
        return 2
    print(f"mirror_complete host={summary['host']} source={summary['cohort_root']} "
          f"destination={summary['destination']} eligible={summary['eligible']} "
          f"transferred={summary['transferred']} verified={summary['verified']} "
          f"members={summary['members']} bytes={summary['bytes']} "
          f"incomplete={len(summary['incomplete'])} retained={summary['retained']}",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
