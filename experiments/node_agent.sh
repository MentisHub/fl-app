#!/usr/bin/env bash
set -euo pipefail

environment_file=""
action=""
profile_label=""
image_ref=""
run_id=""
condition=""
scenario=""
repetition=""
expected_images=()
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  echo "usage: node_agent.sh --environment-file PATH [--image-ref sha256:ID] [--run-id ID --condition C0-C3 --scenario NAME --repetition N] {preflight|profile|start|replace|agent-start|agent-stop|status|stop} [--profile-label LABEL] [--expected-image native|observability=sha256:ID]" >&2
  exit 64
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --environment-file)
      environment_file="${2:-}"
      shift 2
      ;;
    --profile-label)
      profile_label="${2:-}"
      shift 2
      ;;
    --image-ref)
      image_ref="${2:-}"
      shift 2
      ;;
    --run-id)
      run_id="${2:-}"
      shift 2
      ;;
    --condition)
      condition="${2:-}"
      shift 2
      ;;
    --scenario)
      scenario="${2:-}"
      shift 2
      ;;
    --repetition)
      repetition="${2:-}"
      shift 2
      ;;
    --expected-image)
      expected_images+=("${2:-}")
      shift 2
      ;;
    preflight|profile|start|replace|agent-start|agent-stop|status|stop)
      action="$1"
      shift
      ;;
    *) usage ;;
  esac
done

