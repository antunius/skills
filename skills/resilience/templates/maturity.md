# Maturidade de resiliência — <serviço/time>

> Referência: `references/experiments.md` §4. Salvar junto dos gamedays (`resilience/gamedays/maturity.md`) e revisar a cada trimestre.
> Data da avaliação: <AAAA-MM-DD> · Avaliado por: <nome> · **Nível atual: <L0 | L1 | L2 | L3 | L4>**
> Os limites de blast radius são heurística para começar pequeno, não padrão da indústria: ajuste com o time.
> A regra que não muda: **suba de nível só depois de passar no nível de baixo**.

## Níveis

| Nível | Onde a falha é injetada | Blast radius sugerido | Em uma frase |
|---|---|---|---|
| **L0** | em lugar nenhum | — | "achamos que aguenta" |
| **L1** | testes de integração (Testcontainers) | o teste | falhas reproduzidas no CI |
| **L2** | compose local / ambiente efêmero | todo o ambiente local | experimentos versionados com antes/depois |
| **L3** | staging compartilhado | 1 instância ou ≤ 5% do tráfego, ≤ 10 min | experimentos com aviso, aborto automático e alertas |
| **L4** | produção, recorrente | ≤ 1% do tráfego ou 1 pod, ≤ 5 min, horário comercial | caos contínuo com kill switch e aprovação |

Esta skill executa L1 e L2. L3+ ela planeja e só executa com confirmação explícita e `--allow-remote`.

## Critérios para subir de nível

### L0 → L1
- [ ] Timeout explícito em todo I/O (HTTP, banco, cache, broker) — `scan_risks.py` sem achados de timeout
- [ ] Pelo menos um `FaultInjectionIT` (Testcontainers) reproduzindo a falha mais provável, rodando no CI
- [ ] Endpoints de efeito e consumers com teste de duplicidade (invariante checada no banco)

### L1 → L2
- [ ] `resilience/docker-compose.chaos.yaml` sobe o ambiente com as dependências atrás do Toxiproxy
- [ ] Cenários versionados em `resilience/scenarios/` para as falhas do audit (pelo menos o top 3)
- [ ] Cada experimento com relatório (hipótese, aborto, tabela antes/depois, invariantes) em `resilience/experiments/`
- [ ] Métricas dos padrões expostas (Resilience4j via Actuator/Micrometer)

### L2 → L3
- [ ] Todos os cenários do L2 passando de forma estável (hipótese confirmada) por <4> semanas
- [ ] Alertas e dashboards para os padrões (CB aberto, DLT não vazia, lag, pool) — skill `observability`
- [ ] Aborto automático testado (o experimento para sozinho quando o limite estoura)
- [ ] Processo de aviso: canal, janela, on-call ciente, dono do aborto
- [ ] Pelo menos um gameday conduzido com debrief e tickets fechados
- [ ] Mapeamento dos cenários para Chaos Mesh/Litmus (`references/injectors.md` §8), se staging for Kubernetes

### L3 → L4
- [ ] L3 estável por <8> semanas, sem incidente causado por experimento
- [ ] Kill switch que desliga qualquer experimento em segundos, testado
- [ ] Aprovação formal (dono do serviço + SRE/plataforma) e política escrita de horários e limites
- [ ] SLOs e error budget definidos; experimento só roda com budget disponível
- [ ] Runbooks para cada falha do catálogo que o serviço já sofreu

## Checklist do nível atual (<Lx>)

Copie aqui os critérios do nível atual e do próximo, e marque o estado real.

| Critério | Estado | Evidência (link, arquivo, PR) | Falta |
|---|---|---|---|
| <Timeout explícito em todo I/O> | <✅ / ⚠️ / ❌> | <`resilience/audit.md` §matriz> | <Redis sem timeout> |
| <FaultInjectionIT no CI> | | | |
| <…> | | | |

## Próximo passo

- Nível alvo: <Lx+1> até <data>
- Bloqueios: <…>
- Ações (com dono): <…>
