# Injetores de falha

Escolha o injetor pelo **tipo** de falha. Rede → Toxiproxy; semântica HTTP → WireMock; dentro da app → Chaos Monkey; processo/contêiner → Docker; duplicata e ordem de mensagem → publicar de propósito; concorrência e duplicidade de request → a própria carga do `chaos.py`.

| Falha | Injetor | Tipo no cenário (`faults[].type`) |
|---|---|---|
| Latência, timeout, reset, banda, resposta cortada em qualquer TCP (HTTP, Postgres, Redis, Kafka) | Toxiproxy | `toxic` |
| Dependência fora do ar (conexão recusada) | Toxiproxy (proxy desabilitado) | `proxy-down` |
| 500 intermitente, 429 + `Retry-After`, JSON truncado, contrato alterado | WireMock | `wiremock` |
| Latência/exceção dentro de `@Service`/`@Repository`, kill da app, pressão de memória | Chaos Monkey for Spring Boot | `chaos-monkey` |
| Instância morta, pausada (GC longo/freeze), SIGTERM durante carga, limite de memória/CPU | Docker | `docker` |
| Mensagem duplicada, fora de ordem, envenenada | kcat ou `kafka-console-producer` no contêiner | `kafka-publish` |
| Request duplicado, duplo clique, concorrência no mesmo recurso | carga do `chaos.py` | `load.idempotency_key`, `load.concurrency` |
| Qualquer outra coisa (lock no banco, `pg_sleep`, mudar config) | comando shell com desfazer | `command` |

## 1. Toxiproxy

Proxy TCP que fica entre o serviço e a dependência. O serviço passa a apontar para o proxy (profile `chaos`), e os "toxics" degradam a conexão.

```
app ──► toxiproxy:8666 (proxy "frete") ──► wiremock:8080
app ──► toxiproxy:15432 (proxy "postgres") ──► postgres:5432
```

| Toxic | Atributos | Simula |
|---|---|---|
| `latency` | `latency` (ms), `jitter` | dependência lenta |
| `timeout` | `timeout` (ms; 0 = nunca responde) | blackhole: conexão aberta, nada volta |
| `reset_peer` | `timeout` (ms) | conexão resetada (RST) |
| `bandwidth` | `rate` (KB/s) | rede saturada |
| `slicer` | `average_size`, `size_variation`, `delay` | pacotes picados |
| `limit_data` | `bytes` | resposta cortada no meio |
| `slow_close` | `delay` | fechamento lento |

Cada toxic tem `stream` (`downstream` = resposta, padrão; `upstream` = requisição) e `toxicity` (0–1, fração das conexões afetadas — use < 1 para falha intermitente).

API HTTP (porta 8474): `GET /proxies`, `POST /proxies` (`{name, listen, upstream, enabled}`), `POST /proxies/{p}` (`{enabled:false}` derruba), `POST /proxies/{p}/toxics`, `DELETE /proxies/{p}/toxics/{t}`, `POST /reset` (remove todos os toxics e reabilita os proxies). O `chaos.py toxic …` encapsula isso.

**Postgres/Redis/Kafka atrás do Toxiproxy:** funciona para Postgres e Redis direto. Kafka anuncia o endereço dos brokers nos metadados: configure `KAFKA_ADVERTISED_LISTENERS` com o endereço do proxy, ou use Toxiproxy só para Postgres/HTTP e injete falha de Kafka com `docker pause/stop` do broker.

## 2. WireMock

Mock HTTP da dependência externa. Stubs em `wiremock/mappings/*.json` (ver `templates/wiremock/mappings/`), ou criados em tempo de execução via `POST /__admin/mappings` (o `chaos.py` cria e apaga pelo `id`).

- **Falha intermitente**: cenários com estado (`scenarioName`, `requiredScenarioState`, `newScenarioState`) alternando 500/200, ou `"fault": "CONNECTION_RESET_BY_PEER" | "EMPTY_RESPONSE" | "MALFORMED_RESPONSE_CHUNK" | "RANDOM_DATA_THEN_CLOSE"`.
- **Lento**: `"fixedDelayMilliseconds"` ou `"delayDistribution": {"type": "lognormal", "median": 800, "sigma": 0.4}` (cauda longa realista).
- **429**: `"status": 429, "headers": {"Retry-After": "2"}`.
- **Contrato mudou**: campo renomeado, campo novo, enum desconhecido — testa *tolerant reader*.

## 3. Chaos Monkey for Spring Boot