[[ -n "$action" ]] || usage
if [[ ${#expected_images[@]} -gt 0 && "$action" != preflight ]]; then
  echo "--expected-image is only valid with preflight" >&2
  exit 64
fi
if [[ "$action" == preflight && -z "$profile_label" ]]; then
  echo "--profile-label is required with preflight" >&2
  exit 64
fi
declared_image_arguments=()
declare -A declared_roles=()
for entry in ${expected_images[@]+"${expected_images[@]}"}; do
  [[ "$entry" =~ ^(native|observability)=sha256:[0-9a-f]{64}$ ]] || {
    echo "--expected-image must use native=<sha256 image ID> or observability=<sha256 image ID>" >&2
    exit 64
  }
  declared_role="${entry%%=*}"
  [[ -z "${declared_roles[$declared_role]:-}" ]] || {
    echo "--expected-image repeated the $declared_role role" >&2
    exit 64
  }
  declared_roles[$declared_role]=1
  declared_image_arguments+=(--declared-image "$entry")
done

if [[ "$action" == profile ]]; then
  [[ -n "$profile_label" ]] || usage
  mkdir -p "$script_dir/manifest-fragments"
  python3 "$script_dir/collect_node_profile.py" \
    --profile-label "$profile_label" \
    --output "$script_dir/manifest-fragments/$profile_label.json"
  echo "profile captured"
  exit 0
fi

[[ -n "$environment_file" ]] || usage
[[ -r "$environment_file" ]] || { echo "node environment file is not readable" >&2; exit 1; }

set -a
# The environment file is configured by the local machine owner and is never sent by SSH.
source "$environment_file"
set +a
if [[ -n "$image_ref" ]]; then
  [[ "$action" == start || "$action" == replace ]] || {
    echo "--image-ref is only valid with start or replace" >&2
    exit 64
  }
  [[ "$image_ref" =~ ^sha256:[0-9a-f]{64}$ ]] || {
    echo "--image-ref must be a full sha256 image ID" >&2
    exit 64
  }
  FL_APP_IMAGE="$image_ref"
  IMAGE_PULL_POLICY="never"
fi
if [[ "$action" == replace && -z "$image_ref" ]]; then
  echo "replace requires --image-ref" >&2
  exit 64
fi
if [[ "$action" == preflight || "$action" == start || "$action" == replace ]]; then
  [[ "$FL_APP_IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]] || {
    echo "FL_APP_IMAGE must be a full sha256 image ID" >&2
    exit 64
  }
  [[ "${IMAGE_PULL_POLICY:-}" == never ]] || {
    echo "IMAGE_PULL_POLICY must be never for pinned images" >&2
    exit 64
  }
fi
if [[ "$action" == agent-start ]]; then
  [[ "$run_id" =~ ^[1-9][0-9]*$ &&
     "$condition" =~ ^C[0-3]$ &&
     "$scenario" =~ ^(normal|label_corruption|client_delay|client_failure)$ &&
     "$repetition" =~ ^[1-9][0-9]*$ ]] || {
    echo "agent-start requires a valid run ID, condition, scenario, and repetition" >&2
    exit 64
  }
  NODE_AGENT_RUN_ID="$run_id"
  NODE_AGENT_CONDITION="$condition"
  NODE_AGENT_SCENARIO="$scenario"
  NODE_AGENT_REPETITION="$repetition"
  export NODE_AGENT_RUN_ID NODE_AGENT_CONDITION NODE_AGENT_SCENARIO NODE_AGENT_REPETITION
elif [[ -n "$run_id" || -n "$condition" || -n "$scenario" || -n "$repetition" ]]; then
  echo "run context options are only valid with agent-start" >&2
  exit 64
fi


: "${SUPERNODE_NAME:?SUPERNODE_NAME is required}"
: "${FL_APP_IMAGE:?FL_APP_IMAGE is required}"
: "${SUPERNODE_NETWORK:?SUPERNODE_NETWORK is required}"
: "${SUPERNODE_CERT_VOLUME:?SUPERNODE_CERT_VOLUME is required}"
: "${SUPERLINK_ADDRESS:?SUPERLINK_ADDRESS is required}"
: "${PARTITION_ID:?PARTITION_ID is required}"
[[ "$action" != start && "$action" != replace ]] || : "${NODE_PSK:?NODE_PSK is required}"
: "${NODE_AGENT_IMAGE:=mentishub/node-agent:latest}"
: "${NODE_AGENT_NAME:=${SUPERNODE_NAME}-agent}"
[[ "$action" != replace || "$NODE_AGENT_NAME" != "$SUPERNODE_NAME" ]] || {
  echo "replace requires distinct SuperNode and node-agent names" >&2
  exit 64
}
case "${GPU_RUNTIME:-none}" in
  none) gpu_arguments=() ;;
  all) gpu_arguments=(--gpus all) ;;
  *) echo "GPU_RUNTIME must be none or all" >&2; exit 1 ;;
esac

ensure_image() {
  case "${IMAGE_PULL_POLICY:-if-missing}" in
    always)
      docker pull "$FL_APP_IMAGE" >/dev/null
      ;;
    if-missing)
      docker image inspect "$FL_APP_IMAGE" >/dev/null 2>&1 || docker pull "$FL_APP_IMAGE" >/dev/null
      ;;
    never)
      docker image inspect "$FL_APP_IMAGE" >/dev/null
      ;;
    *)
      echo "IMAGE_PULL_POLICY must be always, if-missing, or never" >&2
      exit 1
      ;;
  esac
}

runtime_installation_policy() {
  local policy
  policy="$(docker image inspect --format \
    '{{index .Config.Labels "mentishub.runtime-dependency-installation"}}' "$1")" || return 1
  case "$policy" in
    ""|"<no value>"|true) printf '%s\n' true ;;
    false) printf '%s\n' false ;;
    *) echo "invalid image runtime dependency installation policy" >&2; return 1 ;;
  esac
}

