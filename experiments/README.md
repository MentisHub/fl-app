# Preparação manual dos nós experimentais

Cada computador da faculdade é configurado localmente. Este diretório não inicia conexões remotas, não distribui credenciais e não coleta hostname, usuário, endereço de rede ou certificados.

Antes de iniciar um SuperNode, gere e guarde um fragmento de manifesto com um rótulo técnico não identificável:

```sh
python experiments/collect_node_profile.py \
  --profile-label lab-a-01 \
  --output manifest-fragments/lab-a-01.json
```

Use rótulos curtos com letras minúsculas, números e hífens. O fragmento registra sistema, arquitetura, versão do Python, quantidade lógica de CPUs e limites cgroup disponíveis.

## Configuração dos cenários

O plano de estudo está em `experiment-plan.toml`; ele descreve imagens,
dataset, modelo, particionamento, rodadas, clientes, intervenções e as 20
repetições por combinação. O plano é a configuração de trabalho, ainda não
congelada para a coleta principal: as revisões dos repositórios e o pin da
imagem C1/C3 no coordenador precisam ser resolvidos primeiro.
`[images]` fixa imagens nativas e instrumentadas por IDs Docker imutáveis
(`sha256:...`). C0/C2 usam Flower nativo; C1/C3 usam Flower instrumentado.
O seed-base 2026 gera seeds 2026–2045 da coleta principal, repetidas entre
as quatro condições para cada combinação cenário/repetição. Planos
específicos dos pilotos usam seed-base 12026 (r01=12026; r05=12030), fora da
faixa principal. Não copiar planos de `runs/pilot-*/plan.toml` para a coleta.

A ordem pareada é preparada sem iniciar execuções:

```sh
python experiments/prepare_schedule.py --output experiments/main-schedule.json
sha256sum experiments/main-schedule.json
```

O gerador ordena os pares cenário/repetição por SHA-256 de seed-base,
cenário, repetição e `pair`, depois randomiza C0–C3 dentro de cada par por
SHA-256 da condição. Cada par compartilha uma seed. Preserve o hash impresso
como evidência pré-run.
```sh
python experiments/render_run.py \
  --condition C3 --scenario client-delay --repetition 1
```

O resultado contém `image` e `run_config`; alterar `run_config` não reinicia
o SuperNode nem troca sua imagem.


Os parâmetros abaixo são enviados no `run_config` da execução; eles não pertencem à configuração ou às credenciais do SuperNode.

| Cenário | `experiment-scenario` | Parâmetros necessários |
| --- | --- | --- |
| Normal | `normal` | `experiment-id`, `experiment-condition`, `experiment-seed` |
| Rótulos corrompidos | `label_corruption` | `corrupt-partition-id`, `corrupt-label-fraction` |
| Cliente lento | `client_delay` | `delay-partition-id`, `fit-delay-seconds` e/ou `evaluate-delay-seconds` |
| Falha controlada | `client_failure` | `failure-partition-id`, `failure-phase`, `failure-round` |

As condições são `C0` (nativo), `C1` (eventos), `C2` (métricas) e `C3` (correlação). A FL App emite métricas apenas em C2 e C3. C2 usa a imagem nativa do Flower para não emitir eventos de ciclo de vida; C1 usa a imagem instrumentada do Flower e desativa métricas na FL App. Assim, cada condição isola os fluxos previstos.

Nas condições C2 e C3, a FL App também amostra recursos durante a execução,
com intervalo padrão de 5 segundos (configurável por
`MENTISHUB_RESOURCE_INTERVAL_SECONDS`). As séries são exportadas com o mesmo
`run_id`, `node_id` e atributos experimentais das métricas de treinamento:

| Métrica | Unidade |
| --- | --- |
| `fl_node_cpu_usage_ratio` | fração entre 0 e 1 |
| `fl_node_memory_usage_ratio` | fração entre 0 e 1 |
| `fl_node_memory_used_bytes` | bytes |
| `fl_node_network_receive_bytes_total` | bytes acumulados |
| `fl_node_network_transmit_bytes_total` | bytes acumulados |
| `fl_node_network_receive_bytes_per_second` | bytes por segundo |
| `fl_node_network_transmit_bytes_per_second` | bytes por segundo |
| `fl_node_network_receive_packets_total` | pacotes acumulados |
| `fl_node_network_transmit_packets_total` | pacotes acumulados |
| `fl_node_network_errors_total` | erros acumulados |
| `fl_node_network_drops_total` | descartes acumulados |
| `fl_node_gpu_utilization_ratio` | fração entre 0 e 1, por GPU |
| `fl_node_gpu_memory_used_bytes` | bytes, por GPU |
| `fl_node_gpu_memory_total_bytes` | bytes, por GPU |

As métricas de GPU são opcionais: quando `nvidia-smi` não está disponível, o
treinamento continua e as séries de GPU não são emitidas.

O agente mede CPU e memória do host e GPU visível ao host. Para rede, o agent
compartilha o namespace de rede do container SuperNode via
`--network container:<nome>`; portanto as séries de bytes e pacotes são do
container SuperNode/ClientApp, não de todas as interfaces do host. O tráfego
OTLP do próprio agent também usa esse namespace e entra nos contadores. O
agent não monta `/var/run/docker.sock`. Métricas de disco só são emitidas se
`NODE_AGENT_DISK_PATH` apontar para um volume do host montado explicitamente.

Todo cenário deve usar um identificador de experimento único por condição,
cenário e repetição, além de seed e manifesto congelados antes da execução.
Não altere os parâmetros depois de observar o resultado.

## Coordenação por SSH

