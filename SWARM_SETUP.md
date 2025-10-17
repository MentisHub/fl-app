# 🐳 Docker Swarm - Treinamento Federado Distribuído

## Arquitetura (3 Máquinas)

```
┌─────────────────────────────┐
│  Máquina 1 (Manager)        │
│  IP: 192.168.1.100          │
│                             │
│  Serviços:                  │
│  - superlink                │
│  - superexec-serverapp      │
└─────────────────────────────┘
              │
              │ Overlay Network (flower-net)
              │
    ┌─────────┴─────────┐
    │                   │
┌───▼──────────┐  ┌────▼─────────┐
│ Máquina 2    │  │ Máquina 3    │
│ (Worker 1)   │  │ (Worker 2)   │
│ IP: .101     │  │ IP: .102     │
│              │  │              │
│ Cliente 0:   │  │ Cliente 1:   │
│ - supernode-1│  │ - supernode-2│
│ - clientapp-1│  │ - clientapp-2│
└──────────────┘  └──────────────┘
```

## 📋 Pré-requisitos

- 3 máquinas com Docker instalado
- Comunicação de rede entre as máquinas
- Docker Registry (local ou remoto) para distribuir imagens

## 🚀 Passo a Passo

### 1. Preparar Registry (Máquina 1 - Manager)

```bash
# Criar registry local
docker run -d -p 5000:5000 --restart=always --name registry registry:2

# Exportar variável
export REGISTRY=192.168.1.100:5000
```

### 2. Build e Push das Imagens (Máquina 1)

```bash
cd /Users/user/Projects/personal/JurisBrasil/fl-app-new

# Build das imagens
docker compose build

# Tag para registry
docker tag fl-app-new-superexec-serverapp:latest $REGISTRY/fl-app-serverapp:latest
docker tag fl-app-new-superexec-clientapp-1:latest $REGISTRY/fl-app-clientapp:latest

# Push para registry
docker push $REGISTRY/fl-app-serverapp:latest
docker push $REGISTRY/fl-app-clientapp:latest
```

### 3. Inicializar Swarm (Máquina 1 - Manager)

```bash
# Inicializar swarm
docker swarm init --advertise-addr 192.168.1.100

# O comando acima retornará um token como:
# docker swarm join --token SWMTKN-1-xxxx 192.168.1.100:2377
# Copie esse comando para usar nas outras máquinas
```

### 4. Adicionar Workers (Máquinas 2 e 3)

**Na Máquina 2 (Cliente 0):**
```bash
# Usar o token fornecido pelo manager
docker swarm join --token SWMTKN-1-xxxx 192.168.1.100:2377
```

**Na Máquina 3 (Cliente 1):**
```bash
# Usar o mesmo token
docker swarm join --token SWMTKN-1-xxxx 192.168.1.100:2377
```

### 5. Configurar Labels (Máquina 1 - Manager)

```bash
# Listar nós
docker node ls

# Adicionar labels (substitua NODE_ID pelos IDs reais)
docker node update --label-add role=server <MANAGER_NODE_ID>
docker node update --label-add role=client0 <WORKER1_NODE_ID>
docker node update --label-add role=client1 <WORKER2_NODE_ID>

# Verificar
docker node inspect <NODE_ID> | grep Labels -A 3
```

### 6. Deploy do Stack (Máquina 1 - Manager)

```bash
cd /Users/user/Projects/personal/JurisBrasil/fl-app-new

# Deploy
export REGISTRY=192.168.1.100:5000
docker stack deploy -c docker-compose.swarm.yml fl-training

# Verificar serviços
docker stack services fl-training

# Verificar onde cada serviço está rodando
docker stack ps fl-training
```

### 7. Iniciar Treinamento (Máquina 1)

```bash
# O stack já está rodando, agora inicie o deployment
flwr run . local-deployment --stream
```

### 8. Monitorar (Qualquer máquina)

```bash
# Ver logs de um serviço específico
docker service logs fl-training_superexec-clientapp-1 -f
docker service logs fl-training_superexec-clientapp-2 -f
docker service logs fl-training_superexec-serverapp -f

# Ver status dos serviços
docker stack ps fl-training --no-trunc
```

### 9. Parar e Remover

```bash
# Remover stack
docker stack rm fl-training

# Verificar
docker stack ls
```

## 🔧 Comandos Úteis

### Verificar comunicação entre nós
```bash
# Na máquina 1
docker network ls | grep flower-net

# Inspecionar rede overlay
docker network inspect fl-training_flower-net
```

### Escalar clientes
```bash
# Adicionar mais clientes dinamicamente
docker service scale fl-training_superexec-clientapp-1=2
```

### Ver logs em tempo real
```bash
# Todos os logs
docker stack ps fl-training

# Log específico com follow
docker service logs -f fl-training_superexec-serverapp
```

### Debug
```bash
# Verificar se imagens estão disponíveis em todas as máquinas
docker service ps fl-training_superexec-clientapp-1 --no-trunc

# Forçar redistribuição
docker service update --force fl-training_superexec-clientapp-1
```

## 📊 Configuração de Recursos

O `docker-compose.swarm.yml` já define limites:
- **CPU**: 4 cores por cliente
- **Memória**: 4GB por cliente

Para ajustar:
```yaml
deploy:
  resources:
    limits:
      cpus: '8'        # 8 cores
      memory: 8G       # 8GB RAM
    reservations:
      cpus: '4'        # Mínimo 4 cores
      memory: 4G       # Mínimo 4GB
```

## 🔐 Segurança (Produção)

Para produção, remova `--insecure` e configure TLS:

1. Gerar certificados
2. Montar volumes com certificados
3. Usar `--certificates` ao invés de `--insecure`

## 🎯 Benefícios Desta Configuração

✅ **Isolamento total**: Cada cliente em máquina separada
✅ **Sem contenção**: CPU/memória dedicadas
✅ **Escalável**: Adicione mais máquinas facilmente
✅ **Gerenciamento centralizado**: Um único ponto de controle
✅ **Rede automática**: Overlay network gerenciada pelo Swarm
✅ **Alta disponibilidade**: Restart automático em caso de falha

## 💡 Exemplo com IPs Reais

Se suas máquinas forem:
- **Máquina 1**: `192.168.1.10` (Manager)
- **Máquina 2**: `192.168.1.11` (Client 0)
- **Máquina 3**: `192.168.1.12` (Client 1)

```bash
# Na máquina 1
export REGISTRY=192.168.1.10:5000
docker swarm init --advertise-addr 192.168.1.10

# Nas máquinas 2 e 3
docker swarm join --token <TOKEN> 192.168.1.10:2377
```

## 🐛 Troubleshooting

### Serviço não inicia
```bash
docker service ps fl-training_<SERVICE_NAME> --no-trunc
docker service logs fl-training_<SERVICE_NAME>
```

### Imagem não encontrada
```bash
# Verificar se registry está acessível
curl http://192.168.1.100:5000/v2/_catalog

# Re-push da imagem
docker push $REGISTRY/fl-app-clientapp:latest
```

### Nó offline
```bash
docker node ls
docker node update --availability active <NODE_ID>
```

### Firewall bloqueando
Portas necessárias:
- **2377**: Gerenciamento do cluster
- **7946**: Comunicação entre nós
- **4789**: Overlay network
- **5000**: Registry
- **9092-9095**: Flower

```bash
# Ubuntu/Debian
sudo ufw allow 2377/tcp
sudo ufw allow 7946/tcp
sudo ufw allow 7946/udp
sudo ufw allow 4789/udp
sudo ufw allow 5000/tcp
sudo ufw allow 9090-9095/tcp
```
