# Experimentos de falha

Um experimento é uma pergunta com resposta medível: "quando X falha, o sistema faz Y?". Sem hipótese, injetar falha é só quebrar coisas.

## 1. O loop de 9 passos

| # | Passo | O que escrever | Exemplo |
|---|---|---|---|
| 1 | **Steady state** | métrica que representa "funcionando" e sua faixa normal, medida antes | `POST /checkout`: erro < 1%, p99 < 800 ms; 1 cobrança por pedido |
| 2 | **Hipótese** | o comportamento esperado **sob a falha**, falsificável | "Com o frete a 3 s, `/checkout` responde em < 1,5 s com frete estimado e erro < 1%" |
| 3 | **Variável** | uma falha do catálogo, com parâmetros | toxic `latency` 3000 ms ± 200 no proxy `frete` |
| 4 | **Blast radius** | o que pode ser afetado e até onde | só o compose local; 200 requisições, 20 concorrentes |
| 5 | **Aborto** | limites numéricos que param o experimento e quem decide | erro > 50% ou p99 > 10 s → remove a falha |
| 6 | **Rodar** | `chaos.py scenario run` | — |
| 7 | **Analisar** | hipótese confirmada ou refutada, com números | p99 = 9,8 s, 34% de erro: refutada |
| 8 | **Agir** | padrão aplicado ou ticket com dono | timeout 800 ms + CB + fallback estimado |
| 9 | **Documentar** | relatório + cenário versionado + teste no CI | `resilience/experiments/…md` |

Regras da hipótese:
- **Uma variável por vez.** Duas falhas juntas só depois que cada uma passou sozinha.
- **Falsificável**: tem número. "O sistema aguenta" não é hipótese; "erro < 1% e p99 < 1,5 s" é.
- **Inclui uma invariante de negócio** sempre que a operação tem efeito (cobrança, estoque, saldo, pedido, evento).
- Escrita **antes** de rodar. Hipótese ajustada depois do resultado é racionalização.

## 2. Invariantes de negócio

O que precisa continuar verdadeiro depois da falha, independente de status HTTP:

| Domínio | Invariante | Como checar (seção `invariants:` do cenário) |
|---|---|---|
| Pagamento | no máximo 1 cobrança por pedido/idempotency key | `select count(*) from cobranca where pedido_id = :id` = 1 |
| Estoque | nunca negativo; reservado + disponível = total | `select min(quantidade) from estoque` ≥ 0 |
| Saldo/ledger | saldo = soma dos lançamentos | `select abs(c.saldo - sum(l.valor))…` = 0 |
| Mensageria | cada `eventId` aplicado uma vez | `select count(*) - count(distinct event_id) from processed` = 0 |
| Pedido | nenhum `CONFIRMADO` sem pagamento `APROVADO` | join + count = 0 |
| Saga | nenhuma saga parada em estado intermediário além do timeout | count por estado + idade |
| Outbox | todo pedido tem evento; nenhum evento sem pedido | count de órfãos = 0 |

Se a invariante não pode ser consultada (banco de terceiros), use a API (`http:` + `json_path`) ou um comando (`command:`) que imprima um número.

## 3. Go/no-go

Antes de **qualquer** injeção, todas verdadeiras:

- [ ] Steady state medido agora e dentro da faixa (o `chaos.py` mede um baseline antes e recusa seguir se já estiver ruim — falha sobre falha não ensina nada).
- [ ] Hipótese escrita, com número.
- [ ] Critério de aborto numérico e alguém (ou o script) para executá-lo.
- [ ] Ambiente compatível com o nível de maturidade (tabela abaixo).
- [ ] Rollback da falha conhecido e testado (o script desfaz no `finally`; para L3+, ensaiado em staging).
- [ ] Para L3+: on-call e times afetados avisados, janela combinada, confirmação explícita do usuário.

## 4. Maturidade e blast radius

| Nível | Onde roda | Limite sugerido | Pré-requisito |
|---|---|---|---|
| **L0** | nada ainda | — | — |
| **L1** | Testcontainers / teste de integração | o teste | timeouts e testes de integração existindo |
| **L2** | compose local ou ambiente efêmero | todo o ambiente local | cenários versionados, relatório antes/depois |
| **L3** | staging compartilhado | 1 instância ou ≤ 5% do tráfego, ≤ 10 min | métricas e alertas do padrão (`observability`), aborto automático, aviso ao time |
| **L4** | produção, recorrente | ≤ 1% do tráfego ou 1 pod, ≤ 5 min, horário comercial | L3 estável por semanas, kill switch, aprovação formal |

Os limites são **heurística interna** para começar pequeno, não padrão da indústria: ajuste com o time. A regra que não muda: **cresça só depois de passar no nível menor**. Esta skill executa L1 e L2; L3+ ela planeja e só executa com confirmação explícita e `--allow-remote`.

## 5. Medição

- Carga: o `chaos.py` dispara N requisições com C em paralelo (urllib, sem dependências) e mede status, latência, p50/p95/p99, taxa de erro, timeouts do cliente. Para carga realista (rampas, milhares de rps) use k6/Gatling e use o `chaos.py` só para injetar (`--no-load`).
- Do lado do serviço, observe junto: threads ativas do Tomcat (`tomcat_threads_busy_threads`), conexões do Hikari (`hikaricp_connections_active`/`pending`), estado do CB (`resilience4j_circuitbreaker_state`), lag do consumer. Se o serviço não expõe isso, a lacuna vira item para a skill `observability`.
- Compare **mesmo cenário, mesma carga, mesma máquina** antes e depois.

## 6. Anti-padrões

| Anti-padrão | Por que é ruim | Faça |
|---|---|---|
| Quebrar sem hipótese | não há como dizer se passou; vira demo | escreva a hipótese com número antes |
| Começar em escala total | o experimento vira o incidente | L1 → L2 → L3, uma variável por vez |
| Achado sem follow-up | o mesmo incidente volta | corrigir agora ou ticket com dono e data |
| Afrouxar a asserção quando falha | esconde a fraqueza | volte ao `fix` |
| Checar só status HTTP | 200 com cobrança duplicada é sucesso falso | invariante de negócio |
| Esquecer a falha ligada | próximo teste mente | o script desfaz no `finally`; `toxic reset` em dúvida |
| Rodar em staging compartilhado sem avisar | quebra o trabalho de outro time | L3 exige aviso e janela |

## 7. Pronto quando

- Resultado registrado contra a hipótese (confirmada/refutada, com números).
- Cada fraqueza tem correção aplicada e verificada ou ticket com dono.
- O cenário virou teste recorrente (IT com Testcontainers no CI, ou cenário em `resilience/scenarios/` rodado periodicamente) — ou foi aposentado com motivo escrito.
