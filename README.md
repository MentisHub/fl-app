```sh
docker build -f fl-app/docker/Dockerfile -t mentishub/fl-app:latest .
```

```sh
# supernode-1 — partition-id=0
docker run \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="kmkzqp5hjnc3tesjjlsm5iczua.6yrUj1h3fouVuWpxSpNA8g" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-1-certs:/app/certs \
  mentishub/fl-app:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=0'

# supernode-2 — partition-id=1
docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="ptrwkywxnrfzpmmyh545urankm.RJmQaCDvg_p4R8y2xJxVlg" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-2-certs:/app/certs \
  mentishub/fl-app:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=1'

# supernode-3 — partition-id=2 (corrupt-partition-id=2 no run config)
docker run \
  --name supernode-3 \
  --network mentishub-network \
  -e NODE_PSK="g6njk5tmqfec7nsa6hpxqsqnja.hNhfZh7wVIq3_AzBuJuyQw" \
  -e OTEL_EXPORTER_OTLP_ENDPOINT="otel-collector:4318" \
  -v client-3-certs:/app/certs \
  mentishub/fl-app:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=2'
```
