# Dashboards

Leia nos modos `dashboard`, `plan` e `debug`. Objetivo: dashboards que respondem perguntas concretas para um público definido, da visão geral até o trace.

## Sumário
1. Uma pergunta e um público
2. Dashboard padrão de serviço
3. Regras de visualização
4. Variáveis de filtro
5. Marcações
6. Navegação até o detalhe
7. Dashboards de negócio — separados dos de serviço
8. Dashboard como código
9. Como aplicar
10. Desempenho das queries
11. Higiene
12. Anti-patterns

## 1. Uma pergunta e um público

| Tipo | Pergunta | Público |
|---|---|---|
| **Visão geral do serviço** | "o serviço está saudável? se não, onde?" | plantão — ponto de partida |
| **SLO** | "quanto budget resta? estamos queimando rápido?" | time + produto |
| **Componente / dependência** (USE) | "o banco/fila/pool está saturado?" | quem investiga |
| **Debug** | "o que acontece nesta rota/versão/cliente?" | quem investiga |
| **Negócio** | "o produto está funcionando?" | produto, negócio |
| **Executivo** | "como estamos no trimestre?" | liderança (poucos números, tendência) |

Hierarquia: **visão geral → componente → debug**, com links entre os níveis. Negócio e executivo ficam **fora** dessa hierarquia técnica, em dashboards próprios ligados por link (seção 7): um dashboard responde a uma pergunta para um público.

## 2. Dashboard padrão de serviço

**Obrigatório e idêntico para todos os serviços**, gerado a partir da `coverage.md`. Quem está de plantão abre qualquer serviço e sabe onde olhar. Dashboards específicos são complemento, não substituto. **Só sinais técnicos**: métricas de negócio vão para o dashboard de negócio da jornada (seção 7), e daqui sai só um link até lá. De cima para baixo:

1. **SLOs** — status de cada SLO, budget restante, burn rate atual.
2. **RED de entrada** — taxa de requisições, taxa de erro por `error.type`, latência p50/p95/p99 (por rota, top-k).
3. **RED das dependências de saída** — uma linha por dependência da `coverage.md` (taxa, erro, latência), críticas primeiro.
4. **Saturação** — CPU, memória, pools de conexão, threads/event loop, idade da mensagem mais antiga (se houver fila).
5. **Links** — para traces filtrados por serviço, logs do serviço, runbooks e o dashboard de negócio da jornada (se houver).

Deploys marcados em todos os gráficos. A especificação neutra pronta está em `templates/dashboard-spec.md`.

## 3. Regras de visualização

- **Percentis, nunca média** de latência. Para distribuição completa, **heatmap** dos buckets.
- **Erro como taxa** (proporção), não contagem absoluta.
- **Unidade em todo painel** (s, ms, req/s, %, By).
- Mesmo intervalo de tempo e **cursor sincronizado** entre painéis.
- **Linha da meta do SLO** nos gráficos de SLI.
- **Vermelho só para o que é ruim**; cores consistentes para a mesma série em painéis diferentes.
- **Top-k** para limitar séries (as 10 rotas mais lentas, não as 300).
- Contadores sempre com `rate`/derivada — o valor bruto de um counter cumulativo não significa nada.
- Evite pizza (comparação de ângulos é imprecisa); gauge com moderação (esconde a tendência).
- Eixo Y de taxas começando em zero; de latência, escala log quando a cauda importa.

## 4. Variáveis de filtro

- `env`, `service`, `route`, `region`, `version` — com **valores padrão** sensatos (`production`).
- **Nunca "All"** em variável de alta cardinalidade (gera queries enormes).
- **Nunca misture ambientes** no mesmo gráfico.

## 5. Marcações

Deploys (`service.version` mudou), mudanças de feature flag, incidentes, manutenções. É a forma mais rápida de responder "o que mudou?".

## 6. Navegação até o detalhe

Painel de métrica → **exemplar** (ponto com `trace_id`) → **trace** → **logs** filtrados pelo `trace_id`. Os links usam os nomes de atributos de `attributes.md`; se os nomes divergirem entre sinais, a navegação quebra. Configure a correlação no backend (data links, derived fields) — ver `backends/`.

## 7. Dashboards de negócio — separados dos de serviço

**Regra: dashboard de serviço e dashboard de negócio são dashboards diferentes**, com dono, público, pasta e tags próprios. Nunca coloque painéis de negócio no dashboard padrão de serviço nem painéis técnicos num dashboard de negócio.

**Por quê:** cada um responde a uma pergunta para um público (seção 1). O plantão abre o dashboard de serviço para achar a causa em segundos e precisa que ele seja idêntico em todos os serviços; pedidos por minuto ou conversão ali são ruído e quebram a padronização. Quem é de produto não sabe ler p99 nem burn rate. Misturar também confunde o error budget: pagamento recusado é sucesso técnico, e ao lado da taxa de erro parece incidente.

**Como separar:**

| | Dashboard de serviço | Dashboard de negócio |
|---|---|---|
| Pergunta | "o serviço está saudável? se não, onde?" | "o produto/jornada está funcionando?" |
| Público | plantão, time do serviço | produto, negócio, liderança |
| Recorte | um serviço | uma jornada ou domínio (checkout, onboarding), que atravessa vários serviços |
| Sinais | SLOs, RED de entrada e dependências, saturação (USE) | métricas de negócio (`metrics.md` §8): pedidos, recusas por motivo, conversão, receita, logins |
| UID / tags | `<serviço>-overview` · `service-overview` | `<jornada>-business` · `business` |
| Pasta | do time do serviço | do domínio/produto |

