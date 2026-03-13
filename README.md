```sh
docker build -f fl-app/docker/Dockerfile -t mentishub/fl-app:latest .
```

```
docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="ocfn3ndwlbbgfle2n7udikuwoa.tg_TCQBSVPvl-pM04C5fIg" \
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

docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="2ef4lytrdre6zahq6iwwhppan4.ASAwTpitml7pkMIFvtVVsA" \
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
```
