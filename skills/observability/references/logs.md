# Logs

Leia nos modos `instrument`, `audit` e `debug`. Objetivo: logs que dá para consultar, correlacionar com traces e pagar.

## Sumário
1. Formato estruturado
2. Níveis
3. O que logar e o que não logar
4. Wide event por requisição
5. Correlação
6. Como enviar
7. Exceções
8. PII e segredos
9. Volume e custo
10. Testar
11. Anti-patterns

## 1. Formato estruturado

- **JSON em produção**; formato legível (texto colorido) só em desenvolvimento, decidido por configuração.
- **Uma linha por evento.** Nada de log multilinha: cada linha extra vira um evento separado no backend, sem contexto.
- **Campos padrão:**

| Campo | Conteúdo |
|---|---|
| `timestamp` | RFC 3339 em UTC, com milissegundos ou mais |
| `severity` | nível (seção 2) |
| `body` / `msg` | mensagem **constante** |
| `trace_id`, `span_id` | injetados automaticamente (seção 5) |
| `event.name` | nome estável do evento quando útil (`payment.authorized`) |
| resource | `service.name`, `service.version`, `deployment.environment.name` (pelo pipeline ou pelo logger) |
| atributos | contexto do evento, com os nomes de `attributes.md` |

**Mensagem constante, variáveis em campos.** A mensagem é o que você agrupa e conta; se ela muda a cada evento, não dá para agrupar.

```
# ruim
log.error(f"user 42 failed to pay 99.90 with card ending 4242")

# bom
log.error("payment failed", user_id="42", amount=99.90, currency="BRL",
          payment_method="card", error_type="card_declined")
```

## 2. Níveis

| Nível | Significado | Quem age |
|---|---|---|
| `ERROR` | algo falhou e alguém precisa olhar (mas não necessariamente agora) | time dono, no dia útil — **o alerta que acorda vem de métricas**, não de log |
| `WARN` | degradação, recuperação, uso de fallback, configuração suspeita | revisado em investigação/tendência |
| `INFO` | ciclo de vida (início, config efetiva, desligamento), eventos de negócio relevantes, wide event por requisição | ninguém em tempo real |
| `DEBUG` | detalhe para desenvolvimento | **desligado em produção**; ligável em runtime por pouco tempo |

Equivalência com o `SeverityNumber` do OTel: DEBUG 5–8, INFO 9–12, WARN 13–16, ERROR 17–20, FATAL 21–24.

Permita trocar o nível em tempo de execução (variável de ambiente + reload, endpoint administrativo protegido, ou flag) para investigar sem redeploy — e volte depois.

## 3. O que logar e o que não logar

**Logar:**
- início do processo com a configuração efetiva (sem segredos) e versão;
- mudanças de estado (circuit breaker abriu, conexão restabelecida, líder eleito);
- falhas em chamadas outbound (uma vez, com o `error.type`);
- eventos de negócio relevantes que não cabem em métrica (pedido 123 mudou para "enviado");
- degradação e recuperação.

**Não logar:**
- sucesso dentro de loops quentes ("processado item 1/100000");
- health checks e readiness probes;
- payload completo de requisição/resposta;
- a mesma coisa em várias camadas (`errors.md`, seção 5);
- o que já é métrica ("requisição levou 120 ms" para cada requisição — isso é o histograma ou o wide event).

## 4. Wide event por requisição

Em vez de 10 logs soltos ao longo de uma requisição, monte **uma linha rica** no fim (canonical log line), acumulando contexto durante o processamento:

```json
{"timestamp":"2026-11-30T12:00:00.123Z","severity":"INFO","msg":"request completed",
 "trace_id":"4bf92f…","span_id":"00f067…",
 "http.request.method":"POST","http.route":"/checkout","http.response.status_code":200,
 "duration_ms":184,"user.id":"u_81","tenant.id":"t_9","tenant.tier":"pro",
 "checkout.cart.items_count":3,"checkout.payment.method":"pix","db.calls":4,"cache.hits":2,
 "feature_flag.new_pricing":"on","service.version":"1.42.0"}
```

