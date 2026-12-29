# Arquitetura: coordenação experimental por SSH

> Stack: [project.md](./project.md)  
> SRS: [srs-document.md](./srs-document.md)

## Integração

`experiments/orchestrate.py` é executado na máquina coordenadora e lê um inventário local, não versionado. Usa SSH com chave, `BatchMode=yes`, verificação estrita de host e arquivo explícito de `known_hosts` para chamar `experiments/node_agent.sh` em cada nó. Nós Linux nativos executam o agente diretamente. Hosts Windows podem definir `wsl_distribution`; nesse caso, o coordenador chama o agente fixo por `wsl.exe -d <distribution> -u root -- /bin/bash ...`, usando o daemon Docker do WSL sem conceder associação ao grupo Docker à conta SSH nem habilitar um servidor SSH no WSL.

O agente remoto oferece `preflight`, `profile`, `start`, `replace`, `agent-start`,
`agent-stop`, `status` e `stop`. `profile` não lê credenciais. `start` e
`replace` aceitam somente um ID Docker completo `sha256`; o seletor
`--image-role` resolve `native` ou `observability` para o ID imutável por nó no
inventário local. Os IDs podem diferir entre mecanismos Docker, desde que a
configuração e as camadas da imagem sejam iguais. Antes de `replace`, o operador
confirma que não há lease Flower ativo; o agente para e remove somente o
node-agent e o SuperNode configurados e inicia o SuperNode com a imagem
selecionada. Não toca em ServerApps. `agent-start` exige run ID, condição,
cenário e repetição explícitos; o ID Flower do nó permanece na configuração
local protegida. O agente compartilha o namespace de rede do SuperNode e não
monta o socket Docker.

`create_manifest.py` valida preflight e imagem ativa dos três SuperNodes,
captura o FAB pelo hash integral e resolve a imagem do ServerApp configurada
no backend para um ID Docker antes do run. `run_pilot.py` coordena uma
execução serial: copia apenas manifest e script para `platform-backend`, onde
`platform_run.cjs` cria uma sessão administrativa local de curta duração e
chama a API de treinamento. O backend mantém as credenciais e verifica o ID
real do container ServerApp antes de iniciar Flower. Após estado terminal,
`archive_run.py` confere o substatus Flower, preserva eventos brutos e
persistidos, métricas e cinco logs Docker com índice SHA-256, sem descartar
lacunas de entrega. O script não troca imagens nem tenta novamente uma
execução parcial; falhas deixam os artefatos e containers disponíveis para
diagnóstico.

O arquivamento mantém o substatus Flower original: `FAILED` na plataforma
corresponde a `failed` ou `stopped`, pois uma parada externa também é
reconciliada como falha. Isso permite preservar a evidência terminal, não
aprovar a execução. A validação exige `completed` e todas as rodadas nas
quatro condições, inclusive no cenário de falha controlada de um cliente.

O lançamento do estudo serial consulta os containers ativos e bloqueia se
encontrar outro `serverapp-<id curto>`, mesmo quando seu run na plataforma
está terminal. Um SuperExec órfão continua disponível para disputar tarefas
novas; o estado `FAILED` de seu run anterior não comprova que esteja ocioso.
O bloqueio ocorre antes da sessão administrativa e da criação do treinamento.
O coordenador não encerra automaticamente executores de outro trabalho.

As consultas de estado do coordenador SQL verificam primeiro se existe uma
tarefa ativa com token expirado. Sem tarefa expirada, permanecem somente
leitura: não disputam o escritor SQLite durante polling de tarefas e runs.
Quando há expiração, preservam os mesmos predicados e transições de
`STARTING`/`RUNNING`, sem alterar prazos, heartbeats ou timeouts de produção.
Uma mudança desse coordenador exige calibração isolada e novo freeze;
não substitui a versão de um lote em execução.
O freeze inclui o ID imutável da imagem e o SHA-256 da fonte SQL do SuperLink.
`run_main.py` reconfere ambos antes e depois de cada célula; pin ausente,
falha de inspeção ou divergência bloqueia agendamento ou validação,
conforme RF-EXP-08.

