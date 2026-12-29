# CLAUDE.md — fl-app/

Multi-FAB federated learning application.

## Structure

| Component | Purpose |
|---|---|
| fabs/vision/cifar10/fedavg-cnn/ | CNN FedAvg on CIFAR-10 FAB implementation |
| docker/Dockerfile | Base image with Flower + PyTorch + scripts |
| docker/scripts/ | Bootstrap, cert rotation, entrypoint |

## Docker Deployment

**Single image for all FABs**: FAB code distributed by SuperLink at runtime.

Build: `docker build -f fl-app/docker/Dockerfile -t mentishub/fl-app:latest .`

**SuperExec** (ServerApp): Platform starts via dockerode with flower-superexec

**SuperNode** (ClientApp): Manual/orchestrated start with PSK injection:
```bash
docker run --name supernode-1 --network mentishub-network \
  -e NODE_PSK="<psk>" -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-1-certs:/app/certs mentishub/fl-app:latest \
  flower-supernode --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key
```

## Adding New FAB

1. Create `fabs/vision/<dataset>/<algorithm>/src` with client.py, server.py, task.py, telemetry.py
2. Build with `flwr build` from FAB directory

## Bootstrap Flow

1. `entrypoint.sh` → `bootstrap.sh` (PSK → POST `/nodes/activate` → mTLS cert)
2. After bootstrap: **no HTTP to platform**, only mTLS to SuperLink
3. Cert TTL: 7 days → `rotate-cert.sh` via EC signature challenge

## Constraints

- **Types:** `basedpyright` standard mode, type hints required on all signatures
