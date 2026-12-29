# Documento de Especificação de Requisitos

# 1. Introdução

## 1.1 Objetivo

## 1.2 Escopo

# 2. Requisitos Funcionais

## RF-EXP-01 — Coordenação de nós experimentais

O sistema deve permitir que uma máquina coordenadora execute as ações `preflight`, `profile`, `start`, `status` e `stop` em SuperNodes configurados individualmente, por SSH autenticado por chave. As credenciais do SuperNode devem permanecer no nó remoto.

## RF-EXP-02 — Ocupação de disco físico no Windows

A coleta deve preservar em `disk_idle_percent_raw` o menor percentual de
ociosidade informado pelo WMI entre os discos físicos, sem incluir `_Total`.
`disk_busy_ratio` deve ser `1 - min(100, disk_idle_percent_raw) / 100`, conforme
a normalização percentual padrão do Windows PDH. Um percentual informado
acima de 100 não deve, por si só, interromper a coleta.

Disco ausente, falha de consulta e percentual nulo, negativo ou não finito
devem continuar registrados como `disk_unavailable`, com ocupação nula,
sem substituição por zero. O coordenador deve rejeitar essas amostras e
ocupações incompatíveis com o percentual bruto. Uma mudança deste método
exige um lote com fontes novamente congeladas, sem misturar lotes anteriores.

## RF-EXP-03 — Evidência de falhas de coleta de contêineres

Quando uma consulta ou leitura de estatísticas Docker falhar, o JSONL
Linux/WSL deve preservar `container_stats_diagnostics`: categoria da falha,
status de saída quando disponível, hashes e tamanhos das saídas nativas e
somente campos de estatísticas permitidos dos contêineres configurados.
O diagnóstico deve limitar a extração a duas linhas de até 4096 bytes e
valores numéricos/unidades ou `--` de até 64 caracteres por campo.
Texto arbitrário de erros e metadados não deve ser copiado ao diagnóstico.

Essa evidência não deve acrescentar consultas, alterar a cadência ou
converter uma falha em medição válida. Amostras ausentes ou inválidas devem
continuar bloqueando a validação da execução.

## RF-EXP-04 — Quantidades Docker em notação científica

A coleta Linux/WSL deve aceitar quantidades de bytes decimais ou em notação
científica emitidas pelo formatador Docker, preservando a escala SI/IEC da
unidade informada. `1e+03MB / 23.6MB` deve resultar em 1 000 000 000 bytes
recebidos e 23 600 000 bytes enviados, sem inferir precisão além da saída.
Sintaxe malformada, quantidades negativas e resultados não finitos devem
continuar erros de coleta. A correção não deve alterar consultas, cadência,
imputar valores ou misturar execuções com fontes congeladas diferentes.

## RF-EXP-05 — Limite local da consulta Docker

Cada processo local `docker stats` deve ter limite de 5 s, mantendo a
cadência-alvo de coleta de 5 s e registrando duração e timestamps reais.
Uma leitura válida que termine dentro desse limite não deve ser descartada
pelo antigo limite de 3 s. Excesso de tempo deve continuar registrado como
`subprocess_timeout` e invalidar a amostra; não reutilizar valores anteriores
nem repetir consultas por timeout. A alternativa já existente para saída
não zero não é alterada. Lacunas acima de 15 s continuam bloqueando a validação.

## RF-EXP-06 — Preservação do selo terminal do coletor

Se a consulta da identidade do processo terminar depois que o coletor gravou
seu selo terminal, `Status` deve reler o registro e preservar estado, motivo,
contagem, tamanho e SHA-256 do mesmo experimento, nó, escopo e encarnação.
Um registro terminal mais recente não pode ser substituído por `exited`
devido a uma leitura anterior de `running`. Registro ausente, identidade
diferente, erro ou término sem `stop_requested` não prova parada cooperativa
e deve continuar bloqueando a validação. A correção não altera medições,
cadência, limites de processo, transporte ou critérios de validade.

## RF-EXP-07 — Preparação selada de dependências

A preparação do estudo deve instalar todas as dependências do FAB antes de
criar solicitações de treinamento, em imagens imutáveis por backend e papel.
O FAB deve fixar PyTorch 2.11.0 e torchvision 0.26.0; a imagem deve preservar
CPU ou CUDA 12.8 e o Flower nativo upstream 1.35.0. Preparação é custo separado
da janela medida, com a mesma política nas condições C0–C3.

O label `mentishub.runtime-dependency-installation=false` deve omitir o opt-in
do instalador em SuperNodes e ServerApps. Uso genérico conserva instalação
habilitada para `true` ou label ausente; label inválido e falha de inspeção
devem bloquear inicialização. O estudo deve rejeitar políticas habilitadas,
divergentes, evidência incompleta de dependências ou GPU requerida indisponível
antes de iniciar treinamento, e reconferir imagem/comando efetivos.