**O que é de negócio:** métrica que conta ou mede algo do domínio (`checkout.orders.created`, `checkout.payments.declined`, `checkout.cart.value`, `auth.logins`, assinaturas, exportações). **O que é de serviço:** semconv técnica (`http.*`, `rpc.*`, `db.*`, `messaging.*`), runtime, container, pools, filas, Collector, e a latência/erro de uma operação interna (`checkout.payment.duration` com `error.type` é técnica: mede o serviço, não o negócio). Na dúvida, pergunte "quem age sobre este gráfico?": o plantão → serviço; produto → negócio.

**Correlação sem misturar** — a pergunta "a queda de pedidos às 14h coincide com o aumento de erros no gateway de pagamento?" continua respondível:
- **Links nos dois sentidos**, mantendo o intervalo de tempo (`keepTime`): o dashboard de negócio aponta para os dashboards de serviço da jornada; o de serviço aponta para o de negócio da jornada.
- **Mesmas marcações** de deploy, feature flag e incidente nos dois: o "o que mudou?" aparece igual.
- **Mesmas variáveis** (`env`, região) com os mesmos nomes, para o link levar o filtro junto.
- Se uma métrica de negócio vira SLI de jornada (ex.: "pedidos concluídos ÷ iniciados"), ela entra no dashboard de serviço **como SLO** (faixa 1, via `slo.yaml`), não como painel solto.

**Conteúdo do dashboard de negócio:** volumes como taxa (`rate`) ou por janela (pedidos/h), comparação com a mesma hora da semana anterior (`offset 1w`), funil de conversão, recusas por motivo limitado, valor (histograma em unidade de moeda), e no máximo uma faixa de **status** dos SLOs das jornadas (verde/vermelho, com link para o dashboard de serviço), nunca RED nem saturação. Spec em `templates/dashboard-spec.md`, seção "Dashboard de negócio". O `gen_dashboard.py` gera só o dashboard de serviço e avisa `DSH-06` quando um painel parece de negócio. O dashboard de negócio é gerado a partir da spec.

## 8. Dashboard como código

- `templates/dashboard-spec.md` descreve os painéis de forma **neutra** (pergunta, sinal, métrica, agregação, atributos, visualização, unidade, limites, "o que observar").
- A partir da spec, gere o formato do backend em uso e versione em `observability/dashboards/`.
- **Grafana:** siga o formato que o projeto já usa (JSON, Grafonnet/Jsonnet, Terraform, Foundation SDK); em projeto novo, **JSON simples carregado via provisioning**.
- **Grafana + Prometheus/Mimir, gerado:** preencha `templates/dashboard.yaml` (serviço, seletor, `$env`, histograma de entrada, dependências da `coverage.md`, saturação, links) e rode `scripts/gen_dashboard.py`. Ele usa o **Grafana Foundation SDK** (schema atual: timeseries, stat, gauge, heatmap, table — nada de painel Angular legado), lê os SLOs OpenSLO para a faixa de SLOs e grava `dashboards/grafana/<uid>.json`. O YAML é a fonte de verdade; o JSON gerado também é versionado e `--check` no CI garante que os dois não divergem. Requer Python ≥ 3.11 e `grafana-foundation-sdk~=0.0.22` (versão fixa — ver SKILL.md). Para outros backends ou sem o SDK, gere o formato a partir da spec.
- Evite geradores presos ao modelo antigo do Grafana (ex.: `grafana-dash-gen`: painéis `graph`/`singlestat`, alvos Graphite, alertas legados de painel) — o Grafana 11/12 removeu o Angular e esses alertas.
- Nada de editar só pela interface sem exportar: a próxima aplicação sobrescreve ou diverge.

## 9. Como aplicar

Os mesmos dois modos de `alerting.md`: como código pelo pipeline do projeto (padrão) ou `scripts/grafana_apply.py`/MCP do Grafana com **dry-run e confirmação**. **Grafana:** passo a passo de dashboards (JSON, provisioning, Terraform, API, marcações de deploy) em `backends/prometheus-grafana.md`, seção 6.1; aplicar dashboards e alertas juntos, na ordem certa, na seção 6.2.

## 10. Desempenho das queries

- **Recording rules** (resultados pré-calculados) para queries caras usadas em painéis e alertas.
- Intervalos razoáveis por padrão (6–24h); `rate` com janela compatível com o intervalo de coleta.
- Evite regex em labels de alta cardinalidade.

## 11. Higiene

- Todo dashboard tem **dono** e **descrição** (pergunta e público).
- Cada painel diz **o que observar** ("se subir acima da linha vermelha, veja o painel de dependências").
- No máximo **~15–20 painéis** por dashboard; o resto vai para dashboards de componente/debug com link.
- Apague dashboards sem uso (estatísticas de acesso do backend) e os criados para um incidente específico.

## 12. Anti-patterns

Detalhe em `anti-patterns.md`: `DSH-01` (mais de 20 painéis), `DSH-02` (ambientes misturados), `DSH-03` (painel sem unidade), `DSH-04` (contagem sem taxa), `DSH-05` (edição só pela interface), `DSH-06` (negócio e serviço no mesmo dashboard), `MET-03` (latência média).
