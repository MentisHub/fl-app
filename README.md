```sh
docker build -f fl-app/docker/serverapp.Dockerfile -t mentishub/fl-serverapp:latest .
```

```sh
docker build -f fl-app/docker/clientapp.Dockerfile -t mentishub/fl-clientapp:latest .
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