Após configurar o acesso remoto, copie `inventory.example.toml` para `inventory.toml` na máquina coordenadora e substitua os IDs de exemplo no mapa `images` de cada nó pelos IDs completos reportados pelo daemon Docker desse nó. Crie o arquivo de ambiente local em cada nó a partir de `supernode.env.example`, substitua o ID placeholder de `FL_APP_IMAGE` por um ID local real e configure a PSK protegida antes de `preflight`, `start` e `agent-start`; a ação `profile` não lê nem exige esse arquivo. Os arquivos reais ficam fora do Git.

O coordenador exige uma chave SSH dedicada e um `known_hosts` já preenchido. Ele não aceita senha, não desabilita a verificação de host e não envia PSKs, certificados ou tokens.
Para hosts Windows com Docker no WSL, defina `wsl_distribution = "Ubuntu-24.04"` na entrada correspondente do inventário. O SSH continua conectando ao Windows; o coordenador chama o agente fixo dentro dessa distribuição com `wsl.exe -u root`, sem adicionar o usuário SSH ao grupo `docker` e sem abrir `sshd` no WSL. Instale o checkout em um caminho absoluto sem espaços, por exemplo `/opt/mentishub/fl-app`, e mantenha o arquivo de ambiente em caminho local protegido. Os containers SuperNode e node-agent ativos mantêm o WSL em execução entre chamadas SSH; se ambos pararem, o WSL poderá desligar.

No plano experimental, `FL_APP_IMAGE` e `IMAGE_PULL_POLICY="never"` evitam
pulls implícitos. O inventário local mapeia os papéis `native` e
`observability` para IDs Docker `sha256` completos por nó. Os IDs variam entre
mecanismos Docker, mas a preparação verifica que configuração e camadas de cada
papel são iguais. O plano usa `native` em C0/C2 e `observability` em C1/C3.
`--image-role` resolve o ID local para `start` ou `replace`; `--image-ref`
continua disponível para um ID comum explícito. Antes de `replace`, confirme
que não há lease Flower ativo; a ação para e remove somente o SuperNode e o
node-agent indicados no arquivo local. ServerApps não são alterados.

Em máquinas com GPU NVIDIA, instale e valide previamente o NVIDIA Container
Toolkit e configure `GPU_RUNTIME="all"`. O agente então acrescenta `--gpus all`
ao `docker run`. Antes dos pilotos, ambas as imagens SuperNode — nativa e de
observabilidade — precisam incluir PyTorch com CUDA compatível, e a imagem de
node-agent precisa enxergar `nvidia-smi`. Ter GPU no host ou no container, por
si só, não basta:

O FAB fixa `torch==2.11.0` e `torchvision==0.26.0`; backend CUDA usa as
builds cu128/CUDA 12.8. As duas imagens instalam o conjunto completo de
`bake-deps.txt`. Para o estudo, passe também
`--build-arg RUNTIME_DEPENDENCY_INSTALLATION=false` nos dois builds abaixo.
Sem esse argumento, o padrão `true` preserva instalação de FABs genéricos.

```sh
docker build -f fl-app/docker/Dockerfile.native --build-arg TORCH_BACKEND=cu128 \
  -t mentishub/fl-app:native-cu128 .
docker build -f fl-app/docker/Dockerfile --build-arg TORCH_BACKEND=cu128 \
  -t mentishub/fl-app:observability-cu128 .
docker run --rm --gpus all --entrypoint python3 mentishub/fl-app:native-cu128 \
  -c "import torch; assert torch.cuda.is_available()"
docker run --rm --gpus all --entrypoint python3 mentishub/fl-app:observability-cu128 \
  -c "import torch; assert torch.cuda.is_available()"
```

Para completar uma base já congelada, use `fl-app/docker/Dockerfile.prepared`
com `BASE_IMAGE` apontando para a base local e `BASE_IMAGE_ID` contendo seu ID
completo. `TORCH_BACKEND=cu128` mantém e verifica o backend CUDA 12.8 da base;
`TORCH_BACKEND=cpu` instala os wheels CPU exatos pelo índice oficial PyTorch.
Escolha conforme o perfil efetivo do SuperNode: `GPU_RUNTIME=none` usa a variante
CPU; `GPU_RUNTIME=all` exige cu128 com GPU realmente disponível.
Não habilite GPU nem relaxe readiness para contornar um perfil divergente.
Essa camada fixa `mentishub.runtime-dependency-installation=false`, sem alterar
código Flower. Distribua os artefatos e reconfira configuração/camadas antes de
trocar workers.
Em pouco espaço, não exporte as duas imagens simultaneamente nem remova caches
ou volumes antigos sem autorização.

O preflight confere o label contra o comando real do SuperNode e executa imports
com o interpretador do container. O manifesto exige instalação desabilitada em
todos os workers e evidência completa de PyTorch, CUDA, Flower, datasets e
OpenTelemetry. A sonda do ServerApp usa a imagem imutável sem rede; saída e
tempo são limitados e seu container é removido explicitamente. GPU cu128 precisa
estar disponível nos clientes. Ausência, divergência ou falha bloqueia o estudo:
não aciona download, CPU alternativo ou retry.

O agente de recursos também precisa de `--gpus all` para ler `nvidia-smi`.
`NODE_AGENT_NODE_ID` deve conter no ambiente local o ID numérico Flower do
SuperNode, não o identificador de certificado da plataforma. Depois que a
execução estiver criada, `agent-start` exige os metadados do run:
`--run-id`, `--condition`, `--scenario` e `--repetition`. Use o `run_id`
Flower, condição C0–C3, cenário (`normal`, `label_corruption`, `client_delay`
ou `client_failure`) e repetição planejada.