start_supernode() {
  local runtime_arguments=()
  local dependency_policy
  dependency_policy="$(runtime_installation_policy "$FL_APP_IMAGE")"
  if [[ "$dependency_policy" == true ]]; then
    runtime_arguments=(--allow-runtime-dependency-installation)
  fi
  docker run -d \
    --name "$SUPERNODE_NAME" \
    --network "$SUPERNODE_NETWORK" \
    "${gpu_arguments[@]}" \
    --env NODE_PSK \
    --env BACKEND_URL \
    --env OTEL_EXPORTER_OTLP_ENDPOINT \
    --volume "$SUPERNODE_CERT_VOLUME:/app/certs" \
    "$FL_APP_IMAGE" \
    flower-supernode \
    --isolation subprocess \
    "${runtime_arguments[@]}" \
    --health-server-address 0.0.0.0:9099 \
    --superlink "$SUPERLINK_ADDRESS" \
    --root-certificates "${SUPERNODE_ROOT_CERT_PATH:-/app/certs/ca.crt}" \
    --auth-supernode-private-key "${SUPERNODE_PRIVATE_KEY_PATH:-/app/certs/ec_private.key}" \
    --node-config "partition-id=$PARTITION_ID" >/dev/null
  echo "SuperNode started"
}

replace_existing_containers() {
  if docker container inspect "$NODE_AGENT_NAME" >/dev/null 2>&1; then
    docker stop "$NODE_AGENT_NAME" >/dev/null
    docker rm "$NODE_AGENT_NAME" >/dev/null
  fi
  if docker container inspect "$SUPERNODE_NAME" >/dev/null 2>&1; then
    docker stop "$SUPERNODE_NAME" >/dev/null
    docker rm "$SUPERNODE_NAME" >/dev/null
  fi
}

start_node_agent() {
  [[ "${NODE_AGENT_RUN_ID:-}" =~ ^[1-9][0-9]*$ &&
     "${NODE_AGENT_NODE_ID:-}" =~ ^[1-9][0-9]*$ ]] || {
    echo "NODE_AGENT_RUN_ID and NODE_AGENT_NODE_ID must be positive Flower IDs" >&2
    return 1
  }
  for attempt in {1..60}; do
    if docker exec "$SUPERNODE_NAME" sh -c \
      'test -s /app/certs/ca.crt && test -s /app/certs/node.crt && test -s /app/certs/ec_private.key.pkcs8.pem' >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  docker exec "$SUPERNODE_NAME" sh -c \
    'test -s /app/certs/ca.crt && test -s /app/certs/node.crt && test -s /app/certs/ec_private.key.pkcs8.pem' >/dev/null || {
    echo "Node agent certificates unavailable after activation" >&2
    return 1
  }
  if docker container inspect "$NODE_AGENT_NAME" >/dev/null 2>&1; then
    echo "Node agent already exists; use agent-stop before changing the run context" >&2
    return 1
  fi
  docker run -d \
    --name "$NODE_AGENT_NAME" \
    --network "container:$SUPERNODE_NAME" \
    "${gpu_arguments[@]}" \
    --env OTEL_EXPORTER_OTLP_ENDPOINT \
    --env NODE_AGENT_INTERVAL_SECONDS \
    --env NODE_AGENT_RUN_ID \
    --env NODE_AGENT_CLIENT_ID \
    --env NODE_AGENT_CONDITION \
    --env NODE_AGENT_SCENARIO \
    --env NODE_AGENT_REPETITION \
    --env NODE_AGENT_NODE_ID \
    --volume "$SUPERNODE_CERT_VOLUME:/app/certs:ro" \
    "$NODE_AGENT_IMAGE" >/dev/null
  echo "Node agent started"
}

