```sh
docker build --no-cache -f docker/serverapp.Dockerfile -t mentishub/fl-serverapp:latest .
```

```sh
docker build --no-cache -f docker/clientapp.Dockerfile -t mentishub/fl-clientapp:latest .
```

```sh
FAB_NAME='FedAvg PyTorch Example' FAB_DESCRIPTION='Default FedAvg implementation' SUPABASE_SERVICE_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJlNTIzOTlmYS1iYWJmLTQwMTQtOGFjZC1mYmFiNzU3YmZhYzIiLCJhdWQiOiJhdXRoZW50aWNhdGVkIiwiZXhwIjoxNzY4ODI2MDI2LCJpYXQiOjE3Njg4MjI0MjYsImVtYWlsIjoiYW1lcmljYTUwQGhvdG1haWwuY29tIiwicGhvbmUiOiIiLCJhcHBfbWV0YWRhdGEiOnsicHJvdmlkZXIiOiJlbWFpbCIsInByb3ZpZGVycyI6WyJlbWFpbCJdfSwidXNlcl9tZXRhZGF0YSI6eyJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwibmFtZSI6IlRheWxvciBLdWxhcyJ9LCJyb2xlIjoiYXV0aGVudGljYXRlZCIsImFhbCI6ImFhbDEiLCJhbXIiOlt7Im1ldGhvZCI6InBhc3N3b3JkIiwidGltZXN0YW1wIjoxNzY4ODIyNDI2fV0sInNlc3Npb25faWQiOiI1YmU0NTZhOC03MTg1LTQ1M2YtOTZkNS1hZTRkOWJhYjczZWYiLCJpc19hbm9ueW1vdXMiOmZhbHNlfQ.OWDdIQ-UwOIzSxmMb94UYm94aKHG8S2JjzcSQMKESkg ./scripts/fab-deploy-default.sh
```

```
docker run -d \
  --name supernode-1 \
  --network mentishub-network \
  -e NODE_PSK="373d63rcbzejrophwkh55yc76u.TqqrALH2EcNx0j6bJ8hy2w" \
  -v client-1-certs:/app/certs \
  mentishub/fl-clientapp:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /app/certs/mentishub-root-ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=0'

docker run -d \
  --name supernode-2 \
  --network mentishub-network \
  -e NODE_PSK="373d63rcbzejrophwkh55yc76u.pDaZ_usc_1sFxKqxDW9Y1A" \
  -v client-2-certs:/app/certs \
  mentishub/fl-clientapp:latest \
  flower-supernode \
  --isolation subprocess \
  --health-server-address 0.0.0.0:9099 \
  --superlink superlink:9092 \
  --root-certificates /app/certs/mentishub-root-ca.crt \
  --auth-supernode-private-key /app/certs/ec_private.key \
  --node-config 'partition-id=1'
```