```sh
python -m experiments.orchestrate --inventory experiments/inventory.toml preflight
python -m experiments.orchestrate --inventory experiments/inventory.toml --parallelism 3 profile
python -m experiments.orchestrate --inventory experiments/inventory.toml --parallelism 3 replace --image-role native
python -m experiments.orchestrate --inventory experiments/inventory.toml --parallelism 3 agent-start --run-id 123 --condition C2 --scenario client_delay --repetition 3
python -m experiments.orchestrate --inventory experiments/inventory.toml --parallelism 3 agent-stop
python -m experiments.orchestrate --inventory experiments/inventory.toml status
python -m experiments.orchestrate --inventory experiments/inventory.toml --parallelism 3 stop
```

`replace` reprovisiona containers somente depois da confirmação de lease ocioso;
`agent-start` não cria nem inicia o treinamento na plataforma. Essa operação
continua separada e exige autorização própria. O coordenador não sincroniza o
checkout nem arquivos de ambiente: eles precisam existir nos caminhos do
inventário antes de qualquer ação.

## Manifest e evidências por execução

Antes de criar uma execução, registre o preflight dos três SuperNodes e o FAB
efetivamente enviado à API. O arquivo de metadados do FAB deve conter `id`,
`hash` SHA-256 completo e `version`; `create_manifest` confere o arquivo FAB
local contra esse hash e exige que os SuperNodes estejam rodando as imagens
da condição selecionada. Cada diretório de execução é único: não sobrescreva
manifest, dados ou logs de tentativas inválidas.

```sh
python -m experiments.orchestrate --inventory experiments/inventory.toml \
  --parallelism 3 --evidence-dir experiments/runs/<run>/evidence preflight
python -m experiments.create_manifest \
  --plan experiments/experiment-plan.toml \
  --inventory experiments/inventory.toml \
  --evidence-dir experiments/runs/<run>/evidence \
  --condition C3 --scenario normal --repetition 1 \
  --fab-file <bundle.fab> --fab-metadata <fab-upload.json> \
  --output experiments/runs/<run>/manifest.json
```

Após a execução, preserve a resposta do treinamento com os IDs da plataforma
e do Flower, a janela UTC real e os eventos. O exportador de logs arquiva
SuperLink, ServerApp e os três SuperNodes em `docker-logs/`, cada arquivo com
modo `0600`, índice SHA-256, janela e código de saída. Execute-o **antes**
de substituir ou remover os containers. Os logs podem conter dados sensíveis:
não os versione nem imprima no terminal.

```sh
python -m experiments.export_docker_logs \
  --manifest experiments/runs/<run>/manifest.json \
  --inventory experiments/inventory.toml \
  --since 2026-09-28T01:27:12Z --until 2026-09-28T01:48:00Z \
  --serverapp-container serverapp-xxxxxxxx
python -m experiments.export_flower_events \
  --flower-run-id <id-decimal-sem-sinal> \
  --output experiments/runs/<run>/task-events.jsonl
```

Use os horários da execução concreta; os valores acima ilustram apenas a
sintaxe. Falhas de exportação ficam registradas no índice e invalidam a
alegação de cobertura do artefato. Classifique tentativas com agente
indisponível antes do início ou FAB divergente na tabela de inválidas,
preservando os respectivos artefatos.

O piloto de uma condição/cenário pode executar o ciclo completo via
`run_pilot.py`: preflight, manifest, criação/deploy/run pela API autenticada,
agentes dos três nós, verificação do estado terminal no Flower, exportações e
parada apenas dos agentes e do ServerApp desta execução. O preflight reprova
containers `node-agent` preexistentes; pare agentes órfãos somente depois de
confirmar que não há execução ativa no projeto. O serviço de API é
executado dentro de `platform-backend`; credenciais não são copiadas para os
nós nem para o coordenador. A imagem do ServerApp deve estar fixada no
backend (`FL_APP_IMAGE` para C1/C3, `FL_APP_NATIVE_IMAGE` para C0/C2); o
manifest registra o ID Docker efetivo e o lançamento o reconfere antes
de iniciar o Flower. O script **não** troca automaticamente imagens dos
SuperNodes: `replace --image-role` exige que a execução anterior esteja
terminal e arquivada.

Se o treinamento falhar e a finalização dos recursos também falhar, o executor
preserva a exceção original e acrescenta a falha de finalização como nota.
Sem uma falha anterior, a exceção de finalização continua fatal. Isso não
autoriza retry nem transforma a tentativa arquivada em uma execução válida.

Os recursos do ambiente são coletados em arquivos locais privados por
`resource_sampler.py` (Linux/WSL) e `resource_sampler.ps1` (Windows físico),
em cinco fluxos distintos a cada 5 s. A recuperação por SSH não controla
a vida do coletor; o arquivo remoto só é removido após exportação fechada
verificada por SHA-256.