case "$action" in
  preflight)
    ensure_image
    docker volume inspect "$SUPERNODE_CERT_VOLUME" >/dev/null
    docker network inspect "$SUPERNODE_NETWORK" >/dev/null
    for entry in ${expected_images[@]+"${expected_images[@]}"}; do
      declared_role="${entry%%=*}"
      declared_image="${entry#*=}"
      docker image inspect "$declared_image" >/dev/null 2>&1 || {
        echo "declared $declared_role image $declared_image is not present on this node" >&2
        exit 1
      }
    done
    preflight_script="$script_dir/$(basename -- "${BASH_SOURCE[0]}")"
    script_arguments=(--script-path "$preflight_script")
    for companion in collect_node_profile.py collect_node_evidence.py; do
      [[ -f "$script_dir/$companion" ]] || continue
      script_arguments+=(--script-path "$script_dir/$companion")
    done
    telemetry_arguments=()
    [[ -z "${OTEL_EXPORTER_OTLP_ENDPOINT:-}" ]] || \
      telemetry_arguments+=(--otlp-endpoint "$OTEL_EXPORTER_OTLP_ENDPOINT")
    [[ -z "${NODE_AGENT_INTERVAL_SECONDS:-}" ]] || \
      telemetry_arguments+=(--resource-interval-seconds "$NODE_AGENT_INTERVAL_SECONDS")
    [[ -z "${NODE_AGENT_NODE_ID:-}" ]] || \
      telemetry_arguments+=(--flower-node-id "$NODE_AGENT_NODE_ID")
    supernode_arguments=()
    if supernode_status="$(docker container inspect --format '{{.State.Status}}' "$SUPERNODE_NAME" 2>/dev/null)"; then
      supernode_arguments=(--supernode-name "$SUPERNODE_NAME" --supernode-status "$supernode_status")
      if supernode_image="$(docker container inspect --format '{{.Image}}' "$SUPERNODE_NAME" 2>/dev/null)"; then
        supernode_arguments+=(--supernode-image-id "$supernode_image")
        dependency_policy="$(runtime_installation_policy "$supernode_image")"
        installed_runtime_flag="$(docker container inspect --format \
          '{{range .Config.Cmd}}{{if eq . "--allow-runtime-dependency-installation"}}true{{end}}{{end}}' \
          "$SUPERNODE_NAME")"
        active_dependency_policy="${installed_runtime_flag:-false}"
        [[ "$active_dependency_policy" == "$dependency_policy" ]] || {
          echo "active runtime dependency policy differs from image policy" >&2
          exit 1
        }
        supernode_arguments+=(--runtime-dependency-installation "$dependency_policy")
        [[ "${GPU_RUNTIME:-none}" != all ]] || supernode_arguments+=(--require-cuda)
      fi
    fi
    node_agent_arguments=()
    if node_agent_status="$(docker container inspect --format '{{.State.Status}}' "$NODE_AGENT_NAME" 2>/dev/null)"; then
      node_agent_arguments=(--node-agent-status "$node_agent_status")
    fi
    checkout_arguments=()
    if checkout_commit="$(git -C "$(dirname -- "$script_dir")" rev-parse HEAD 2>/dev/null)"; then
      checkout_arguments=(--checkout-commit "$checkout_commit")
    fi
    python3 "$script_dir/collect_node_evidence.py" \
      --profile-label "$profile_label" \
      --node-agent-name "$NODE_AGENT_NAME" \
      ${script_arguments[@]+"${script_arguments[@]}"} \
      ${declared_image_arguments[@]+"${declared_image_arguments[@]}"} \
      ${telemetry_arguments[@]+"${telemetry_arguments[@]}"} \
      ${supernode_arguments[@]+"${supernode_arguments[@]}"} \
      ${node_agent_arguments[@]+"${node_agent_arguments[@]}"} \
      ${checkout_arguments[@]+"${checkout_arguments[@]}"}
    ;;
  start)
    ensure_image
    if docker container inspect "$SUPERNODE_NAME" >/dev/null 2>&1; then
      echo "SuperNode container already exists: $SUPERNODE_NAME" >&2
      exit 1
    fi
    start_supernode
    ;;
  replace)
    ensure_image
    replace_existing_containers
    start_supernode
    ;;
  agent-start)
    start_node_agent
    ;;
  agent-stop)
    docker rm -f "$NODE_AGENT_NAME" >/dev/null
    echo "Node agent stopped"
    ;;
  status)
    docker container inspect --format '{{.State.Status}}' "$SUPERNODE_NAME"
    ;;
  stop)
    docker stop "$SUPERNODE_NAME" >/dev/null
    docker stop "$NODE_AGENT_NAME" >/dev/null 2>&1 || true
    echo "SuperNode stopped"
    ;;
esac
