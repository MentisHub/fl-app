"""Run and archive one pilot cell; never auto-replace nodes or hide invalid runs."""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from experiments.archive_run import archive
from experiments.coordinator_resources import (
    CoordinatorTelemetry, require_coordinator_evidence, _deployment,
)
from experiments.render_run import render
from experiments.resource_telemetry import ResourceTelemetry


_SCENARIOS = {
    "normal": "normal",
    "label-corruption": "label_corruption",
    "client-delay": "client_delay",
    "client-failure": "client_failure",
}


def _run(args: list[str], *, timeout: int = 360) -> None:
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"pipeline step failed: {' '.join(args[:3])}")
    for line in result.stdout.splitlines():
        if line.startswith(("[ok] ", "Archived ", "started training_run_id=")):
            print(line)


def _prove(run_dir: Path, condition: str, scenario: str, num_rounds: int) -> None:
    summary = json.loads((run_dir / "api-index.json").read_text(encoding="utf-8"))
    events = json.loads((run_dir / "api-events.json").read_text(encoding="utf-8"))
    series = json.loads((run_dir / "api-metrics.json").read_text(encoding="utf-8"))["series"]
    resource_coverage = json.loads(
        (run_dir / "resource-coverage.json").read_text(encoding="utf-8")
    )
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    schema_version = manifest.get("schema_version", 1)
    if schema_version not in (1, 2):
        raise ValueError("run manifest schema version is unsupported")
    declared_ids = {
        label: node.get("telemetry", {}).get("flower_node_id")
        for label, node in manifest["node_evidence"].items()
    }
    expected_ids = set(declared_ids.values())
    if (set(declared_ids) != {"lab-p0", "lab-p1", "lab-p2"}
            or len(expected_ids) != 3
            or any(not isinstance(node_id, str)
                   or not re.fullmatch(r"[1-9][0-9]{0,19}", node_id)
                   or not 0 < int(node_id) < 2**64 for node_id in expected_ids)):
        raise ValueError("manifest lacks three distinct Flower participant IDs")
    expected_streams = {
        "linux_physical:lab-p0",
        "wsl_vm:lab-p1",
        "windows_physical:lab-p1",
        "wsl_vm:lab-p2",
        "windows_physical:lab-p2",
    }
    streams = resource_coverage.get("streams", {})
    if (resource_coverage.get("experiment_id") != run_dir.name.lower()
            or set(streams) != expected_streams
            or any(stream.get("sample_count", 0) < 2 for stream in streams.values())):
        raise ValueError("resource telemetry lacks samples from every host and VM")
    if schema_version == 2:
        label, attribution, _services = _deployment(manifest)
        if streams.get(f"linux_physical:{label}", {}).get("host_resource_attribution") != attribution:
            raise ValueError("physical coordinator resources lack shared-host attribution")
    for key, stream in streams.items():
        if (stream.get("remote_export_verified") is not True
                or stream.get("parse_error_count") or stream.get("stream_errors")
                or not stream.get("sequence_contiguous") or stream.get("gap_count_over_15_seconds")
                or stream.get("training_start_sample_gap_seconds", 999) > 15
                or stream.get("training_end_sample_gap_seconds", 999) > 15):
            raise ValueError("resource telemetry is incomplete or its original export is unverified")
        if stream.get("flower_node_id") != declared_ids[key.split(":")[1]]:
            raise ValueError("resource telemetry does not match its declared Flower participant")

    lifecycle = [
        event for event in events
        if event.get("type", "").startswith("fl.node.")
    ]
    if condition in {"C1", "C3"} and (
        not lifecycle or any(
            not isinstance(event.get("nodeId"), str)
            or event["nodeId"] not in expected_ids
            or type(event.get("serverRound")) is not int
            or not 1 <= event["serverRound"] <= num_rounds
            or event.get("phase") not in ("fit", "evaluate")
            for event in lifecycle
        )
    ):
        raise ValueError("instrumented lifecycle participant identity is incomplete or invalid")
    keys = {
        (event["nodeId"], str(event["serverRound"]), event["phase"])
        for event in lifecycle
    }
    client = [entry["metric"] for entry in series
              if entry["metric"].get("__name__", "").startswith("mentishub_fl_client_")]
    metric_keys = {(m.get("node_id"), m.get("server_round"), m.get("phase"))
                   for m in client if all(m.get(k) for k in ("node_id", "server_round", "phase"))}
    if condition in {"C1", "C3"} and {key[0] for key in keys} != expected_ids:
        raise ValueError("lifecycle participants do not match the resource manifest")
    if metric_keys and {key[0] for key in metric_keys} != expected_ids:
        raise ValueError("metric participants do not match the resource manifest")
    node_events = len(lifecycle)
    round_count = sum(event.get("type") == "fl.round.completed" for event in events)
    if condition in {"C0", "C2"}:
        task_logs = [
            json.loads(line)["log"]
            for line in (run_dir / "flower-task-logs.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        plain_logs = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(task_logs))
        match = re.search(r"Run finished (\d+) round\(s\)", plain_logs)
        if not match or int(match.group(1)) != num_rounds:
            raise ValueError("native Flower task logs do not prove all expected rounds")
        fit_results = re.findall(
            r"aggregate_fit: received (\d+) results and (\d+) failures",
            plain_logs,
        )
        evaluate_results = re.findall(
            r"aggregate_evaluate: received (\d+) results and (\d+) failures",
            plain_logs,
        )
        if scenario == "client_failure":
            if (len(fit_results) != num_rounds
                    or fit_results[0] != ("2", "1")
                    or any(result != ("3", "0") for result in fit_results[1:])
                    or len(evaluate_results) != num_rounds
                    or any(result != ("3", "0") for result in evaluate_results)):
                raise ValueError("native Flower logs do not prove the controlled fit failure")
        elif (fit_results != [("3", "0")] * num_rounds
              or evaluate_results != [("3", "0")] * num_rounds):
            raise ValueError("native Flower logs do not prove all clients fit/evaluate")
        round_count = int(match.group(1))
    actual = summary["flower_status"]["sub_status"]
    if condition in {"C1", "C3"} and (node_events == 0 or round_count != num_rounds):
        raise ValueError("instrumented pilot lacks expected lifecycle events or rounds")
    if condition in {"C0", "C2"} and events:
        raise ValueError("native condition emitted lifecycle events")
    if condition in {"C0", "C1"} and client:
        raise ValueError("metrics-off condition emitted client training metrics")
    if condition in {"C2", "C3"} and not metric_keys:
        raise ValueError("metrics-on condition lacks per-client/round/phase metrics")
    if condition == "C3" and not keys.intersection(metric_keys):
        raise ValueError("C3 lacks an event/metric join key")
    if actual != "completed":
        raise ValueError("pilot failed before completing the intended training")
    if scenario == "client_failure" and condition in {"C1", "C3"} and not any(
        event.get("type") == "fl.node.fit.failed" for event in events
    ):
        raise ValueError("controlled client failure was not observed")
    if scenario == "client_delay" and condition in {"C2", "C3"}:
        run_config = manifest["experiment"]["run_config"]
        delay_node = None
        for phase, name, config_key in (
            ("fit", "mentishub_fl_client_train_duration_seconds_sum", "fit-delay-seconds"),
            ("evaluate", "mentishub_fl_client_eval_duration_seconds_sum",
             "evaluate-delay-seconds"),
        ):
            expected = float(run_config[config_key])
            delayed = {
                (entry["metric"].get("node_id"), entry["metric"].get("server_round"))
                for entry in series
                if entry["metric"].get("__name__") == name
                and entry["metric"].get("phase") == phase
                and entry.get("values")
                and float(entry["values"][-1][1]) >= expected
            }
            nodes = {node for node, _ in delayed}
            if len(nodes) != 1 or len(delayed) != num_rounds:
                raise ValueError(f"controlled {phase} delay not isolated for every round")
            node = nodes.pop()
            if delay_node is not None and delay_node != node:
                raise ValueError("fit and evaluate delays affected different clients")
            delay_node = node
    print(f"pilot_proof flower={actual} rounds={round_count} node_events={node_events} "
          f"client_metric_keys={len(metric_keys)} matched_keys={len(keys & metric_keys)}")
    if schema_version == 2:
        record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        coordinator = require_coordinator_evidence(run_dir, manifest, record)
        print(f"coordinator_proof stream={coordinator['stream_key']} "
              f"samples={coordinator['sample_count']} "
              f"training_window_samples={coordinator['training_window_sample_count']} "
              f"roles={len(coordinator['roles'])} "
              f"serverapp={coordinator['serverapp_container']} "
              f"seal_sha256={coordinator['seal_sha256'][:16]}")


def _require_agents_stopped(evidence: Path) -> None:
    for path in evidence.glob("*.json"):
        profile = json.loads(path.read_text(encoding="utf-8"))
        if profile.get("node_agent") is not None:
            raise RuntimeError(
                "node-agent containers already exist; stop stale agents before launching"
            )


def run_one(
    run_dir: Path, plan: Path, inventory: Path, fab_file: Path,
    fab_metadata: Path, condition: str, scenario: str, repetition: int,
) -> None:
    evidence = run_dir / "evidence"
    if run_dir.exists():
        if any(path.name != "evidence" for path in run_dir.iterdir()):
            raise FileExistsError(f"pilot artifact directory contains run artifacts: {run_dir}")
        if evidence.exists() and not evidence.is_dir():
            raise ValueError("preflight evidence path is not a directory")
    else:
        evidence.mkdir(mode=0o700, parents=True)
    if any(evidence.iterdir()):
        print("[ok] reusing existing preflight evidence", flush=True)
    else:
        _run([sys.executable, "-m", "experiments.orchestrate", "--inventory", str(inventory),
              "--parallelism", "3", "--evidence-dir", str(evidence), "preflight"])
    _require_agents_stopped(evidence)
    _run([sys.executable, "-m", "experiments.create_manifest", "--plan", str(plan),
          "--inventory", str(inventory), "--evidence-dir", str(evidence),
          "--condition", condition, "--scenario", scenario,
          "--repetition", str(repetition), "--fab-file", str(fab_file),
          "--fab-metadata", str(fab_metadata), "--output", str(run_dir / "manifest.json")])
    import tomllib
    with plan.open("rb") as file:
        rounds = tomllib.load(file)["training"]["num-rounds"]
    slug = re.sub(r"[^a-z0-9_-]", "-", run_dir.name.lower())
    if len(slug) > 100 or not slug:
        raise ValueError("invalid pilot artifact directory name")
    remote_manifest = f"/tmp/tcc_manifest_{slug}.json"
    remote_run = f"/tmp/tcc_run_{slug}.json"
    _run(["docker", "cp", str(Path(__file__).with_name("platform_run.cjs")),
          "platform-backend:/tmp/tcc_platform_run.cjs"])
    _run(["docker", "cp", str(run_dir / "manifest.json"),
          f"platform-backend:{remote_manifest}"])
    resources = ResourceTelemetry(inventory, evidence, run_dir, slug)
    coordinator = CoordinatorTelemetry.for_run(run_dir)
    resources.start()
    try:
        if coordinator is not None:
            coordinator.start()
            print(f"coordinator_telemetry_started {coordinator.samples_path.name}", flush=True)
        try:
            _run(["docker", "exec", "platform-backend", "node", "/tmp/tcc_platform_run.cjs",
                  "launch", remote_manifest, remote_run], timeout=360)
        finally:
            _run(["docker", "cp", f"platform-backend:{remote_run}", str(run_dir / "run.json")])
            (run_dir / "run.json").chmod(0o600)
        record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        if record.get("stage") != "started":
            raise RuntimeError("run did not start; preserved the intermediate API state")
        if coordinator is not None:
            coordinator.bind_run(record)
        resources.mark_training_started(record["started_at"])
        if coordinator is not None:
            coordinator.mark_training_started(record["started_at"])
        _run([sys.executable, "-m", "experiments.orchestrate", "--inventory", str(inventory),
              "--parallelism", "3", "--run-id", record["flower_run_id"],
              "--condition", condition, "--scenario", _SCENARIOS[scenario],
              "--repetition", str(repetition), "agent-start"])
        deadline = time.monotonic() + 5400
        status = ""
        reported_gaps: set[str] = set()
        while time.monotonic() < deadline:
            failures = resources.check()
            if coordinator is not None:
                failures += coordinator.check()
            for gap in failures:
                if gap not in reported_gaps:
                    print(f"resource_telemetry_gap {gap}", flush=True)
                    reported_gaps.add(gap)
            query = ("select status from platform.training_runs where id='" +
                     record["training_run_id"] + "'")
            try:
                result = subprocess.run([
                    "docker", "exec", "supabase-db", "psql", "-U", "postgres", "-d", "postgres",
                    "-Atqc", query,
                ], capture_output=True, text=True, timeout=30)
            except subprocess.TimeoutExpired:
                print("training state query timed out; keeping the run supervised")
                time.sleep(20)
                continue
            if result.returncode:
                raise RuntimeError("training state query failed")
            status = result.stdout.strip()
            if status in {"COMPLETED", "FAILED", "CANCELLED"}:
                break
            time.sleep(20)
        else:
            raise TimeoutError("training did not reach a terminal state within 90 minutes")
        resources.mark_training_ended()
        if coordinator is not None:
            coordinator.mark_training_ended()
        try:
            if coordinator is not None:
                coordinator.stop()
        finally:
            resources.stop()
        result = archive(run_dir, inventory)
        try:
            _prove(run_dir, condition, _SCENARIOS[scenario], rounds)
        finally:
            _run([sys.executable, "-m", "experiments.orchestrate", "--inventory", str(inventory),
                  "--parallelism", "3", "agent-stop"])
            _run(["docker", "stop", record["serverapp_container"]], timeout=60)
        print(f"pilot_finished {condition} {scenario} r{repetition} {status} "
              f"raw_events={result['events']} persisted_events={result['persisted_events']}")
    finally:
        primary_error = sys.exception()
        cleanups = [("resource", resources.stop)]
        if coordinator is not None:
            cleanups.append(("coordinator", coordinator.stop))
        cleanup_errors: list[tuple[str, Exception]] = []
        for name, cleanup in cleanups:
            try:
                cleanup()
            except Exception as cleanup_error:
                cleanup_errors.append((name, cleanup_error))
        if cleanup_errors and primary_error is None:
            raise cleanup_errors[0][1]
        if primary_error is not None:
            for name, cleanup_error in cleanup_errors:
                primary_error.add_note(
                    f"{name} cleanup also failed "
                    f"({type(cleanup_error).__name__}): {cleanup_error}"
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--fab-file", type=Path, required=True)
    parser.add_argument("--fab-metadata", type=Path, required=True)
    parser.add_argument("--condition", choices=["C0", "C1", "C2", "C3"], required=True)
    parser.add_argument("--scenario", choices=list(_SCENARIOS), required=True)
    parser.add_argument("--repetition", type=int, required=True)
    args = parser.parse_args()
    run_one(args.run_dir, args.plan, args.inventory, args.fab_file,
            args.fab_metadata, args.condition, args.scenario, args.repetition)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
