# Erros: o que conta, onde e com que valor

Leia ao instrumentar qualquer ponto de entrada/saída, ao definir SLIs e no `audit`. Sem uma classificação clara, a taxa de erro mistura "o usuário digitou errado" com "o banco caiu", e SLOs e alertas passam a mentir.

## Sumário
1. Classificação por protocolo e lado
2. Casos especiais
3. Erro técnico vs erro de negócio
4. Valores de `error.type`
5. Exceções
6. Retries
7. Falhas de processo
8. Tabela "entra no SLI?"
9. Erros nos alertas
10. Anti-patterns

## 1. Classificação por protocolo e lado

O mesmo evento pode ser erro de um lado e não do outro. Um 404 significa "o servidor funcionou corretamente e respondeu que não existe"; para o cliente que esperava o recurso, é uma falha da chamada.

| Protocolo | Quem recebe (inbound, span `SERVER`/`CONSUMER`) | Quem chama (outbound, span `CLIENT`/`PRODUCER`) |
|---|---|---|
| **HTTP** | **5xx = erro**. 4xx não é erro do serviço: span com status `Unset`, sem `error.type` | **4xx e 5xx = erro**; também timeout e falha de conexão sem status |
| **gRPC** | erro: `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS`. Os demais (`NOT_FOUND`, `INVALID_ARGUMENT`, `PERMISSION_DENIED`…) não | qualquer status ≠ `OK` |
| **Fila** | falha no processamento, mensagem enviada para DLQ, mensagem envenenada (falha sempre) | falha ao publicar, confirmação (ack) que não chegou |
| **Banco** | — | timeout, deadlock, perda de conexão, pool esgotado = erro. Violação de constraint: decida caso a caso (às vezes é fluxo normal, ex.: upsert) |

Status do span: marque `Error` só nos casos de erro acima; deixe `Unset` no resto. Evite marcar `Ok` à mão — `Ok` sobrescreve decisões de instrumentações abaixo.

## 2. Casos especiais

| Caso | Tratamento |
|---|---|
| **429 devolvido pelo próprio serviço** (rate limit) | não é erro do serviço — é a proteção funcionando. Conte numa métrica própria (`http.server.request.duration` já tem o status; ou counter de rejeições) |
| **429 recebido de uma dependência** | erro outbound (`error.type="429"`); muitas vezes merece alerta próprio (cota) |
| **499 / cancelamento pelo cliente** | o cliente desistiu; não consome error budget. Registre `error.type` de cancelamento no span se útil, mas exclua do SLI |
| **Timeout** | `error.type="timeout"`, separado de 5xx: a causa e a ação são diferentes |
| **Circuit breaker aberto / fallback** | a requisição "deu certo", mas a experiência piorou. Métrica própria de uso de fallback (`checkout.recommendations.fallback` com motivo) e span event |
| **Sucesso parcial** | GraphQL `200` com `errors[]`, batch com itens falhos, webhook cuja resposta foi ignorada: inspecione o corpo e registre o erro (atributo/evento), não confie só no status |
| **Erro engolido** | `catch` vazio, valor padrão silencioso: no mínimo, contador + span event + log uma vez. Se é esperado, documente por quê |

## 3. Erro técnico vs erro de negócio

- **Técnico:** o sistema falhou em fazer o que deveria (exceção, timeout, dependência fora). Vai em `error.type` e conta contra o SLO.
- **Negócio:** o sistema funcionou e a resposta foi "não" — pagamento recusado pelo banco, validação de formulário, estoque esgotado, login com senha errada. **Não** é `error.type` e **não** consome error budget. Vira métrica de negócio com atributo de motivo limitado:

```
# pseudocódigo
payments_declined.add(1, {"checkout.decline.reason": "insufficient_funds"})   # lista fechada
span.set_attribute("checkout.payment.outcome", "declined")
```

Um pico de recusas é importante (pode indicar fraude ou bug de integração), mas é alerta de negócio, não de confiabilidade.

## 4. Valores de `error.type`

Lista fechada, de baixa cardinalidade, igual em métrica, span e log:

| Situação | Valor |
|---|---|
| resposta HTTP de erro | o status como string: `"500"`, `"503"`, `"404"` (este só no lado cliente) |
| status gRPC | o nome: `"UNAVAILABLE"` |
| exceção | nome **totalmente qualificado** da classe: `"java.net.SocketTimeoutException"`, `"psycopg.errors.DeadlockDetected"` |
| timeout sem exceção específica | `"timeout"` |
| qualquer outro | `"_OTHER"` |