O SQLite do SuperLink fica em `/data/state.db`, no volume Docker
`superlink_state`; recriar o container não deve recriar o registro de runs
ou de chaves dos nós. Antes de uma implantação, uma cópia consistente pela
API de backup SQLite preserva o estado existente. A verificação de recuperação
compara os IDs exatos, como strings decimais de 64 bits, após a recriação.
O gerenciador local de federações continua em memória: depois de reiniciar
o coordenador, as associações de projeto são reaplicadas pela Control API aos
IDs persistidos, sem registrar novas chaves ou substituir certificados.

Reativação com novos IDs também migra `NODE_AGENT_NODE_ID` nas configurações
remotas; trocar somente o registro central não atualiza a identidade da coleta.
O launcher compara os três IDs do manifesto com os registros `READY` antes
de emitir sessão ou criar treinamento. A validação compara cada fluxo com
o ID declarado de seu nó e os participantes dos eventos/métricas com o
conjunto declarado. Eventos de cliente instrumentado sem ID, rodada válida
ou fase reconhecida são inválidos; não desaparecem por filtragem,
conforme RF-EXP-09.

### Coordenador local no laboratório

A implantação aprovada para o próximo lote coloca em `lab-p0` backend,
SuperLink, PostgreSQL, auth/rest/storage/Kong, OTel e Prometheus, junto ao
scheduler e aos dois supervisores. O guard foi instalado e validado com tráfego
LAN antes da cópia fria do estado. Os writers de origem permanecem parados;
as calibrações nativa e de falha controlada passaram no laboratório.

`docker-compose.lab.yml`, no repositório agregador, substitui as publicações
herdadas: somente Fleet 9092, HTTPS 8443 e HTTP-OTLP 4318 usam o endereço LAN
selecionado. Exec/Runtime 9091, Control 9093, backend e banco permanecem
internos. A política de firewall precisa restringir também o encaminhamento
Docker às origens verificadas; bind de endereço não é controle de origem.
O snapshot privilegiado confirmou `DOCKER-USER` vazio e encaminhamento Docker
antes das chains UFW. `docker/network/install-lab-v14-ingress.py` prepara uma
tabela nftables própria, com guard em prerouting na prioridade -110, antes
do DNAT. Para o IP LAN de p0 e somente TCP 9092/8443/4318, aceita os dois
IPs Windows verificados pela interface LAN; descarta outras origens.
Não altera as tabelas Docker, UFW ou Tailscale, nem libera uma sub-rede.
O instalador exige sudo, confere o endereço atual, recusa colisões não
pertencentes ao deployment e instala configuração/unit root-owned.
Somente a chain própria é substituída numa transação; a unit persiste antes
do Docker no boot. A instalação confirmou a preservação das demais políticas;
os dois Windows alcançaram as três portas e uma origem Docker não autorizada
foi bloqueada nas três, conforme `ingress-transport-proof.json`. A prova TCP
de preparação não substitui a calibração TLS dos serviços reais.
Os volumes persistentes são externos e obrigatórios, evitando inicialização
silenciosa de bancos vazios. Os nove serviços usam imagens locais seladas,
sem build nem pull; o backend instala offline com lockfile congelado.
O bootstrap de `pnpm@10.19.0` é preservado do runtime existente numa camada
backend selada, sem downloads; sua imagem-base também permanece disponível.
A `.venv` original usada por `flower:proto` é copiada por checksum e montada
no mesmo caminho do backend original. Copiar apenas `node_modules` não
garante startup offline: o gerenciador e o gerador protobuf também são
dependências efetivas.
O override também desliga o restart automático herdado do SuperLink;
o corte explícito deve verificar o guard antes de publicar os serviços.

O corte preserva PostgreSQL, SQLite Flower, storage, Prometheus e o cache de
aplicações por cópia fria verificada. O storage exige os atributos estendidos
`user.*`: a cópia dos bytes sem esses atributos não permite baixar o FAB.
Origem e destino tiveram oito arquivos, 16 atributos e o mesmo digest de
metadados; o download pelo SDK preservou o SHA-256 do FAB original.
Os ambientes `runtime-envs` antigos ficam intactos no volume de origem, mas
não são migrados: imagens seladas desabilitam o instalador que os utiliza.