Biblioteca `de.codecentric:chaos-monkey-spring-boot` (confira a versão compatível com o Spring Boot do projeto). Ativa **só** no profile `chaos` (`templates/application-chaos.yaml`).

- Watchers: `controller`, `rest-controller`, `service`, `repository`, `component`, `rest-template`, `web-client`, ou `beans` específicos.
- Assaults: `latency-active` (+ `latency-range-start/end`), `exceptions-active` (+ tipo da exceção), `kill-application-active`, `memory-active`, `cpu-active`; `level` = 1 a cada N chamadas.
- Controle via Actuator (`/actuator/chaosmonkey`, `/enable`, `/disable`, `/assaults`). O `chaos.py` habilita e configura no início e desabilita no `finally`.
- Útil quando a falha é *dentro* do serviço (repositório lento, exceção inesperada num service) e não na rede.

## 4. Docker

| Ação (`action`) | Simula | Desfazer automático |
|---|---|---|
| `stop` | dependência/instância fora (shutdown limpo) | `start` |
| `kill` (+ `signal`, padrão `KILL`) | crash, OOM kill | `start` |
| `signal` com `TERM` | deploy/rolling restart — testa graceful shutdown | `start` se parou |
| `pause` | freeze (GC longo, VM congelada): conexões abertas, nada responde | `unpause` |
| `restart` | reinício durante carga | — |
| `limit` (`memory`, `cpus`) | pressão de recurso | restaura `restore_memory`/`restore_cpus` se informado |

Use `when: during` + `delay_s` para matar/pausar **no meio** da carga (é aí que aparecem requisições perdidas e mensagens reprocessadas).

## 5. Mensageria (Kafka)

Sem dependência Python para Kafka: o `chaos.py` monta o comando.
- `via: kcat` → `kcat -b <broker> -t <topic> -K: -P` (instale `kcat`).
- `via: docker:<contêiner>` → `docker exec -i <contêiner> kafka-console-producer --bootstrap-server <broker> --topic <topic> --property parse.key=true --property key.separator=:`.
  Na imagem `apache/kafka` o binário é `/opt/kafka/bin/kafka-console-producer.sh`: informe `producer_cmd: /opt/kafka/bin/kafka-console-producer.sh`.
- `repeat: N` publica cada mensagem N vezes (duplicata); `order: reverse` inverte a ordem (fora de ordem); uma mensagem com `value` inválido é a poison pill.
- **Reentrega real** (crash antes do commit): `docker kill` do consumer com `when: during`, depois `start`; a partição volta a entregar do último offset comitado.

## 6. Carga como injetor (duplicidade e concorrência)

- `load.idempotency_key: same` → todas as requisições com o mesmo `Idempotency-Key` (duplo clique, retry do cliente). `unique` → uma chave por requisição. `none` → sem header (mostra o problema quando o endpoint não é idempotente).
- `load.concurrency` alto no mesmo recurso (mesmo `path`/`body`) → lost update, oversell, check-then-act.
- `load.client_timeout_s` baixo + `load.retries` → o cliente desiste e refaz enquanto o servidor ainda processa (timeout com sucesso no servidor).

## 7. Testcontainers (teste de integração reproduzível)

Para o cenário virar teste no CI (L1): `ToxiproxyContainer`, `PostgreSQLContainer`, `KafkaContainer`, `GenericContainer("redis")`, WireMock (`WireMockContainer` do módulo `org.wiremock.integrations.testcontainers` ou `WireMockExtension` em processo). Modelo em `templates/FaultInjectionIT.java`. Confira as coordenadas atuais no Maven Central antes de adicionar.

## 8. Kubernetes (staging, L3+)

Fora do escopo de execução desta skill, mas o mapeamento ajuda a levar o cenário adiante:

| Falha | Chaos Mesh | LitmusChaos |
|---|---|---|
| Pod morto | `PodChaos` `pod-kill` | `pod-delete` |
| Latência/perda de rede | `NetworkChaos` `delay`/`loss` | `pod-network-latency`/`-loss` |
| Partição | `NetworkChaos` `partition` | `pod-network-partition` |
| CPU/memória | `StressChaos` | `pod-cpu-hog`/`pod-memory-hog` |
| Falha HTTP | `HTTPChaos` | `pod-http-status-code` |
| Relógio | `TimeChaos` | — |
| DNS | `DNSChaos` | `pod-dns-error` |

Mesmo método: hipótese, aborto, blast radius (`selector` + `mode: one`/`fixed-percent`), duração curta.
