# Audit de resiliência — <serviço/projeto>

> Gerado pela skill `resilience` (modo `audit`). Salvar em `resilience/audit.md`.
> Data: <AAAA-MM-DD> · Escopo: <repositório, módulos, configs analisadas> · Stack: <Spring Boot x.y, Resilience4j x.y, Spring Kafka x.y, …>
> Varredura: `python scripts/scan_risks.py <repo> --format markdown` — todo achado foi confirmado no código (heurística erra).

## Resumo

| Severidade | Achados |
|---|---:|
| crítico (perde/duplica dinheiro ou dado) | <n> |
| alto (cascata/indisponibilidade) | <n> |
| médio | <n> |
| baixo | <n> |

**Corrigir primeiro:**
1. <ID — achado — impacto no negócio>
2. <…>
3. <…>

**Não verificado:** <ex.: timeouts do gateway de API — fora do repo; comportamento real do fornecedor de frete sob 429>

## Inventário de pontos de falha

Todo ponto onde o serviço sai do processo ou depende de algo que pode falhar.

| ID | Domínio | Ponto de falha | Onde (arquivo:linha) | Cliente/lib |
|---|---|---|---|---|
| `P1` | HTTP | API de frete `POST /cotacoes` | `FreteClient.java:31` | RestClient |
| `P2` | Banco | Postgres (pedido, cobranca, estoque) | `application.yaml` | Hikari + JPA |
| `P3` | Mensageria | publica `pedido.eventos` | `PedidoService.java:58` | KafkaTemplate |
| `P4` | Mensageria | consome `pagamentos` | `PagamentoListener.java:22` | @KafkaListener |
| `P5` | Cache | Redis (catálogo) | `ProdutoService.java:40` | @Cacheable/Lettuce |
| `P6` | Ciclo de vida | shutdown, probes | `application.yaml`, `k8s/deployment.yaml` | Actuator |
| `P7` | Regras de negócio | `POST /pagamentos`, reserva de estoque | `PagamentoController.java:25` | — |

## Matriz ponto de falha × proteção

Legenda: ✅ presente e correto · ⚠️ presente com problema · ❌ ausente e necessário · — não se aplica

| Ponto | Timeout | Retry (idempotente, backoff+jitter, 1 camada) | Idempotência (key/inbox) | Circuit breaker | Bulkhead | Fallback aceitável | DLT | Outbox | `@Version`/update condicional | Probes (liveness ≠ readiness) |
|---|---|---|---|---|---|---|---|---|---|---|
| `P1` frete | ❌ RestClient sem read timeout | ⚠️ retry em todas as exceções | — | ❌ | ❌ | ❌ | — | — | — | — |
| `P2` banco | ⚠️ Hikari 30 s (default) | — | — | — | — | — | — | — | ❌ `Estoque` sem versão | ⚠️ db na liveness |
| `P3` publica evento | ❌ `max.block.ms` default | — | — | — | — | — | — | ❌ dual write | — | — |
| `P4` consome pagamentos | — | ⚠️ retry infinito | ❌ sem dedupe por eventId | — | — | — | ❌ | — | — | — |
| `P5` Redis | ❌ timeout 60 s | — | — | — | — | ✅ cai para o banco | — | — | — | — |
| `P6` ciclo de vida | — | — | — | — | — | — | — | — | — | ❌ sem `server.shutdown=graceful` |
| `P7` POST de efeito | — | — | ❌ sem Idempotency-Key | — | — | — | — | — | ❌ check-then-act | — |

## Fluxos com mais de um efeito externo

Um quadro por endpoint, listener ou job que chama dois ou mais sistemas (`RES-CONS-02`). Passo sem resposta na última coluna é achado.

| Fluxo (arquivo:linha) | Passo | Tipo (compensável / ponto sem volta / repetível / acessório) | Idempotente no destino? | Se falhar ou cair logo depois, quem conclui ou desfaz? |
|---|---|---|---|---|
| `CheckoutService.java:27` | 1. reservar estoque | compensável | ❌ | ninguém: reserva presa |
| | 2. cobrar | ponto sem volta | ✅ Idempotency-Key | ninguém: cobrado sem pedido |
| | 3. enviar e-mail | acessório | — | erro derruba a venda; mover para o outbox |

## Achados priorizados

Prioridade = impacto no negócio × probabilidade. Cada achado aponta a reference com o padrão e o erro comum ao aplicar.

### Crítico

| ID | Ponto | Achado (confirmado no código) | Impacto | Padrão | Reference |
|---|---|---|---|---|---|
| `R1` | `P7` | `existsByPedidoId` seguido de `save` em `PagamentoService.java:44`, sem unique | cobrança duplicada em duplo clique | idempotency key + unique(pedido_id) | `faults/business-rules.md` |

### Alto

| ID | Ponto | Achado | Impacto | Padrão | Reference |
|---|---|---|---|---|---|
| | | | | | |

### Médio

| ID | Ponto | Achado | Impacto | Padrão | Reference |
|---|---|---|---|---|---|
| | | | | | |

### Baixo

| ID | Ponto | Achado | Impacto | Padrão | Reference |
|---|---|---|---|---|---|
| | | | | | |

## Invariantes de negócio

O que precisa continuar verdadeiro sob falha; cada uma vira `invariants:` nos cenários.

| Invariante | Consulta | Ameaçada por |
|---|---|---|
| No máximo 1 cobrança por pedido | `select count(*) from cobranca where pedido_id = :id` = 1 | `R1`, retry do cliente |
| Estoque nunca negativo | `select min(quantidade) from estoque` ≥ 0 | read-modify-write sem versão |
| Saldo = soma dos lançamentos | `select abs(c.saldo - sum(l.valor)) …` = 0 | consumer sem dedupe |
| Todo pedido tem evento; nenhum evento sem pedido | órfãos no outbox = 0 | dual write |
| <…> | | |

## Orçamento de tempo

| Caminho | Timeout de quem chama | Cadeia (timeout × tentativas + backoff) | Cabe? |
|---|---|---|---|
| `POST /checkout` → frete | <2000 ms> | <2 × 800 + 150 = 1750 ms> | ✅ |
| <…> | | | |

## Top 3 experimentos propostos

| # | Cenário (`templates/scenarios/`) | Hipótese | Invariante | Valida o achado |
|---|---|---|---|---|
| 1 | `request-duplicado.yaml` | <20 POST com a mesma chave → 1 cobrança, só 200/201/409> | 1 cobrança por pedido | `R1` |
| 2 | `http-latencia.yaml` | <frete a 3 s → p99 < 2 s com frete estimado, erro < 1%> | nenhum pedido sem frete | `R2` |
| 3 | `dual-write-broker-fora.yaml` | <Kafka parado → POST ok e 0 órfãos depois de 30 s> | órfãos = 0 | `R3` |

## Próximos passos

- <rodar o experimento 1 (antes) → corrigir → rodar de novo (depois)>
- <alertas de CB aberto, DLT não vazia, lag (skill `observability`)>
- <decisões de negócio pendentes: qual fallback é aceitável para X>
