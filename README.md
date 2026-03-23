```sh
docker build -f fl-app/docker/Dockerfile -t mentishub/fl-app:latest .
```

```
docker run \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="htulpajq2rfivo4mknroboqucu.8uyV_oejlDm6x6lox7LIIA" \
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

docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="jw4b6fzdcrfdpfez5zfpq5n45m.LdVD7J4GF9C-SmiEkC5wlQ" \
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
  --name supernode-3 \
  --network mentishub-network \
  -e NODE_PSK="rvy2fgjgjvg73kx5g4ulbg3ejm.Wao4-ERRurEP05zyedS1fQ" \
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
