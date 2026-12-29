# FL App

Aplicações federadas distribuídas como FABs pelo Flower e executadas por SuperNodes em máquinas configuradas individualmente. O repositório também contém ferramentas de preparação experimental que não armazenam credenciais.

## Stack

- Python 3.10–3.14
- Flower 1.x
- PyTorch e CIFAR-10
- OpenTelemetry Metrics por OTLP/HTTP
- Docker para SuperNodes
- SSH por chave para coordenação experimental opcional

## Fonte de requisitos

- [SRS](./srs-document.md)
- [Arquitetura](./architecture.md)
- Protocolo aprovado do TCC em `../../TCC/docs/protocolo-experimental.md` no ambiente de pesquisa.
