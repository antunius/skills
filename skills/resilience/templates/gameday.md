# Gameday — <tema> (<AAAA-MM-DD>)

> Gerado pela skill `resilience` (modo `gameday`). Salvar em `resilience/gamedays/<AAAA-MM-DD>.md`.
> Nível de maturidade atual: <L1 | L2 | L3> (ver [`maturity.md`](maturity.md)) · Ambiente: <compose local / ambiente efêmero / staging>
> Um gameday treina **pessoas e processo** tanto quanto o sistema: detecção, diagnóstico, comunicação e decisão de abortar.

## Objetivo

- <ex.: confirmar que o checkout aguenta o frete fora sem cobrança duplicada>
- <ex.: medir quanto tempo o time leva para perceber o CB aberto só pelos alertas>
- Fora de escopo: <…>

## Data, janela e ambiente

| Item | Valor |
|---|---|
| Data e janela | <AAAA-MM-DD, 14:00–16:00> |
| Ambiente | <compose local de cada um / staging-2> |
| Blast radius máximo | <só o ambiente local / 1 instância, ≤ 5% do tráfego de teste, ≤ 10 min por cenário> |
| Pré-requisitos | `docker compose -f resilience/docker-compose.chaos.yaml up -d`; app no profile `chaos`; dashboards abertos |
| Rollback geral | `python scripts/chaos.py toxic reset`; `docker compose … start <contêiner>`; `POST /actuator/chaosmonkey/disable` |

## Papéis

| Papel | Quem | Responsabilidade |
|---|---|---|
| Facilitador | <nome> | conduz a agenda, controla o tempo, protege o debrief sem culpa |
| Executor | <nome> | roda os cenários (`chaos.py scenario run`) e desfaz as falhas |
| Observadores / respondedores | <nomes> | detectam e diagnosticam **sem saber o cenário** (se for às cegas) |
| Dono do aborto | <nome> | decide parar; tem a palavra final, sem discussão |
| Escriba | <nome> | linha do tempo com horários: injeção, detecção, diagnóstico, mitigação |
| Comunicação | <nome> | avisos antes/durante/depois para times afetados (L3+) |

## Agenda

| Horário | Bloco |
|---|---|
| <14:00> | Abertura: objetivo, regras, papéis, critérios de aborto (10 min) |
| <14:10> | Checagem do steady state e go/no-go (10 min) |
| <14:20> | Cenário 1 (20 min) |
| <14:40> | Cenário 2 (20 min) |
| <15:00> | Cenário 3 (20 min) |
| <15:20> | Pausa / folga para cenário que estourou o tempo (10 min) |
| <15:30> | Debrief (30 min) |

## Cenários

Do mais simples ao mais amplo; uma variável por vez. Cada um com hipótese escrita **antes**.

| # | Cenário (`resilience/scenarios/`) | Hipótese | Aborto | Invariante | Cego? |
|---|---|---|---|---|---|
| 1 | `http-latencia.yaml` | <frete a 3 s → p99 < 2 s com frete estimado, erro < 1%> | erro > 50% ou p99 > 10 s | nenhum pedido sem frete | não |
| 2 | `db-fora.yaml` | <banco fora → 503 em < 2,5 s, liveness UP, readiness volta em 10 s> | p99 > 10 s | liveness 200 | sim |
| 3 | `consumer-morto-no-meio.yaml` | <worker morto → 0 lançamentos duplicados/faltando em 30 s> | erro da API > 30% | 1 lançamento por pedido | sim |

Para cada cenário, registre: hora da injeção · hora da detecção (e por qual sinal) · hora do diagnóstico · ação tomada · hora da recuperação · resultado da hipótese.

## Comunicação

- **Antes** (L3+: 1 dia e 1 hora antes): canal <#canal>, o que será testado, janela, ambiente, como pedir para parar.
- **Durante**: atualizações no canal a cada cenário (início, abortado/concluído). Mensagem padrão: "Gameday: iniciando cenário <n> (<falha>) em <ambiente>. Para abortar fale com <dono do aborto>."
- **Depois**: resumo com resultados e link deste documento.
- Se aparecer um **incidente real** durante o gameday: abortar tudo, desfazer as falhas e seguir o processo normal de incidente.

## Critérios de aborto

Qualquer um dispara o aborto imediato (o dono do aborto anuncia; o executor desfaz):
- [ ] Limite numérico do cenário estourado (taxa de erro, p99) — o `chaos.py` também aborta sozinho.
- [ ] Efeito fora do blast radius (outro serviço/time afetado, alerta de produção).
- [ ] Invariante de negócio violada em ambiente com dados compartilhados.
- [ ] Falha não desfaz (rollback não funcionou) — prioridade é restaurar, não investigar.
- [ ] Tempo do cenário esgotado.

## Debrief → tickets

Sem culpa: o foco é o sistema e o processo, não quem errou.

1. O que esperávamos (hipótese) × o que aconteceu (números).
2. O que nos ajudou a detectar? O que faltou (métrica, alerta, log, runbook)?
3. O que nos surpreendeu?
4. O que faríamos diferente num incidente real?

| # | Achado | Ação | Dono | Prazo | Ticket |
|---|---|---|---|---|---|
| 1 | <CB do frete abriu, mas ninguém viu: sem alerta> | <alerta de CB aberto (skill `observability`)> | <nome> | <data> | <ABC-1> |
| 2 | <…> | <…> | | | |

**Pronto quando:** cada achado tem ticket com dono e prazo; os cenários que passaram viraram teste recorrente; o próximo gameday está marcado (ou o motivo de não marcar está escrito).
