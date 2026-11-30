# SLI, SLO e error budget

Leia nos modos `slo`, `plan` e `alerts`. Objetivo: SLIs que representam a experiência do usuário e um error budget que muda decisões.

## Sumário
1. Conceitos
2. SLIs a partir das jornadas
3. Onde medir
4. Especificação vs implementação
5. Escolher a meta
6. Janela
7. Pouco tráfego
8. Política de error budget
9. SLO por jornada vs por serviço
10. Formato e ferramentas
11. Projeto sem histórico
12. Revisão
13. Anti-patterns

## 1. Conceitos

- **SLI** (indicador): proporção de eventos bons entre os eventos válidos. `SLI = bons ÷ válidos`.
- **SLO** (objetivo): a meta para o SLI numa janela. "99,5% das requisições de checkout bem-sucedidas em 28 dias."
- **SLA** (acordo): contrato com o cliente, com penalidade. Sempre **mais folgado** que o SLO, para haver margem de reação.
- **Error budget:** `1 − SLO`. Quanto dá para falhar sem violar o SLO. Com 99,5%, 0,5% dos eventos podem ser ruins.
- **Burn rate:** velocidade de consumo do budget. `burn rate = taxa de erro observada ÷ (1 − SLO)`. Burn rate 1 consome o budget exatamente no fim da janela; 14,4 consome em ~2 dias numa janela de 30. Usado pelos alertas (`alerting.md`).

## 2. SLIs a partir das jornadas

Comece pelas jornadas críticas (comprar, entrar, buscar, exportar) e pelas dependências críticas marcadas em `coverage.md`. Para cada jornada, pergunte "o que o usuário sente quando isso piora?".

| Tipo de SLI | Pergunta | Exemplo |
|---|---|---|
| Disponibilidade | funcionou? | requisições sem erro ÷ requisições válidas |
| Latência | foi rápido o bastante? | requisições abaixo de 800 ms ÷ requisições válidas |
| Qualidade / correção | a resposta foi boa? | respostas sem fallback ÷ respostas |
| Freshness | o dado está atualizado? | minutos em que o dado tinha menos de 10 min ÷ minutos |
| Cobertura / vazão | processou tudo? | registros processados ÷ registros esperados |
| Durabilidade | o dado foi preservado? | objetos legíveis ÷ objetos gravados |

| Sistema | SLIs típicos |
|---|---|
| API síncrona | disponibilidade + latência |
| Worker de fila | latência de ponta a ponta (publicação → processado) + taxa de sucesso |
| Pipeline de dados | freshness + completude + correção |
| Frontend | Core Web Vitals no p75 + sucesso das chamadas vistas pelo cliente (`frontend-mobile.md`) |
| Feature com LLM | tempo até o primeiro token + taxa de sucesso + qualidade mínima (`llm.md`) |

## 3. Onde medir

| Ponto | Vê | Não vê |
|---|---|---|
| Cliente (RUM, app) | experiência real, rede inclusive | ruído de rede/dispositivo do usuário; precisa de volume |
| Synthetic | disponibilidade de fora, mesmo sem tráfego | só os caminhos roteirizados |
| Load balancer / gateway | todas as requisições, inclusive as que o serviço nem viu | detalhes da aplicação |
| Servidor (aplicação) | contexto rico (rota, erro) | falhas antes de chegar (DNS, LB, TLS) |

Regra: meça **o mais perto do usuário que for viável**. Na prática, servidor ou LB para APIs, complementado por synthetic e RUM.

## 4. Especificação vs implementação

Escreva as duas:

- **Especificação** (para humanos): "proporção de requisições `POST /checkout` em produção que retornam sem erro do servidor em menos de 800 ms".
- **Implementação** (para a máquina): consulta sobre `http.server.request.duration` filtrando `http.route="/checkout"`, `deployment.environment.name="production"`; válidos = total exceto exclusões; bons = sem `error.type` **e** no bucket `≤ 0.8`. Sintaxe por backend em `backends/`.

Eventos bons e válidos seguem a tabela "entra no SLI?" de `errors.md`: 4xx conta como bom; 429 próprio, cancelamentos e tráfego sintético saem dos válidos.

**Armadilha:** o limite de latência do SLI precisa **coincidir com uma fronteira de bucket** do histograma. Com buckets `…0.75, 1…` e limite de 0,8 s, o backend interpola e o SLI fica impreciso. Escolha o limite entre as fronteiras existentes ou ajuste os buckets (via View, `metrics.md`).

## 5. Escolher a meta

Parta dos **dados históricos** (2–4 semanas): qual foi o SLI real? A meta inicial fica um pouco abaixo do desempenho típico, para não estourar no primeiro dia nem ser folgada demais. Nunca escolha "99,99%" no chute.

| SLO | Budget em 28 dias | Budget em 30 dias |
|---|---|---|
| 99% | 6h43 | 7h12 |
| 99,5% | 3h22 | 3h36 |
| 99,9% | 40 min | 43 min |
| 99,95% | 20 min | 22 min |
| 99,99% | 4 min | 4 min |