As chaves permanecem sem leitura para `other`. No destino, ACLs dão leitura
de `server.key` somente aos UIDs SuperLink 49999 e OTel 10001, além do dono;
`node-https.key` autoriza somente o UID Kong 1001, além do dono.
A chave da CA não recebe essas ACLs. Containers mantêm seus usuários originais.
Subprocessos locais do piloto usam `sys.executable`, sem exigir alias `python`.

`kong.lab.yml` publica via HTTPS apenas POST nos caminhos exatos
`/v1/nodes/activate` e `/v1/nodes/rotate`. Rotas Supabase permanecem HTTP
interno; a administração Kong fica desativada. A raiz existente e a chave do
serviço são preservadas; o certificado do serviço inclui a LAN e Kong recebe
uma chave distinta com certificado serverAuth. Somente o backend monta
`ca.key`. O helper dos nós exige `ca.crt` preexistente e verificação de
certificado/hostname antes de enviar credenciais HTTPS; não existe `-k`,
aprendizado de confiança ou fallback HTTP externo.
O cliente de p0 deve usar a rede Docker privada da unidade: Fleet por
`superlink:9092`, HTTPS por `supabase-kong:8443` e OTLP por
`otel-collector:4318`. O certificado HTTPS inclui esse DNS interno e o IP LAN.
Os dois hosts Windows usam a LAN autenticada; o acesso obrigatório de p0 não
depende de hairpin de portas públicas nem de liberar uma sub-rede Docker.

Manifestos schema 2 declaram `[deployment]` com nó coordenador, os nove
serviços e `host_resource_attribution = "coordinator_plus_client"`.
`coordinator_resources.py` coleta adicionalmente os containers locais e o
ServerApp associado ao treinamento, com IDs, timestamps e vínculo Flower.
O artefato suplementar tem selo SHA-256, limite de 1200 amostras e janela
real de treinamento validada; não substitui nenhum dos cinco fluxos físicos/VM.
A ausência de ServerApp antes do lançamento é estado de ciclo de vida, não
medição zero. Ausência durante treinamento, identidade divergente, múltiplos
executores, lacunas ou selo inválido impedem aceitação.

O total físico de `lab-p0` é coordenador mais cliente. Não se subtraem
contadores Docker para inventar um cliente isolado. Manifestos schema 1 e
lotes anteriores conservam seu contrato original, sem migração retroativa.
Antes e depois de cada célula desse deployment, `run_main.py` confere os IDs
efetivos dos nove serviços, os onze arquivos de configuração/ambiente/helper
listados em `_DEPLOYMENT_FILES` e os três certificados públicos de
`_DEPLOYMENT_CERTIFICATES`. Os mapas completos são obrigatórios na proveniência;
pin ausente ou alterado bloqueia o lote, sem arquivar chaves privadas no freeze.
Também exige a unit de ingresso ativa; ausência bloqueia o lote antes de
criar treinamento. O instalador de ingresso faz parte do mapa congelado.

O observador distingue treinamento de exportação terminal. O suplemento
coordenador fecha antes dos cinco fluxos físicos/VM; seu último sample pode
estar `training_active=false` enquanto esses fluxos ainda são exportados.
Um selo completo e válido entrega essa fase ao supervisor de arquivos,
sem aprovar a célula antecipadamente. Sem selo, a pendência terminal tem
prazo de 15 s; adulteração e retomada após a transição são falhas.
O contrato de cobertura da janela medida permanece inalterado.

`evidence_mirror.py` roda separadamente no PC e somente lê células fechadas
via SSH autenticado. Copia métricas, eventos, logs e JSONL bruto para staging
privado, confere tamanhos/SHA-256 e o digest selado, e promove cada célula
atomicamente. Tentativas inválidas continuam inválidas e diretórios ativos
ficam excluídos. Uma cópia existente diferente é recusada, nunca sobrescrita;
uma desconexão preserva cópias e sinaliza pendência para o próximo ciclo.
Sincronização não chama treinamento nem participa da validade do lote.
`bounded_command.py` limita saída e prazo durante leitura; SCP tem também
limite nativo de tamanho de arquivo antes da verificação final.
O timer systemd de usuário no PC executa o espelhamento em unidades oneshot,
com intervalo contado após o término e saída 2 tratada como pendência
aceita, não como falha de treinamento. A unidade aponta ao namespace
exclusivo do lote de destino; uma reserva vazia não implica lote iniciado.

