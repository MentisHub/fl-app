```sh
docker build -f fl-app/docker/serverapp.Dockerfile -t mentishub/fl-serverapp:latest .
```

```sh
docker build -f fl-app/docker/clientapp.Dockerfile -t mentishub/fl-clientapp:latest .
```

```sh
FAB_NAME='FedAvg PyTorch Example' FAB_DESCRIPTION='Default FedAvg implementation' SUPABASE_SERVICE_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMzQ3N2IyOC0yY2U5LTQyNzYtYWRlNi01OTMyYmM5ZmFlNzUiLCJhdWQiOiJhdXRoZW50aWNhdGVkIiwiZXhwIjoxNzY5MjAzNTEzLCJpYXQiOjE3NjkxOTk5MTMsImVtYWlsIjoidHlyZXNlX2ZyaXRzY2hAeWFob28uY29tIiwicGhvbmUiOiIiLCJhcHBfbWV0YWRhdGEiOnsicHJvdmlkZXIiOiJlbWFpbCIsInByb3ZpZGVycyI6WyJlbWFpbCJdfSwidXNlcl9tZXRhZGF0YSI6eyJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwibmFtZSI6IkRhcnJ5bCBTY2hpbGxlciJ9LCJyb2xlIjoiYXV0aGVudGljYXRlZCIsImFhbCI6ImFhbDEiLCJhbXIiOlt7Im1ldGhvZCI6InBhc3N3b3JkIiwidGltZXN0YW1wIjoxNzY5MTk5OTEzfV0sInNlc3Npb25faWQiOiJhMzUzYjg5MS01OGFiLTQ2MDktOWM1OC1iMTlhYTA3MzM3MjkiLCJpc19hbm9ueW1vdXMiOmZhbHNlfQ.LyuDm0RLHSJhJb86FPGeZJOGU1MnIXeROmYbBZIVVyg ./scripts/fab-deploy-default.sh
```


```
docker run \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="ejspwrag2fbnvghnqk3y6zkcua.2d2-9boKKKSFM73Go1OZlw" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-1-certs:/app/certs \
  mentishub/fl-clientapp:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=0'

docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="2ef4lytrdre6zahq6iwwhppan4.ASAwTpitml7pkMIFvtVVsA" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-2-certs:/app/certs \
  mentishub/fl-clientapp:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=1'
```