A sonda deve registrar somente versões técnicas permitidas, limitar saída
durante a leitura a 2048 bytes, aplicar prazo de 30 s e remover seu container
temporário próprio. Falha não deve instalar pacotes, trocar backend ou relaxar
participação, heartbeat, TTL ou validade dos recursos. Novo freeze só admite
coleta após calibração nativa independente de dez rodadas com os três clientes
e os cinco fluxos de recursos íntegros; lotes anteriores permanecem separados.

## RF-EXP-08 — Freeze do coordenador de treinamento

Antes e depois de cada execução do estudo, o coordenador deve comparar o ID
imutável da imagem do SuperLink e o SHA-256 de sua fonte SQL com a proveniência
congelada. Pin ausente, divergência ou falha de inspeção deve bloquear a
execução ou sua validação. Uma correção do SuperLink exige calibração isolada
e outro lote completo; não autoriza substituir runtime em um lote congelado.
No lote com deployment explícito, deve também reconferir os IDs efetivos dos
nove serviços e os SHA-256 dos onze arquivos de configuração: Compose base,
override dev/lab, Compose da plataforma, Kong, OTel, Prometheus, os dois
ambientes protegidos, o helper HTTPS e o instalador de ingresso, além dos três certificados públicos
(raiz, serviço e HTTPS). Ausência ou alteração de qualquer pin deve impedir
avanço, sem fallback para configuração de desenvolvimento. Chaves privadas
não devem ser incluídas nos artefatos de freeze.
O deployment do laboratório deve recusar lançamento sem a unit de ingresso
ativa. O guard deve restringir as três portas LAN aos dois hosts Windows
verificados antes do DNAT, preservando as políticas alheias do host.

## RF-EXP-09 — Correlação das identidades dos participantes

O manifesto deve conter três IDs Flower distintos, como strings decimais
canônicas de inteiros positivos de 64 bits. Antes de autenticar e criar um
treinamento, o launcher deve exigir igualdade com os três registros `READY`
do projeto. A validação deve exigir o ID declarado de cada nó em seus
fluxos de recursos e o mesmo conjunto de participantes nos eventos de
cliente e métricas disponíveis. Nas condições instrumentadas, eventos de
cliente sem ID esperado, rodada entre 1 e o total planejado ou fase
`fit`/`evaluate` devem invalidar a execução, não ser ignorados.

## RF-EXP-10 — Atribuição e evidência do coordenador compartilhado

O novo lote com coordenador em `lab-p0` deve declarar deployment no manifesto
schema 2, incluindo os nove serviços e atribuição `coordinator_plus_client`.
O total físico desse nó deve permanecer observado, sem subtração de métricas
de containers para estimar cliente isolado. Os cinco fluxos existentes continuam
obrigatórios; o fluxo suplementar de containers do coordenador não é outra
máquina física.

A coleta suplementar deve começar antes do lançamento, comprovar ausência
inicial de ServerApp e associar seu container ao run da plataforma e Flower.
Durante treinamento, deve medir todos os serviços e o único ServerApp, com
contadores finitos, identidade estável, sequência/timestamps válidos, intervalo
alvo de 5 s, prazo de consulta de 5 s e no máximo 1200 amostras. Exportação sem
selo íntegro, menos de duas amostras em treinamento, gaps acima de 15 s,
serviço ausente ou executor conflitante devem invalidar a execução.

## RF-EXP-11 — Cópia independente de evidências no PC

O PC deve receber métricas, recursos brutos, eventos e logs das execuções
fechadas por leitura SSH autenticada, sem depender da disponibilidade do PC
para executar, arquivar ou validar no laboratório. Cópias devem reproduzir
tamanho e SHA-256 de todos os membros e, para células válidas, o digest
registrado em `main-validation.json`.

A promoção local deve ser completa por célula; diretórios ativos ficam
excluídos e tentativas inválidas mantêm sua classificação. Desconexões devem
preservar os dados locais e permitir retomar somente sincronização. A cópia
não deve chamar treinamento, modificar a origem, apagar evidências nem
sobrescrever um destino divergente.

# 3. Requisitos Não Funcionais

## RNF-EXP-01 — Segurança e rastreabilidade

O coordenador deve usar verificação estrita de host SSH e um inventário não versionado. Perfis técnicos de máquinas não podem conter hostname, endereço IP, usuário ou credenciais.

## RNF-EXP-02 — Persistência do estado Flower

O banco `/data/state.db` deve permanecer em volume Docker persistente. Uma
cópia consistente SQLite deve preceder a recriação do coordenador; os IDs de
nós devem permanecer idênticos depois dela, sem perda por conversão para
números JavaScript. O gerenciador local de federações permanece em memória;
suas associações devem ser reaplicadas aos IDs existentes pela Control API
depois do reinício, antes de novos treinamentos.

# 4. Glossário

# 5. Referências