Nunca a mensagem da exceção (contém IDs, valores, texto livre). Se a linguagem gerar classes anônimas ou dinâmicas, normalize para a classe base.

## 5. Exceções

- **No span:** registre a exceção como evento (`record_exception`) e marque o status `Error` com uma descrição curta. O evento carrega `exception.type`, `exception.message` e `exception.stacktrace`.
- **No log:** logue **uma vez, na borda** (handler HTTP, consumer, job) — onde se decide o que responder. Camadas internas que relançam não logam; se precisam acrescentar contexto, envolvem a exceção ou adicionam atributos ao span.
- **Stack trace** num único campo (`exception.stacktrace`), nunca em várias linhas soltas e nunca em métrica.
- **Handler global** de exceções não tratadas: registra no span ativo, loga, e garante o flush da telemetria antes do processo morrer.

```
# ruim: cada camada loga e relança → 3 logs para 1 erro, sem trace_id em 2 deles
repo:     except e: log.error("db failed", e); raise
service:  except e: log.error("service failed", e); raise
handler:  except e: log.error("request failed", e); return 500

# bom: só a borda loga; as camadas acrescentam contexto ao span
repo:     except e: span.set_attribute("db.collection.name", "orders"); raise
handler:  except e: span.record_exception(e); span.set_status(ERROR)
                    log.error("request failed", error_type=type_name(e)); return 500
```

## 6. Retries

Retries podem esconder uma dependência degradada: o usuário vê sucesso depois de 3 tentativas e 4 segundos, e nenhum gráfico mostra erro.

- **Um span por tentativa** (filhos do span lógico), com `http.request.resend_count` na tentativa 2 em diante.
- **Métricas das duas coisas:** resultado final da operação (para o SLI) e tentativas/falhas por tentativa (para ver a degradação).
- **Retry que esgotou** = erro com o tipo do último erro.
- Retries com backoff entram na latência da operação lógica — confira se o SLO de latência considera isso.

## 7. Falhas de processo

Nem todo erro passa por um handler:

- **Panic / exceção não tratada:** handler global (seção 5) + métrica de reinícios.
- **OOM kill, SIGKILL:** o processo não consegue reportar. Observe de fora: reinícios de container (`k8s.container.restarts` via Collector `k8s_cluster`/kube-state-metrics), motivo da última terminação.
- **Crash loop:** alerta sobre reinícios em janela curta (ticket ou page conforme a criticidade).
- **Métricas de runtime** (memória, GC, threads) ajudam a ver o OOM chegando.

## 8. Tabela "entra no SLI?"

Usada por `slo.md` para definir "evento bom" e "evento válido".

| Classe | Conta como evento válido? | Conta como ruim? |
|---|:-:|:-:|
| 5xx do serviço | sim | **sim** |
| timeout do serviço | sim | **sim** |
| 4xx (exceto 429 próprio) | sim | não |
| 429 próprio (rate limit) | não (excluir) | — |
| 499 / cancelado pelo cliente | não (excluir) | — |
| erro de negócio (recusa, validação) | sim | não |
| sucesso via fallback | sim | não para disponibilidade; considere SLI de qualidade |
| sucesso parcial (GraphQL com `errors[]`) | sim | **sim** se a parte falha é essencial à jornada |
| sucesso após retries | sim | não, mas a latência conta |
| tráfego sintético/health check | não (excluir) | — |

## 9. Erros nos alertas

- Alerte pela **taxa** de erro (ou burn rate do SLO), não pela contagem absoluta — 50 erros é muito às 3h e nada às 15h.
- Alerte quando aparece um **`error.type` novo** logo após um deploy (sinal forte de regressão).
- Detalhes, janelas e volume mínimo de tráfego: `alerting.md`.

## 10. Anti-patterns

Detalhe em `anti-patterns.md`: `ERR-01` (4xx como erro do servidor), `ERR-02` (erro de negócio consumindo budget), `ERR-03` (logar e relançar), `ERR-04` (`catch` vazio), `ERR-05` (retries escondendo falha), `ERR-06` (GraphQL `200` com `errors[]` contado como sucesso), `ATR-02` (`error.type` aberto).