- **Dependências em série limitam a meta:** se o checkout depende de três serviços com 99,9% cada, o máximo realista é ~99,7% (0,999³).
- **Cada nove a mais custa caro:** redundância, plantão mais rígido, menos velocidade de entrega. A meta deve ser a que o usuário realmente percebe, não a maior possível.

## 6. Janela

Padrão: **janela móvel de 28 dias** — sempre contém 4 de cada dia da semana, então segundas-feiras de pico não distorcem a comparação. A alternativa é o mês do calendário (útil para alinhar com SLA contratual), que "zera" o budget no dia 1 e incentiva comportamento errado no fim do mês.

## 7. Pouco tráfego

Com 50 requisições por hora, uma falha vira 2% de erro. Opções:

- **Tráfego sintético** constante para ter base estatística (marcado e excluído do SLI de usuários, ou usado num SLI próprio);
- **janela maior** ou SLI agregado de várias jornadas parecidas;
- **limite por contagem** ("no máximo N falhas por semana") em vez de proporção;
- **volume mínimo** nos alertas (`alerting.md`).

## 8. Política de error budget

O SLO só muda decisões se houver uma política escrita e acordada com produto:

- **Budget saudável:** entrega normal; dá para arriscar (deploys maiores, experimentos).
- **Budget acabando (ex.: < 25% restante):** releases com mais cuidado, priorize itens de confiabilidade.
- **Budget esgotado:** congelar features não urgentes até recuperar; foco em confiabilidade; postmortem dos maiores consumidores.
- **Quem decide** exceções (ex.: lançamento com data de marketing).
- **Manutenção planejada** consome ou não budget — decida e escreva.

Template no `instrumentation-plan.md`/`slo.yaml` (campo de descrição) ou documento próprio.

## 9. SLO por jornada vs por serviço

- **Por jornada** (preferido para usuários): mede o que o usuário sente, atravessa serviços.
- **Por serviço** (interno entre times): a plataforma oferece SLO aos times de produto; útil para contratos internos.
- Compor: o SLO de uma jornada não pode ser maior que o produto dos SLOs das dependências críticas em série — use isso para negociar metas internas.

## 10. Formato e ferramentas

`observability/slo/<jornada>.yaml` no formato **OpenSLO** é a **fonte de verdade**; regras de alerta e dashboards derivam dele. Template: `templates/slo.yaml`.

```yaml
apiVersion: openslo/v1
kind: SLO
metadata:
  name: checkout-availability
  displayName: Checkout — disponibilidade
  annotations:
    observability/owner: team-payments
    observability/journey: checkout
    observability/runbook: observability/runbooks/checkout-availability.md
    observability/provisional: "false"
spec:
  description: Requisições POST /checkout sem erro do servidor
  service: checkout
  indicator:
    metadata:
      name: checkout-good-requests
    spec:
      ratioMetric:
        counter: true
        good:
          metricSource:
            type: Prometheus          # ou o backend em uso
            spec:
              query: <consulta de eventos bons — ver backends/>
        total:
          metricSource:
            type: Prometheus
            spec:
              query: <consulta de eventos válidos — ver backends/>
  timeWindow:
    - duration: 28d
      isRolling: true
  budgetingMethod: Occurrences
  objectives:
    - displayName: Disponibilidade
      target: 0.995
```

Geração de regras:
- **Prometheus/Mimir:** sugira **Sloth** ou **Pyrra** para gerar recording rules e alertas de burn rate a partir do SLO (ver `backends/prometheus-grafana.md`).
- **Fornecedores** (Datadog, New Relic, Honeycomb, Grafana Cloud, Dynatrace…): use a função nativa de SLO, traduzindo os campos do `slo.yaml`.
- Escreva regras à mão só se o usuário não quiser ferramenta extra.

## 11. Projeto sem histórico

Não invente meta. Crie o SLO **provisório** (`observability/provisional: "true"`), com uma meta conservadora explicada, meça por **2–4 semanas** e só então fixe a meta. Até lá, os alertas derivados são **ticket**, não page. Registre a data de revisão.

## 12. Revisão

Trimestral (ou após incidentes grandes). Leve: SLI real vs meta, budget consumido e por quê, alertas disparados vs incidentes reais, reclamações de usuários não captadas pelo SLI (sinal de SLI errado). Ajuste a meta, o SLI ou a política. Dashboard de SLO: `dashboards.md`.

## 13. Anti-patterns

Detalhe em `anti-patterns.md`: `SLO-01` (SLO de CPU/memória), `SLO-02` (meta de 100%), `SLO-03` (SLOs demais — ideal 3–5 por serviço), `SLO-04` (limite de latência fora de fronteira de bucket), `SLO-05` (meta sem dados históricos), `MET-03` (SLI de latência média), `ERR-01` (4xx contado contra o SLO do servidor).
