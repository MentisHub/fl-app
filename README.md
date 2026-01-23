```sh
docker build -f docker/serverapp.Dockerfile -t mentishub/fl-serverapp:latest .
```

```sh
docker build -f docker/clientapp.Dockerfile -t mentishub/fl-clientapp:latest .
```

```sh
FAB_NAME='FedAvg PyTorch Example' FAB_DESCRIPTION='Default FedAvg implementation' SUPABASE_SERVICE_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMzQ3N2IyOC0yY2U5LTQyNzYtYWRlNi01OTMyYmM5ZmFlNzUiLCJhdWQiOiJhdXRoZW50aWNhdGVkIiwiZXhwIjoxNzY5MjAzNTEzLCJpYXQiOjE3NjkxOTk5MTMsImVtYWlsIjoidHlyZXNlX2ZyaXRzY2hAeWFob28uY29tIiwicGhvbmUiOiIiLCJhcHBfbWV0YWRhdGEiOnsicHJvdmlkZXIiOiJlbWFpbCIsInByb3ZpZGVycyI6WyJlbWFpbCJdfSwidXNlcl9tZXRhZGF0YSI6eyJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwibmFtZSI6IkRhcnJ5bCBTY2hpbGxlciJ9LCJyb2xlIjoiYXV0aGVudGljYXRlZCIsImFhbCI6ImFhbDEiLCJhbXIiOlt7Im1ldGhvZCI6InBhc3N3b3JkIiwidGltZXN0YW1wIjoxNzY5MTk5OTEzfV0sInNlc3Npb25faWQiOiJhMzUzYjg5MS01OGFiLTQ2MDktOWM1OC1iMTlhYTA3MzM3MjkiLCJpc19hbm9ueW1vdXMiOmZhbHNlfQ.LyuDm0RLHSJhJb86FPGeZJOGU1MnIXeROmYbBZIVVyg ./scripts/fab-deploy-default.sh
```


```
HxBFdneKcGBFD881D4lECUHm5S6gyjGjxgxX4EgQm2U
docker run \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="peyk53jtkvbo7awgmy3ldunty4.qb4AtPwyLTXhN7hSf_9QDg" \
  -v client-1-certs:/app/certs \
  mentishub/fl-clientapp:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /home/app/.flwr/certificates/ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=0'

SbhadohrKEWsntOQisqPKrvPcLo5N5H2nZPSvqVkMY8
docker run \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="peyk53jtkvbo7awgmy3ldunty4.a-qbTXdWpMpfwx_f7DWRdg" \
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
