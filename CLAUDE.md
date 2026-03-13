# CLAUDE.md — fl-app/

Multi-FAB federated learning monorepo. Python 3.10–3.14, Flower 1.25, PyTorch 2.9.

## Structure

```
packages/fl-base/     — shared base package (telemetry, client, server, config)
fabs/cnn-cifar10/     — CNN on CIFAR-10 FAB
docker/
  base.Dockerfile     — base image: Flower framework + fl-base + torch + scripts
  scripts/            — bootstrap.sh, rotate-cert.sh, entrypoint.sh, common.sh
```

## Adding a new FAB

1. Create `fabs/<name>/src` with `model.py`, `dataset.py`, `client.py`, `server.py`
2. Add `pyproject.toml` with `[tool.flwr.app.components]` pointing to your `client:app` and `server:app`
3. Depend on `fl-base` — use `BaseFlowerClient`, `TelemetryFedAvg`, `MetricsTimer`
4. Build with `flwr build` from the FAB directory

## Docker

One shared image for all FABs — FAB code is distributed by Flower SuperLink at runtime.

```bash
docker build -f fl-app/docker/Dockerfile -t mentishub/fl-app:latest .
```

**SuperExec** (ServerApp): started by platform via `dockerode`, CMD `flower-superexec`
**SuperNode** (ClientApp): started manually or by orchestration with `NODE_PSK` injected:
```bash
docker run \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="<psk>" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-1-certs:/app/certs \
  mentishub/fl-app:latest \
  flower-supernode \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key
```

## Key Files
```
docker/scripts/
  bootstrap.sh        # PSK → POST /nodes/activate → mTLS cert
  rotate-cert.sh      # cert rotation via EC signature challenge
  entrypoint.sh       # runs bootstrap then flower-supernode
  common.sh           # shared bash helpers
```

## Constraints

- **Config:** all `os.environ` reads in `fl_base/config.py` only
- **Telemetry:** new strategies must extend `TelemetryFedAvg` from `fl_base.server`
- **Types:** `basedpyright` in `standard` mode — type hints required on all signatures
- **Bootstrap:** `entrypoint.sh` runs bootstrap before connecting to SuperLink. After bootstrap, no further HTTP to platform — only mTLS to SuperLink. Cert TTL: 7 days
- **`partition-id`** in `context.node_config` identifies which data partition this node trains on