- Nível `INFO`, mesmos nomes de campo que o span (`coverage.md`), para cruzar consultas.
- **Amostre os sucessos; mantenha 100% dos erros e das requisições lentas** (acima de um limite, ex.: o limite do SLO).
- Se o projeto já tem tracing completo e o backend permite consultar spans como eventos (Honeycomb, Tempo/TraceQL, Datadog), o span raiz bem atributado pode cumprir esse papel; nesse caso, não duplique.

## 5. Correlação

- `trace_id` e `span_id` entram em todo log emitido dentro de um span, **pelo log bridge/appender do OTel ou integração do logger**, nunca montados à mão (à mão, alguém esquece).
- Contexto da requisição (`user.id`, `tenant.id`) acompanha o processamento via o mecanismo da linguagem: MDC (Java), contextvars (Python), AsyncLocalStorage (Node), `context.Context` (Go), `Logger.metadata` (Elixir). Código em `languages/`.
- Use os mesmos nomes de atributos de `attributes.md` — `user.id` no log e `userId` no span impedem cruzar.

## 6. Como enviar

| Caminho | Como | Quando |
|---|---|---|
| **stdout + `filelog` do Collector** | app escreve JSON no stdout; o Collector (ou agente do cluster) lê os arquivos do container | **padrão em projeto novo**: o log sobrevive se o exporter ou a rede cair, e a app não depende do pipeline |
| **Log bridge OTLP** | o logger da app envia via SDK OTel direto ao Collector/backend | serverless, ou ambiente sem agente de coleta |
| **Agente do fornecedor** | Datadog Agent, Fluent Bit, Alloy… | quando o projeto já usa — mantenha |

Em projeto existente, mantenha o caminho atual. Com stdout, garanta que o JSON tenha `trace_id` (via integração do logger) e que o Collector faça o parse (`json_parser`) e mapeie severidade e timestamp.

## 7. Exceções

- Logue **uma vez, na borda** (`errors.md`, seção 5).
- Stack trace inteiro **num único campo** (`exception.stacktrace`), com `exception.type` e `exception.message` separados.
- `error.type` com o mesmo valor usado na métrica e no span.

## 8. PII e segredos

Telemetria é copiada para backends, exportações, tickets e prints. O que vazou não volta.

- **Nunca logar:** senhas, tokens, chaves de API, `Authorization`, cookies, número de cartão, CVV, CPF/documentos, conteúdo de mensagens privadas, dados de saúde.
- **Prefira allowlist a blocklist:** logue campos escolhidos explicitamente, em vez de serializar objetos inteiros e tentar remover o que é sensível — a blocklist sempre esquece um campo novo.
- **Redação na origem** (no logger/serializador) e o processor `redaction`/`transform` do Collector como **segunda barreira** (`collector.md`).
- **Pseudonimização:** quando precisar correlacionar um usuário sem expor o identificador, use hash com sal estável (o mesmo usuário gera o mesmo hash).
- **Retenção** alinhada à LGPD/GDPR: logs operacionais em dias/semanas; pedido de exclusão precisa ser viável.
- E-mail e IP são dados pessoais: só quando necessários e com retenção curta.

## 9. Volume e custo

- Amostre `INFO` de alto volume (wide events de sucesso); mantenha 100% de `ERROR`.
- Limite e deduplique erros repetidos (mesmo `error.type` + mesmo ponto: um log com contagem a cada N segundos, em vez de 10 mil linhas iguais).
- Retenção por nível e por ambiente (dev curta).
- **Não use log para contar** — contagem é counter (`signals.md`). Consulta de contagem sobre logs é cara e lenta.
- Detalhe de custo: `cost-and-cardinality.md`.

## 10. Testar

- O log sai em **JSON válido**, uma linha por evento.
- Dentro de um span, `trace_id` e `span_id` estão preenchidos e batem com o span exportado.
- Um campo sensível conhecido (ex.: header `Authorization`, campo `password`) aparece **redigido**.
- Na stack local, o log aparece no backend e o link log → trace funciona.

## 11. Anti-patterns

Detalhe em `anti-patterns.md`: `LOG-01` (mensagem com variáveis interpoladas), `LOG-02` (multilinha), `LOG-03` (PII ou segredo), `LOG-04` (DEBUG em produção), `LOG-05` (contar com logs), `LOG-06` (mesmo evento em várias linhas), `ERR-03` (logar e relançar).