No Windows, `disk_idle_percent_raw` preserva o menor percentual de ociosidade
informado pelo WMI entre os discos físicos, excluindo `_Total`.
`disk_busy_ratio = 1 - min(100, disk_idle_percent_raw) / 100` segue a
[normalização percentual padrão do PDH](https://learn.microsoft.com/en-us/windows/win32/api/pdh/nf-pdh-pdhgetformattedcountervalue).
Um percentual acima de 100 não significa que o disco ficou indisponível.
Disco ausente, consulta falha e percentual nulo, negativo ou não finito continuam
registrados como erro e bloqueiam a validação; nenhuma amostra ausente recebe
zero. O coordenador confere a consistência entre o valor informado e a ocupação.

No Linux/WSL, `container_stats_diagnostics` distingue saída Docker não zero,
timeout do subprocesso, erro de sistema, campos inválidos e ausência de
registros. Conserva hashes/tamanhos das saídas, categorias de stderr e
campos numéricos permitidos dos contêineres configurados, sem copiar texto
livre ou metadados. A extração limita-se a dois registros de até 4096 bytes,
com até 64 caracteres por campo. Não acrescenta consultas ou retries:
ausência ou invalidade de uma medição continua fatal para a validação.
Falhas antigas sem esse contexto não permitem reconstruir a resposta
nativa a partir de `container_stats_unavailable`.

As quantidades Docker preservam unidades SI/IEC e aceitam notação científica
legítima, como `1e+03MB`, gerada pelo
[formatador de três algarismos significativos](https://github.com/docker/go-units/blob/v0.5.0/size.go).
Sintaxe malformada, valores negativos e conversões não finitas permanecem
erros; o parser não recupera precisão omitida pelo formatador.

O processo `docker stats` tem limite de 5 s, com a mesma consulta e
cadência-alvo de 5 s. Duração e timestamps reais permanecem no JSONL.
Timeout continua fatal, sem nova consulta ou reutilização de dados antigos.
A alternativa já existente após saída não zero não foi alterada.

`main-v8` está parado com **1/320 execuções válidas**. A segunda tentativa,
C2/label_corruption/r03, teve zero resultados e três falhas no primeiro fit
durante interrupção compartilhada do acesso externo dos clientes. As cinco
coletas sobreviveram e fecharam com selos cooperativos e hashes íntegros; isso
não valida o treinamento. O iniciador específico da interrupção não foi provado.

Foi confirmado um defeito independente de preparação: imagens com Torch
2.11/CUDA 12.8 não impediam o instalador isolado de baixar Torch 2.14/CUDA 13.
As primeiras instalações duraram 421–463 s e terminaram depois da falha do fit.
A preparação separada foi aprovada e implementada conforme RF-EXP-07.
O FAB fixado foi construído e enviado à plataforma. A distribuição das duas
imagens aos três workers e ao coordenador terminou, com configuração e camadas
verificadas. A preparação preservou os hashes dos 568 arquivos Python nativos
e 784 instrumentados. `lab-p0` mantém sua exposição CPU, com Torch 2.11/vision
0.26 CPU; `lab-p1`/`lab-p2` mantêm CUDA 12.8 e GPU disponível. As duas funções
ServerApp passaram pelos imports offline, com instalação em runtime desligada.
A primeira tentativa técnica com essa preparação completou seis rodadas,
sempre com três resultados e zero falhas em fit/evaluate, mas não dez.
Flower terminou `failed` por ausência de heartbeat. O coordenador registrou
interrupção do Tailscale por watchdog e recuperação do PostgreSQL; não foi
estabelecido o iniciador comum. O observador do backend perdia a supervisão e
lançava uma exceção não tratada quando sua consulta de reabertura encontrava
o banco indisponível. Essa falha foi corrigida e o backend real reconciliou
o run como `FAILED`. As 18 entradas de logs Flower, cinco logs Docker e cinco
fluxos brutos de recursos foram preservados, sem aprovar a cobertura terminal.
A calibração independente
`sealed-native-c2-label-corruption-r01-observer-recovered` passou em dez rodadas,
com três resultados e zero falhas em cada fit/evaluate, sem instalação de
dependências/download de Torch nos logs medidos. Os cinco fluxos cobrem a janela
completa, têm SHA-256 remoto confirmado, zero erros durante treinamento e
intervalo máximo de 5,038 s. A plataforma e Flower concordam em conclusão
bem-sucedida. Isso comprova esse intervalo, não estabilidade futura do host.
`main-v9` parou com **41/320 execuções válidas**. A 42ª tentativa,
`flower-observability-v9-C0-client-delay-r17`, continua inválida: o executor
encontrou o PostgreSQL em recuperação, e a finalização também reportou falha
de limpeza nos dois Windows. Seus cinco fluxos, 13 logs de tarefas Flower e
cinco logs Docker foram preservados. A causa específica da limpeza histórica
não foi recuperada; diagnósticos reais posteriores passaram na ordem original
de parada/exportação/limpeza, sem retry nem aumento dos limites.

O banco de desenvolvimento usa `init: true` para separar o postmaster do PID 1;
o crash provocado por término de um processo órfão com código 2 deixou de ocorrer
no smoke implantado. A falha de finalização passa a ser nota da exceção original
quando ambas ocorrem. Isso não revalida a tentativa anterior.

O usuário autorizou operação autônoma até a conclusão das 320 células e do
dashboard, incluindo correções comprovadas e reinício integral quando necessário.
O plano `main-v10-plan.toml` e seu cronograma preservam todas as células pareadas,
seeds e ordem de `main-v9`; os resultados anteriores ficam excluídos do novo lote.
O lançamento exige nova calibração nativa de dez rodadas, participação esperada
e cinco fluxos íntegros com finalização verificada. O estado operacional fica em
`experiments/runs/main-v10`; lançamento ou serviço saudável não provam conclusão.
Na recuperação, os três containers continuavam ativos, mas seus workers
estavam offline no Control API Flower. Os logs do SuperLink mostraram erros
SQLite `database is locked` no incidente; não foi estabelecido o iniciador
desse bloqueio e nenhum timeout foi ampliado. A reconexão dos mesmos três
containers restaurou três workers online. O certificado expirado do Linux
foi renovado pela rotação assinada existente, preservando identidade/chaves;
o helper passou a gravar a CA em `$CERTS_DIR/ca.crt`. A calibração interrompida
foi arquivada como `FAILED`/Flower `stopped`, com zero eventos, dois logs de
tarefas e cinco logs Docker, sem aprovação. A validação também passou a
exigir `completed` e dez rodadas no cenário de falha controlada, em vez de
aceitar treinamento interrompido. Esses reparos não revalidam lotes antigos.
Os dois certificados Windows também foram renovados com as mesmas identidades
ativadas e chaves registradas, com validade até 10/10/2026; os três workers
recarregaram seus certificados sem nova ativação. O launcher serial bloqueia
outro ServerApp ativo antes de criar treinamento. O smoke real com um container
isolado comprovou essa rejeição. A calibração `native-postgres-init-c2-delay-v2-r01`
permanece inválida por ausência de heartbeat da tarefa após a primeira rodada;
seus cinco fluxos fechados tiveram hashes remotos confirmados e zero lacunas
acima de 15 s, apesar de uma indisponibilidade transitória do transporte.
O PostgreSQL permaneceu saudável e sem reinício nesse intervalo.
A calibração independente `native-postgres-init-c2-delay-v3-r01` concluiu
dez rodadas C2 com atraso de 60 s em fit e evaluate de um único cliente:
três resultados e zero falhas em ambas as fases de todas as rodadas, 60 chaves
de métricas cliente/rodada/fase, nenhum evento de ciclo de vida nativo.
Os cinco fluxos cobrem a janela completa, sem erros durante treinamento ou
lacunas acima de 15 s, com sequência íntegra e SHA-256 remoto confirmado.
Parada, exportação e limpeza terminaram nos dois Windows e no Linux.
Esses resultados autorizam o freeze de `main-v10`, não sua conclusão.

`main-v10` interrompeu o agendamento após cinco células validadas. A sexta,
`C1/client-failure/r14`, permaneceu sem concluir a segunda rodada até o limite
existente de 90 minutos; não conta como sucesso. Os cinco coletores locais
continuaram íntegros durante a indisponibilidade de recuperação SSH, portanto
essa interrupção de transporte não explica, por si só, o treinamento parado.
O SuperLink registrou bloqueios SQLite e dois workers perderam conectividade.
Foi reproduzido um defeito específico: polling de tarefas tentava atualizar
tokens mesmo sem tarefas expiradas. Com um escritor concorrente, a consulta
falhou após 5,012 s; com a guarda somente leitura, retornou o estado confirmado
em 0,002 s, no mesmo runtime e sem alterar o timeout de produção.
Seis testes de banco real verificaram leitura concorrente, heartbeat, expiração
de `STARTING` e `RUNNING`, falha da tarefa primária e preservação de run concluído.
A guarda foi implantada como camada isolada sobre a imagem anterior do
SuperLink; não recompilou as imagens de workers/ServerApp nem incluiu outras
alterações locais do Flower. A calibração real ainda é requisito para novo lote;
não revalida `main-v10` nem estabelece a causa de todos os cancelamentos RPC.

Na implantação, o assistente recriou o SuperLink sem verificar que seu banco
estava na camada descartável do container e sem fazer backup. O registro
operacional antigo foi perdido; os arquivos arquivados não restauram esse
banco. A sexta tentativa havia sido arquivada antes da recriação: 27 eventos
Flower, 27 persistidos, oito logs de tarefas e cinco logs Docker, com
`FAILED`/`stopped`. O incidente está em
`main-v10/coordinator-recreation-incident.json`.
O usuário autorizou explicitamente reativação com as mesmas chaves, aceitando
novos IDs Flower e outro lote integral separado. As três chaves públicas
foram comparadas com os registros da plataforma; a recuperação usou a Control
API nativa e atualizou somente esses três vínculos. Chaves e certificados
existentes não foram substituídos. O novo volume `superlink_state` passou pela
recriação real do container preservando os três IDs exatos; uma cópia consistente
SQLite ficou preservada antes desse teste. As federações locais são somente
memória e tiveram as associações reaplicadas após a recriação, sem novos IDs.
Os três workers foram observados online. Isso comprova recuperação do registro
novo e conectividade, não restauração do histórico nem conclusão de treinamento.

`flower-sql-readguard-calibration-C1-client-failure-r14` completou dez rodadas
e arquivou 182 eventos, mas fica excluída: os recursos ainda declaravam os IDs
antigos, enquanto os eventos de cliente usavam os novos. A validação anterior
não detectava essa divergência. Os três `NODE_AGENT_NODE_ID` remotos foram
migrados sem reescrever o arquivo histórico. O launcher agora rejeita IDs que
não coincidam com os registros atuais, antes de criar treinamento; o smoke
real com o manifesto antigo manteve a contagem de treinamentos inalterada.
A validação também rejeitou o arquivo real com IDs divergentes e um
contraexemplo temporário com eventos de cliente sem identidade.
As novas calibrações usam `sql-readguard-calibration-v2-plan.toml`, com
as mesmas seeds e cenários, e diretórios separados.

A calibração corrigida C2/client-delay/r01 completou dez rodadas, com três
resultados e zero falhas em fit/evaluate por rodada, 60 chaves de métricas
cliente/rodada/fase e cinco fluxos íntegros. A C1/client-failure/r14 também
completou dez rodadas: 182 eventos, 60 resultados terminais de fases e apenas
a falha controlada em fit do cliente previsto na primeira rodada. Nas duas,
manifesto, recursos e sinais federados usam os mesmos IDs; não houve erros
de amostragem durante o treinamento. Os arquivos `calibration-proof.json`
preservam a aceitação independente; não representam conclusão das 320 células.

`main-v11` encerrou antes da primeira célula: o runner e os dois supervisores
falharam na sondagem inicial de dependências; `results/` permaneceu vazio.
O freeze e os logs estão preservados, com `startup-failure-proof.json`.
A sondagem nativa isolada passou em 9,06 s, três sondagens nativas simultâneas
em 11,38 s e a instrumentada isolada em 8,93 s. A hipótese de contenção não
se reproduziu; a causa transitória do timeout não foi estabelecida.
O reinício autônomo autorizado usa outro namespace, `main-v12`, sem alteração
de código, limites da sondagem, células, seeds ou ordem experimental.

O usuário relatou reinício do computador durante a inicialização de `main-v12`.
Os PIDs do runner e dos supervisores desapareceram; `results/` ficou vazio,
sem treinamento ativo na plataforma. Os três workers permaneceram online,
com os mesmos IDs, comprovados por preflight e heartbeats da Control API.
`main-v12/reboot-reconciliation.json` preserva essa reconciliação.
O lote separado `main-v13` mantém as células, seeds, fontes de instrumentação
e limites de validação. Seu launcher espera o primeiro treinamento iniciar
antes de abrir os supervisores, inicializando cada um somente após o anterior
confirmar o freeze. Isso evita três importações pesadas simultâneas na partida;
não estabelece a causa do timeout anterior nem amplia seus limites.
O contrato de conclusão é [infrastructure #2](https://github.com/MentisHub/infrastructure/issues/2).

### Preparação do coordenador local e cópia no PC

`main-v13` parou após duas células válidas; a terceira,
C0/label-corruption/r03, teve uma falha não controlada em fit na rodada 9.
`main-v13/transport-failure-proof.json` conserva a correlação: Fleet/SSH
remotos ficaram indisponíveis enquanto Runtime local continuou respondendo;
os coletores locais sobreviveram. O iniciador exato do problema de rede não
foi estabelecido. As três tentativas ficam preservadas, sem reaproveitamento
em outro lote.

A próxima topologia aprovada coloca a unidade coordenadora completa em
`lab-p0`, com atribuição física `coordinator_plus_client`. As permissões LAN,
o certificado da mesma CA e a chave SSH dedicada foram delimitados. O guard
de ingresso foi instalado por sudo e validado antes da cópia fria do estado.
Não execute `init.sh`, seed, criação de novos IDs Flower ou troca da CA.
O novo lote precisa de calibração nativa e falha controlada no destino antes
do freeze, com os mesmos três IDs e os cinco fluxos de recursos.

O snapshot mostrou `DOCKER-USER` vazio, com encaminhamento Docker antes do
UFW. O instalador `docker/network/install-lab-v14-ingress.py`, no agregador,
foi copiado e conferido por SHA-256 no p0. Ele prepara apenas uma tabela própria
antes do DNAT: TCP 9092/8443/4318 para o IP/interface LAN verificados,
aceitando somente os dois Windows. Não modifica SSH, UFW ou Tailscale.
A execução sem sudo foi recusada, e o runner recusou uma unit de ingresso
inativa. A instalação privilegiada confirmou a unit ativa e as demais políticas
inalteradas. O teste TCP real alcançou as três portas de ambos os Windows e
bloqueou as três de uma origem Docker não autorizada. A prova protegida está
em `lab-v14-preparation/ingress-transport-proof.json`; TLS e treinamento ainda
exigem calibração dos serviços migrados.

`lab-v14-preparation/verified-https-images.json` registra seis imagens worker
e duas ServerApp, com camadas originais preservadas e somente o helper HTTPS
atualizado. O build usou imagens locais, sem instalação de dependências.
As imagens não foram aplicadas aos containers ativos nessa preparação.
As duas imagens ServerApp antigas e suas novas camadas deixaram de estar
disponíveis no Docker do PC durante a preparação. As bases originais foram
encontradas intactas em p0; `lab-serverapp-images.json` registra as novas
camadas construídas diretamente nesse daemon, sem alterar dependências.
Esses IDs locais, não os IDs desaparecidos, devem compor o novo freeze.
`tls-preparation.json` registra a raiz/chave de serviço preservadas, SAN LAN
e a chave HTTPS distinta; o bundle original permanece intacto.

`checkout-transfer.json` registra a cópia resumível das fontes, verificada
por checksum, e quatro arquivos protegidos conferidos por SHA-256. Os entrypoints
do scheduler e a configuração Compose foram exercitados no próprio p0;
nessa etapa de preparação nenhum serviço coordenador havia sido iniciado.
`preloaded-images.json` registra as nove imagens originais dos serviços e
as duas ServerApp presentes no destino.
`dependency-transfer.json` registra os volumes de dependências copiados e
conferidos por comparação do tar extraído.

O teste de startup offline encontrou o bootstrap ausente de `pnpm@10.19.0`.
`lab-backend-image.json` fixa uma camada sobre a imagem original, contendo
somente o cache/runtime desse gerenciador já existente no backend. A `.venv`
original do gerador protobuf também foi copiada com checksum, preservando
Python 3.11.2 e grpcio-tools 1.84.0. O teste no destino, com rede `none`,
passou instalação offline/frozen, geração Flower protobuf e seis imports
do runtime backend, sem acessar banco ou iniciar a plataforma. O novo
freeze deve usar a imagem backend desse registro, não sua imagem-base.

O corte seguinte parou os três workers e os nove writers coordenadores da
origem. `state-transfer.json` registra cópias frias verificadas de PostgreSQL,
SQLite Flower, storage, Prometheus e aplicações `.flwr`, preservando os volumes
originais. Apenas `runtime-envs` permanece exclusivamente na origem: o
instalador que usa esses ambientes está desabilitado nas imagens seladas.
O storage precisou de nova cópia fria com `user.*`; oito arquivos e 16
atributos tiveram o mesmo digest nos dois hosts. `storage-metadata-proof.json`
registra o download real do FAB pelo SDK com o SHA-256 original, sem upload.

Os nove serviços estão no laboratório, sem reinício observado na verificação
do corte; PostgreSQL preservou os 252 treinamentos anteriores e os cinco IDs
Flower registrados, incluindo os dois históricos offline.
`worker-endpoint-cutover.json` registra a troca dos endpoints sem alterar os
demais campos, IDs ou credenciais. Os três workers verificaram TLS 1.3 de
Fleet, recusa de GET no caminho HTTPS de ativação e OTLP mTLS com requisição
vazia, conforme `service-tls-proof.json`. A calibração de treinamento é separada.

As calibrações separadas passaram: `native-normal-r03` (C2) concluiu dez
rodadas, 60 chaves de métricas cliente/rodada/fase e zero eventos nativos;
`observability-client-failure-r01` (C1) concluiu dez rodadas com a falha
controlada, 182 eventos brutos/persistidos e 120 eventos de nodes.
Ambas passaram na validação dos cinco fluxos e do suplemento coordenador,
com respectivamente 68 e 73 amostras na janela de treinamento, nove papéis
e binding do ServerApp. As duas preparações anteriores recusadas permanecem
separadas; nenhuma foi convertida em célula do lote.

`main-v14` foi congelado com 320 IDs, 16 grupos condição/cenário e 20
repetições, seeds 2026–2045 e a ordem pareada de v13. Encerrou no limite
da segunda célula validada, sem treinamento ativo, após falha do supervisor
de runtime na transição terminal. A instrumentação medida, a proveniência,
as duas células válidas e os logs do observador permanecem intactos.
O plano/schedule `main-v15` mantém os mesmos pares e parâmetros em namespace
separado; exige novo freeze e lançamento, sem reaproveitar células de v14.

No plano do novo lote, declare:

```toml
[deployment]
coordinator_node_label = "lab-p0"
host_resource_attribution = "coordinator_plus_client"
coordinator_services = [
  "platform-backend", "superlink", "supabase-db", "supabase-auth",
  "supabase-rest", "supabase-storage", "supabase-kong",
  "otel-collector", "prometheus",
]
```

Isso gera manifest schema 2 e exige
`resource-samples-coordinator_containers-lab-p0.jsonl` e
`coordinator-coverage.json`, além dos cinco fluxos obrigatórios. O freeze
também inclui `coordinator_resources.py` e `bounded_command.py`. O total
físico de p0 não é recurso de worker isolado e não deve ser corrigido por
subtração de containers.

O observador v14 confundiu o sample final `training_active=false` com uma
falha de correlação: o selo coordenador já estava válido, mas a exportação
dos cinco fluxos ainda terminava. `v14-observer-failure-proof.json` registra
a cronologia, o encerramento em duas células válidas e zero retries.
`watch_main_v15.py` exige o selo coordenador completo antes de entregar essa
fase ao supervisor de arquivos. Um sample terminal sem selo só permanece
pendente por 15 s; selo adulterado e retomada depois da transição são recusados.
O smoke reproduziu a falha antiga com evidência real, aceitou a finalização
selada sem declarar a célula completa e recusou selo ausente/adulterado,
preservando todos os hashes dos arquivos reais.
`launch_main_v15.py` mantém runner e dois supervisores locais, confere seus
hashes antes do lançamento e não depende do PC para treinar.

A cópia de um lote para outro exige atenção a dois nomes distintos: o namespace
hifenizado (`main-v14`) e os arquivos com underscore (`launch_main_v14.py`,
`watch_main_v14.py`). Substituir só o primeiro produz um freeze que atesta o
supervisor antigo e um lançamento que executa o lote anterior. As duas
tentativas erradas de v15 foram recusadas antes de qualquer treinamento e
preservadas em `main-v15/superseded-freeze` e
`main-v15/failed-launch-wrong-launcher.json`; o freeze válido registra os
hashes de `launch_main_v15.py` e `watch_main_v15.py`, e o arquivo congelado
casa com o digest do lote.

No PC, o espelhamento é uma operação separada:

```sh
python -m experiments.evidence_mirror \
  --ssh-host <conta-no-coordenador> \
  --ssh-key <chave-local-nao-transferida> \
  --known-hosts <hosts-verificados> \
  --source-cohort <caminho-absoluto-do-lote-no-laboratorio> \
  --destination <copia-local-exclusiva-do-lote>
```

Cada invocação copia somente células fechadas, mantendo válidas e inválidas
distintas, conferindo SHA-256/tamanho e promovendo a célula completa. Saída
0 indica ciclo completo; 2 indica transporte pendente, a retomar no próximo
ciclo; 1 recusa evidência/destino incompatível. Uma conexão perdida não apaga
cópias existentes e nunca repete treinamento. O serviço periódico do PC deve
chamar apenas esse comando, sem integrar a dependência ao scheduler do lab.
O smoke real p0 → PC preservou 47 membros de duas tentativas, recuperou uma
terceira após indisponibilidade simulada e recusou adulteração local sem
sobrescrever. O coletor suplementar foi exercitado com nove serviços Docker
e um container temporário rotulado como ServerApp, com vínculo e selo
validados; não executou treinamento e não substitui a calibração no destino.

O timer de usuário `mentishub-main-v14-evidence-mirror.timer` está habilitado
e ativo no PC, com novo ciclo 60 s após terminar o anterior. Dois ciclos
reais de uma unidade temporária provaram execução sem sobreposição e
preservação dos arquivos brutos; outra execução systemd aceitou saída 2
durante indisponibilidade de transporte, sem repetir treinamento.
O primeiro ciclo da unidade definitiva terminou com saída 0. O namespace
`main-v14` no laboratório foi reservado vazio: não representa freeze,
calibração ou início de treinamento; há zero células desse lote copiadas.

As opções SSH do espelho incluem `ServerAliveInterval=15` e
`ServerAliveCountMax=4`. Sem keepalive, uma transferência morta permanece
`ESTABLISHED` com zero bytes e bloqueia a invocação inteira: um ciclo real
ficou 40 min preso em `coordinator-superlink.log` de
`C1-normal-r07`, com as 21 células já validadas no laboratório e apenas 15
copiadas. O limite por comando de `run_bounded` (600 s) não interrompeu esse
ciclo; com o keepalive o transporte morto cai sozinho e o próximo ciclo
retoma. A unidade também passou a limitar `TimeoutStartSec=20min` e
`TimeoutStopSec=60s`, para que uma invocação presa não impeça os ciclos
seguintes.

Com autorização do usuário, 147 execuções antigas encerradas (135 `COMPLETED`,
12 `FAILED`) foram compactadas em `closed-evidence-archives-20261004/`.
Cada `.tar.zst` conserva os caminhos relativos originais de `experiments/runs`;
seu `.inventory.json` registra todos os membros e SHA-256 de cada arquivo.
O arquivo foi reaberto e verificado integralmente, e arquivo, inventário e índice
foram sincronizados em disco antes da remoção dos originais correspondentes.
`index.json` localiza cada execução; `removal-receipts.jsonl` e
`completion-proof.json` registram a operação. São 1.441.042.932 bytes originais
em 73.952.004 bytes de arquivos compactados. Esses valores são lógicos:
o espaço livre físico observado depois foi 6.361.145.344 bytes, pois Btrfs
já comprimia os dados. `main-v10`, `main-v11`, calibrações `sql-readguard`,
`sealed-v9-preparation` e planos/fontes/proveniências externos às execuções
compactadas permaneceram intactos. Para consultar caminhos antigos removidos,
use o índice e o membro correspondente no arquivo compactado.

Cada lote mantém supervisão independente de runtime e arquivos. Uma tentativa
inválida interrompe o agendamento, sem retry silencioso nem alteração do freeze.
`main-v7` parou após quatro células válidas: o Windows físico `lab-p1` foi
registrado como `exited` sem confirmação cooperativa, apesar dos cinco arquivos
íntegros. Uma corrida foi reproduzida no Windows nativo e no Linux: uma leitura
antiga de `running` precedia a consulta do processo, encerrado depois de gravar
`stop_requested`. A correção preservou o selo nos dois hosts Windows e no
Linux; término por limite de amostras continuou inválido. O interleaving
histórico exato não foi registrado; a tentativa anterior permanece inválida.
`main-v4` parou após quatro células válidas por rejeição de
`NetIO` científico; `main-v5`, após três, por timeout local de 3 s. Os recursos
dessas duas tentativas permanecem inválidos. `main-v6` parou após uma célula
válida: interrupções de conectividade coincidiram com falhas de todos os
clientes em duas avaliações. Seus cinco arquivos de recursos foram recuperados
integralmente; isso não torna válida a participação no treinamento.
Todos os lotes anteriores ficam preservados e excluídos de `main-v8`.
A calibração C3 com as fontes corrigidas terminou em duas rodadas, com 38
eventos, 12 chaves cliente/rodada/fase correlacionadas e cinco arquivos íntegros,
selados por parada cooperativa e sem lacunas. Ela não garante estabilidade
futura da rede. Não houve alteração de rede
ou relaxamento da validação. O atraso original de `main-v5` permanece
desconhecido; o limite de 5 s foi verificado com Docker real e atraso controlado.
Não altere fontes durante um lote congelado nem misture versões do coletor.

```sh
python -m experiments.run_pilot \
  --run-dir experiments/runs/<novo-piloto> \
  --plan experiments/runs/pilot-C3-normal-r01/plan.toml \
  --inventory experiments/inventory.toml \
  --fab-file <bundle.fab> --fab-metadata <fab-upload.json> \
  --condition C3 --scenario normal --repetition 1
```

Os 20 pilotos válidos (cinco por cenário) foram executados e reconciliados
em 2026-09-29. `pilot_queue.py` é exclusivo dos pilotos; não o retome sobre
diretórios existentes.

A coleta principal usa `run_main.py`, em execução serial e fail-closed. Antes
de iniciar, congele fontes/imagens e valide a cadência de métricas no piloto
técnico. A cada célula, o executor confere o papel de imagem, preserva uma
única tentativa, coleta o arquivo e grava hashes do cronograma, manifesto,
métricas e de todos os artefatos. Exceções ficam no ledger `invalid-runs.jsonl`,
sem incluir mensagens brutas potencialmente sensíveis. Não há retry automático.
Uma tentativa incompleta permanece no diretório e bloqueia avanço; retomada
exige artefatos íntegros e todas as células anteriores validadas.

```sh
python -m experiments.run_main \
  --schedule <cronograma-novo-congelado.json> \
  --plan <plano-novo-congelado.toml> \
  --inventory experiments/inventory.toml \
  --fab-file <FAB-fixado.fab> \
  --fab-metadata <metadados-do-FAB-fixado.json> \
  --runs-dir <diretório-exclusivo-do-novo-lote> \
  --provenance <proveniência-do-novo-freeze.json>
```

Este é um modelo de comando, não uma autorização para retomar `main-v8`.
Antes de preencher os caminhos, distribua e verifique as imagens, implante a
configuração do backend e prove dez rodadas nativas com três resultados e zero
falhas em cada fit/evaluate, workers novos sem instalação durante treinamento
e cinco fluxos de recursos íntegros. Uma calibração aprovada vale para aquele
intervalo; futuras falhas externas continuam invalidando a célula, sem retries
ocultos ou mistura com resultados anteriores.

Retomada usa `--start-at <experiment_id>` somente após validar as células
anteriores. O cronograma congelado não pode ser sobrescrito nem alterado;
mudança do plano exige uma nova revisão prévia.

Em erro ou timeout, mantenha os artefatos e os containers para diagnóstico;
o script não reexecuta silenciosamente nem contabiliza a tentativa como
válida. Para execução terminal iniciada fora desse script,
`python -m experiments.archive_run --run-dir <diretório> --inventory
experiments/inventory.toml` exporta os dados da API, cinco logs Docker
delimitados pela janela temporal com índice SHA-256, eventos Flower brutos
e logs brutos das tarefas Flower armazenados no SQLite do SuperLink. Os
logs das tarefas provam rodadas e resultados dos clientes em C0/C2, onde
eventos de ciclo de vida estão intencionalmente ausentes. Lacunas de entrega
dos eventos ficam registradas separadamente e nunca são imputadas.