### Coleta de recursos do ambiente

`resource_sampler.py` possui a coleta Linux/WSL; `resource_sampler.ps1` possui
a coleta do Windows físico. Os coletores locais destacados gravam JSONL
privado a cada 5 s; `resource_telemetry.py` controla e recupera os cinco fluxos
por chamadas SSH limitadas. A desconexão do transporte não substitui o processo
coletor. A remoção dos arquivos remotos exige confirmação de parada e SHA-256
idêntico ao arquivo local fechado.

A reconciliação de estado relê o selo após constatar que a encarnação
registrada desapareceu. Linux/WSL preserva o terminal mais recente somente
se experimento, nó, escopo, PID e identidade de início coincidem; Windows
também confere PID e identidade após `Read-StatusRecord` validar o contexto.
Isso evita reportar ou sobrescrever `stop_requested` como `exited` quando
o processo termina durante a consulta. O coordenador mantém a exigência
de parada cooperativa e exportação íntegra, conforme RF-EXP-06.

Para disco físico Windows, o JSONL conserva o percentual WMI antes da
normalização em `disk_idle_percent_raw`. A ocupação segue o limite percentual
padrão do [Windows PDH](https://learn.microsoft.com/en-us/windows/win32/api/pdh/nf-pdh-pdhgetformattedcountervalue):
`1 - min(100, disk_idle_percent_raw) / 100`. O coordenador verifica ambos os
campos e sua consistência. Percentuais ausentes, negativos ou não finitos e
falhas de consulta permanecem erros; não viram ocupação zero. As fontes e os
hashes deste contrato são congelados por lote, conforme RF-EXP-02.

As falhas Docker Linux/WSL preservam `container_stats_diagnostics` no mesmo
JSONL, sem chamadas adicionais. O diagnóstico contém categorias fixas,
status de saída, hashes/tamanhos das saídas e até dois registros dos
contêineres configurados. Somente CPU, memória, rede e bloco com sintaxe
numérica/unidades ou `--` e comprimento limitado são copiados; texto livre,
nomes e outros metadados não são publicados. A evidência não relaxa a
rejeição de amostras inválidas, conforme RF-EXP-03.

As quantidades de bytes do Docker aceitam números decimais e expoentes,
preservando o multiplicador SI/IEC e a precisão da saída. O formatador de
rede/bloco usa três algarismos significativos e pode emitir `1e+03MB`;
isso corresponde a 1 000 000 000 bytes, não a uma amostra ausente.
Sintaxe inválida ou conversão não finita continua `read_error`, conforme
RF-EXP-04. A mudança exige um novo freeze, sem alterar a consulta Docker.

Cada processo `docker stats` tem limite local de 5 s, conforme RF-EXP-05.
O alvo do coletor continua 5 s; timestamps e duração reais não são ajustados
para esconder atraso. Timeout continua `read_error` e não aciona nova consulta.
A alternativa já existente após saída não zero permanece limitada a uma
consulta do SuperNode. Aumento do limite não repara amostras antigas nem
garante que toda resposta Docker será obtida; lacunas acima de 15 s são fatais.

No painel, os gráficos de recursos são por exportador, não por processo do
worker. Escopos físicos, de VM e de contêiner medem a mesma máquina de forma
distinta e não se somam; com o coordenador em `lab-p0`, o trabalho do
coordenador aparece dentro dos escopos compartilhados daquele host. O texto
da seção declara essa atribuição, e o selo do lote segue como referência
para interpretar cada fluxo.


## Dados e segurança

O inventário contém apenas endereço de conexão, usuário SSH, diretório do checkout, rótulo técnico, caminho do arquivo de ambiente remoto e, opcionalmente, o nome da distribuição WSL. Ele é ignorado pelo Git. PSKs ficam somente nos arquivos locais de ambiente, protegidos com modo `0600`; nunca aparecem no inventário, em argumentos SSH, logs ou manifests. O fragmento de perfil não contém hostname, endereço IP, usuário ou credenciais.

A identidade do nó é ativada uma vez por PSK. O certificado do cliente, a chave
privada e a CA raiz ficam no mesmo volume Docker montado em `/app/certs`; o
bootstrap só repete a ativação quando falta o certificado do cliente ou a CA
persistente. Assim, recriar o container não tenta reativar um PSK consumido ou
uma identidade retirada da plataforma.

O helper de renovação grava a CA retornada em `$CERTS_DIR/ca.crt`, no mesmo
volume persistente do certificado renovado. A rotação assinada não cria
identidade nem substitui a chave. Uma renovação bem-sucedida não comprova
reconexão: o processo precisa recarregar o certificado e o Control API do
Flower precisa confirmar o worker online antes da próxima calibração.

## Implantação e falhas

Cada nó é preparado individualmente com checkout, Docker, imagens fixadas por IDs `sha256` locais e arquivo de ambiente local protegido. Para cada papel (`native`, `observability`), as camadas e a configuração efetiva precisam coincidir entre os nós; o ID pode variar por diferenças de metadata do mecanismo Docker. Antes de qualquer `replace`, a coordenação verifica que não existe lease Flower ativo; o agente não tenta inferir esse estado. No modo WSL, os containers SuperNode e node-agent de longa duração mantêm a distribuição ativa após os comandos SSH curtos. O coordenador pode operar nós em paralelo; uma falha em um nó é relatada sem interromper tentativas nos demais.

As imagens dos SuperNodes nativo e instrumentado instalam PyTorch (`2.11.0`,
`torchvision 0.26.0`) pelo backend selecionado por `TORCH_BACKEND`. Para as
máquinas NVIDIA, o preflight dos pilotos exige build com `cu128` e verificação
de `torch.cuda.is_available()` com `--gpus all`; validar somente o runtime do
container não comprova que o PyTorch possa usar a GPU.

O estudo selado usa preparação de dependências fora da janela de treinamento
(RF-EXP-07). O FAB fixa `torch==2.11.0` e `torchvision==0.26.0`; as imagens
incluem também `flwr-datasets` e os módulos OpenTelemetry de `bake-deps.txt`.
`Dockerfile.prepared` completa uma imagem-base congelada sem substituir seu
interpretador ou código Flower. `TORCH_BACKEND=cu128` mantém e verifica CUDA 12.8;
`TORCH_BACKEND=cpu` instala os wheels CPU exatos pelo índice oficial PyTorch.
O backend corresponde ao acesso efetivo do worker, não apenas à GPU física do
host: um perfil sem GPU exposta usa a variante CPU desde a preparação, não um
fallback durante treinamento. A imagem nativa mantém o upstream `flwr==1.35.0`;
a instrumentada continua um artefato separado.

O label da imagem `mentishub.runtime-dependency-installation` controla o opt-in
do SuperNode e do SuperExec ServerApp. `false` omite
`--allow-runtime-dependency-installation`; `true` e label ausente preservam o
instalador de FABs genéricos. Label inválido ou falha de inspeção bloqueia a
inicialização. Manifestos e lançamentos do estudo exigem `false` em todos os
workers, evidência completa de imports/versões e conferência do comando real.
Não há fallback para instalação, CPU ou tolerância maior de comunicação.

A sonda offline do ServerApp não usa rede, limita stdout a 2048 bytes enquanto
lê e espera no máximo 30 s; seu container exclusivo é removido explicitamente.
Nos SuperNodes, a sonda verifica o interpretador em execução e, para cu128,
disponibilidade real de CUDA. Uma nova preparação exige novo freeze e calibração
nativa completa antes de qualquer coleta; não reclassifica lotes anteriores.

O agente não inicia treinamento na plataforma: essa operação continua separada. Depois que a execução existe, `agent-start` recebe o run ID Flower, condição, cenário e repetição para etiquetar as métricas; a ferramenta não aceita nem persiste credencial de API para iniciar treinamento.
