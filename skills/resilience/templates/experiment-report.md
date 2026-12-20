# Experimento — <alvo>: <falha>

> Gerado pela skill `resilience` (modos `inject`/`verify`). Salvar em `resilience/experiments/<AAAA-MM-DD>-<alvo>.md`.
> Data: <AAAA-MM-DD> · Responsável: <nome> · Cenário: [`resilience/scenarios/<falha>.yaml`](../scenarios/<falha>.yaml) · Maturidade: <L1 | L2 | L3 | L4>
> Método: `references/experiments.md` (loop de 9 passos). Escreva hipótese, aborto e invariantes ANTES de rodar.

## 1. Steady state (antes da falha)

| Métrica | Faixa normal | Medido agora | Fonte |
|---|---|---|---|
| Taxa de erro de `<MÉTODO /rota>` | < <1%> | <0,2%> | baseline do `chaos.py` |
| p99 de `<MÉTODO /rota>` | < <800 ms> | <420 ms> | baseline do `chaos.py` / Prometheus |
| <invariante de negócio, ex.: 1 cobrança por pedido> | <= 1> | <1> | SQL |

## 2. Hipótese

> Com **<falha e parâmetros>**, **<rota>** responde com **<p99 < X ms>**, **<erro < Y%>** e **<comportamento degradado esperado>**, e **<invariante de negócio>** continua verdadeira.

Falsificável: ☐ tem número · ☐ inclui invariante (se a operação tem efeito) · ☐ uma variável só.

## 3. Go / no-go

- [ ] Steady state medido agora e dentro da faixa (baseline do `chaos.py` passou)
- [ ] Hipótese escrita, com número, antes de rodar
- [ ] Critério de aborto numérico definido e com dono (ou aborto automático do script)
- [ ] Ambiente compatível com o nível de maturidade (L1/L2: Testcontainers/compose local)
- [ ] Rollback da falha conhecido (o `chaos.py` desfaz no `finally`; `chaos.py toxic reset` em dúvida)
- [ ] L3+: on-call e times afetados avisados, janela combinada, confirmação explícita, `--allow-remote`

Decisão: **<GO | NO-GO>** por <nome> às <hh:mm>. Motivo do no-go (se houver): <…>

## 4. Variável (a falha)

| Campo | Valor |
|---|---|
| Domínio | <http-dependency / database / messaging / consistency / business-rules / cache / instance-lifecycle / overload / network-infra> |
| Injetor | <Toxiproxy `latency` 3000 ± 200 ms no proxy `frete` / WireMock / Docker / Chaos Monkey / kafka-publish / carga> |
| Carga | <N requisições, C concorrentes, timeout do cliente, retries, Idempotency-Key none/same/unique> |
| Duração | <s> |

## 5. Blast radius

- Onde: <compose local / Testcontainers / staging: 1 instância>
- O que pode ser afetado: <serviços, dados, filas>
- Limite: <N requisições / X% do tráfego / Y min>

## 6. Critério de aborto

| Condição | Limite | Quem decide |
|---|---|---|
| Taxa de erro durante a carga | > <50%> | `chaos.py` (automático) |
| p99 durante a carga | > <10 s> | `chaos.py` (automático) |
| <sinal externo, ex.: alerta disparado em outro serviço> | <…> | <nome> |

Abortado? <não | sim, em <hh:mm>, porque …>

## 7. Resultado — antes e depois

| Métrica | Steady state | Com falha — antes da correção | Com falha — depois da correção | Meta (hipótese) |
|---|---|---|---|---|
| Taxa de erro | <0,2%> | <34%> | <0,4%> | < <1%> |
| p50 | <120 ms> | <3,1 s> | <310 ms> | — |
| p99 | <420 ms> | <9,8 s> | <1,2 s> | < <2 s> |
| Timeouts do cliente | <0> | <61> | <0> | 0 |
| <invariante 1, ex.: cobranças por pedido> | <1> | <3> ❌ | <1> ✅ | = 1 |
| <invariante 2> | | | | |
| Sinais do serviço (threads Tomcat, Hikari pending, estado do CB, lag) | <…> | <…> | <…> | — |

Saída bruta: `chaos.py scenario run … --format json --output resilience/experiments/<AAAA-MM-DD>-<alvo>.json`
O que foi **de fato executado** e o que ficou só preparado: <…>

## 8. Conclusão

Hipótese **<confirmada | refutada>**. <Uma ou duas frases: o que quebrou, por quê (causa no código/config, com caminho:linha), e o que mudou depois da correção.>

Padrão aplicado: <timeout 800 ms + CB slow-call + fallback estimado>. Descartados: <retry — a falha não é transitória; …>.

## 9. Ações

| # | Ação | Tipo | Dono | Prazo | Ticket |
|---|---|---|---|---|---|
| 1 | <corrigir X> | correção | <nome> | <data> | <ABC-123> |
| 2 | <alerta de CB aberto (skill `observability`)> | observabilidade | <nome> | <data> | <ABC-124> |
| 3 | <cenário vira IT no CI> | regressão | <nome> | <data> | <ABC-125> |

## 10. Pronto quando

- [ ] Resultado registrado contra a hipótese, com números (seção 7)
- [ ] Cada fraqueza corrigida e verificada, ou com ticket, dono e prazo (seção 9)
- [ ] O cenário virou teste recorrente (`FaultInjectionIT` no CI ou cenário em `resilience/scenarios/` rodado periodicamente) — ou foi aposentado com motivo: <…>
- [ ] Falha desfeita no fim (toxics, stubs, contêineres, Chaos Monkey) e conferido
