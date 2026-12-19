# Catálogo de anti-patterns

**Fonte única** dos anti-patterns; as outras references só citam os IDs. Usado pelo modo `audit` como checklist: percorra por categoria, registre cada achado com ID, severidade, `arquivo:linha` e correção no relatório (`templates/audit-report.md` → `observability/audits/AAAA-MM-DD.md`). Leia só as categorias relevantes para o projeto.

## Severidade

| Nível | Critério |
|---|---|
| **crítico** | vaza PII ou segredo, perde dados, ou explode custo/cardinalidade |
| **alto** | esconde falhas (erro que não aparece, trace quebrado, alerta que não dispara) ou acorda alguém sem motivo |
| **médio** | atrapalha a investigação ou o SLO (média em vez de percentil, sem correlação) |
| **baixo** | higiene e convenção (nome fora da semconv, painel sem unidade) |

Ajuste a severidade ao contexto quando houver motivo (ex.: `MET-03` em métrica usada num SLO sobe para alto) e diga por quê.

## Índice

- [MET — métricas](#met--métricas) · [ATR — atributos](#atr--atributos) · [ERR — erros](#err--erros) · [LOG — logs](#log--logs) · [TRC — tracing](#trc--tracing)
- [SLO](#slo) · [ALR — alertas](#alr--alertas) · [DSH — dashboards](#dsh--dashboards) · [COL — Collector](#col--collector) · [CST — custo](#cst--custo)
- [FE — frontend e mobile](#fe--frontend-e-mobile) · [ASY — assíncrono](#asy--assíncrono) · [LLM](#llm)

---

## MET — métricas

**MET-01 · Alta cardinalidade em labels de métrica · crítico**
- **Detectar:** atributos de métrica com `id`, `user`, `email`, `uuid`, `session`, `request`, `url`, `path` (sem template), IP, timestamps, mensagens de erro; `lint_metrics.py`; contagem de séries no backend.
- **Por quê:** cada valor novo é uma série nova; custo e memória crescem sem limite e consultas ficam lentas.
- **Correção:** `orders.add(1, {"user_id": uid})` → `orders.add(1, {"tenant.tier": tier})` + `user.id` no span. Origem: `metrics.md`, `attributes.md`.

**MET-02 · Buckets em milissegundos com unidade `s` · alto**
- **Detectar:** histograma de duração em `s` sem buckets explícitos/View (SDK OTel usa `0, 5, 10 … 10000`); percentis "travados" em 5 s ou no primeiro bucket.
- **Por quê:** toda latência cai no primeiro bucket; percentis e SLOs de latência ficam errados sem erro visível.
- **Correção:** buckets da semconv `[0.005 … 10]` via advice ou View. Origem: `metrics.md`.

**MET-03 · Latência média · médio**
- **Detectar:** gauge/summary de "tempo médio", painéis e SLIs com `avg`, soma ÷ contagem como indicador principal.
- **Por quê:** a média esconde a cauda que os usuários sentem.
- **Correção:** histograma + p50/p95/p99 ou SLI "proporção abaixo do limite". Origem: `metrics.md`, `slo.md`.

**MET-04 · Summary em vez de histograma · médio**
- **Detectar:** tipo summary (cliente Prometheus), percentis calculados na aplicação.
- **Por quê:** não agrega entre instâncias; não dá para escolher outro percentil depois.
- **Correção:** histograma (explícito ou exponencial). Origem: `metrics.md`.

**MET-05 · `_total` ou unidade escritos à mão com SDK OTel · baixo** (com cliente Prometheus direto, veja `MET-08`/`MET-09`)
- **Detectar:** nomes como `orders_total`, `latency_seconds`, `payment.duration.ms` criados pelo SDK OTel.
- **Por quê:** o exporter Prometheus acrescenta sufixos; vira `orders_total_total`; unidade no nome diverge do metadado.
- **Correção:** `checkout.orders.created` com `unit="{order}"`. Origem: `metrics.md`.

**MET-06 · Métrica renomeada sem plano de migração · alto**
- **Detectar:** diff que muda nome/atributos de métrica usada em dashboard ou alerta.
- **Por quê:** dashboards e alertas param de funcionar em silêncio (alerta sem dados não dispara).
- **Correção:** emitir as duas por um período, migrar consultas, remover a antiga. Origem: `metrics.md`.

**MET-07 · Temporality errada para o backend · alto**
- **Detectar:** exporter com delta para Prometheus (ou cumulativa onde o backend espera delta); gráficos com degraus, zeros ou taxas absurdas.
- **Por quê:** valores errados sem nenhum erro reportado.
- **Correção:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` conforme `backends/`. Origem: `metrics.md`.

**MET-08 · Counter Prometheus sem `_total` · baixo**
- **Detectar:** counters criados com cliente Prometheus (client_golang, prometheus_client, prom-client, simpleclient) cujo nome não termina em `_total`; `lint_metrics.py --scan`.
- **Por quê:** quebra a convenção que ferramentas e queries esperam (`rate(x_total[5m])`); o exportador OpenMetrics pode renomear sozinho e divergir de dashboards.
- **Correção:** `orders_created` → `orders_created_total` (com plano de migração, `MET-06`). Com SDK OTel, ao contrário, nunca escreva `_total` (`MET-05`). Origem: `metrics.md`.

**MET-09 · Unidade fora da base no nome (cliente Prometheus) · médio**
- **Detectar:** nomes com `_ms`, `_milliseconds`, `_kb`, `_mb`; tempos medidos com `.Milliseconds()`/inteiros.
- **Por quê:** Prometheus usa unidades base (segundos, bytes); misturar ms e s gera dashboards e SLOs errados, e `Milliseconds()` trunca tudo abaixo de 1 ms para 0.
- **Correção:** `orders_request_latency_ms` → `orders_request_duration_seconds` observando `time.Since(start).Seconds()`. Origem: `metrics.md`.

**MET-10 · Timer/DistributionSummary do Micrometer sem histograma · médio** (sobe para alto se a métrica alimenta um SLO de latência)
- **Detectar:** `Timer.builder`, `registry.timer`, `@Timed` ou `DistributionSummary` sem `publishPercentileHistogram()`, `@Timed(histogram = true)` ou `management.metrics.distribution.percentiles-histogram.<nome>=true`; em `/actuator/prometheus` aparecem só `_count`, `_sum` e `_max`, sem `_bucket`; `lint_metrics.py --scan`.
- **Por quê:** sem buckets não há p95/p99 no backend nem SLI "proporção abaixo do limite"; o `_max` é o máximo de uma janela curta e engana.
- **Correção:** `Timer.builder("checkout.payment.duration").register(r)` → `.publishPercentileHistogram().serviceLevelObjectives(Duration.ofMillis(300))` (bucket no limite do SLO), ou habilite por propriedade. Origem: `metrics.md`, `languages/java-kotlin.md`.

**MET-11 · Mesma métrica com conjuntos de tags diferentes · alto**
- **Detectar:** o mesmo nome registrado em lugares diferentes com chaves de tag diferentes (`registry.counter("x", "method", m)` e `registry.counter("x", "method", m, "channel", c)`); erro ou aviso do registry Prometheus no log ("Prometheus requires that all meters with the same name have the same set of tag keys"); séries que somem; `lint_metrics.py --scan`.
- **Por quê:** o Prometheus exige as mesmas chaves para todas as séries de um nome; o registro que chega depois é rejeitado ou descartado sem erro na requisição — a métrica parece emitida, mas parte dos dados nunca chega.
- **Correção:** um único ponto de criação (campo/bean) com todas as chaves; quando um valor não se aplica, use um valor fixo (`"none"`) em vez de omitir a tag. Vale para qualquer cliente Prometheus. Origem: `metrics.md`.

## ATR — atributos

**ATR-01 · Path cru em `http.route` · crítico**
- **Detectar:** rota montada a partir da URL, fallback para o path quando não há rota casada, middleware próprio que usa `request.path`.
- **Por quê:** IDs na rota e scanners (`/wp-admin`, `/.env`) criam séries sem limite.
- **Correção:** template do roteador (`/users/{id}`); sem rota casada, atributo vazio. Origem: `attributes.md`, `coverage.md`.

**ATR-02 · `error.type` com valores abertos · crítico**
- **Detectar:** `error.type` recebendo `str(exception)`, mensagem de erro, texto do corpo da resposta.
- **Por quê:** mensagens contêm IDs e valores; cardinalidade ilimitada e possível PII.
- **Correção:** status como string, nome qualificado da classe, `timeout`, `_OTHER`. Origem: `errors.md`.

**ATR-03 · Nomes inconsistentes entre serviços · médio**
- **Detectar:** `userId`, `user_id`, `user.id` no mesmo projeto; valores `HIT`/`hit`/`true`.
- **Por quê:** consultas e links entre sinais quebram nas fronteiras.
- **Correção:** catálogo `observability/attributes.yaml` + lint. Origem: `attributes.md`.

**ATR-04 · Atributo próprio que duplica a semconv · baixo**
- **Detectar:** `http.status`, `httpMethod`, `db_name`, `queue` em vez dos nomes padrão.
- **Por quê:** ferramentas e dashboards prontos não reconhecem.
- **Correção:** `http.response.status_code`, `http.request.method`, `db.namespace`, `messaging.destination.name`. Origem: `attributes.md`.

## ERR — erros

**ERR-01 · 4xx contado como erro do servidor · alto**
- **Detectar:** status de span `Error` ou `error.type` para 4xx em spans `SERVER`; taxa de erro/SLI incluindo 4xx.
- **Por quê:** erro do usuário consome error budget e dispara alertas sem nada a consertar.
- **Correção:** inbound: só 5xx; outbound: 4xx e 5xx. Origem: `errors.md`.

**ERR-02 · Erro de negócio consumindo error budget · alto**
- **Detectar:** exceções de domínio (pagamento recusado, validação) marcando span como erro ou entrando em `error.type`.
- **Por quê:** SLO mistura "o sistema falhou" com "a resposta foi não".
- **Correção:** métrica de negócio com motivo limitado; fora do SLI. Origem: `errors.md`.

**ERR-03 · Logar e relançar em cada camada · médio**
- **Detectar:** `catch` que faz `log.error(...)` e `raise/throw` em repositório, serviço e handler.
- **Por quê:** vários logs para um erro, contagens infladas, logs sem `trace_id`.
- **Correção:** logar uma vez, na borda; camadas internas adicionam contexto ao span. Origem: `errors.md`, `logs.md`.

**ERR-04 · `catch` vazio ou erro engolido · alto**
- **Detectar:** `catch {}`, `except: pass`, `_ = err`, fallback para valor padrão sem registro.
- **Por quê:** a falha desaparece da telemetria; ninguém sabe que o fallback está sendo usado.
- **Correção:** counter + span event + log uma vez; se é esperado, documente. Origem: `errors.md`.

**ERR-05 · Retries escondendo falhas · alto**
- **Detectar:** cliente com retry automático sem span por tentativa nem métrica de tentativas.
- **Por quê:** dependência degradada aparece como "sucesso lento" ou nem aparece.
- **Correção:** span por tentativa com `http.request.resend_count`; métricas do resultado final e das tentativas. Origem: `errors.md`.

**ERR-06 · GraphQL `200` com `errors[]` contado como sucesso · alto**
- **Detectar:** servidor/cliente GraphQL (ou batch/webhook) que só olha o status HTTP.
- **Por quê:** falhas reais ficam invisíveis nas métricas e no SLO.
- **Correção:** inspecionar o corpo; registrar erro no span e na métrica. Origem: `errors.md`.

## LOG — logs

**LOG-01 · Mensagem com variáveis interpoladas · médio**
- **Detectar:** f-strings, `+`, `String.format`, template literals dentro da mensagem de log.
- **Por quê:** impossível agrupar e contar por mensagem; dados misturados com texto.
- **Correção:** mensagem constante + campos estruturados. Origem: `logs.md`.

**LOG-02 · Log multilinha · médio**
- **Detectar:** stack trace impresso com `printStackTrace`/`print`, logs de texto puro em produção.
- **Por quê:** cada linha vira um evento separado, sem contexto nem `trace_id`.
- **Correção:** JSON, uma linha por evento, stack em `exception.stacktrace`. Origem: `logs.md`.

**LOG-03 · PII ou segredo em telemetria · crítico**
- **Detectar:** logs/atributos com `password`, `token`, `authorization`, `cookie`, `cpf`, `card`, e-mail; serialização de objetos inteiros (request, user); URL com query.
- **Por quê:** telemetria é copiada para muitos lugares; vazamento irreversível e problema de LGPD/GDPR.
- **Correção:** allowlist de campos, redação na origem + Collector. Origem: `logs.md`, `collector.md`.

**LOG-04 · DEBUG em produção · alto**
- **Detectar:** nível padrão `DEBUG`/`TRACE` na config de produção; volume de logs desproporcional.
- **Por quê:** custo e ruído; às vezes vaza dados que só deveriam aparecer em dev.
- **Correção:** `INFO` em produção, troca de nível em runtime por tempo limitado. Origem: `logs.md`.

**LOG-05 · Contar coisas com logs · médio**
- **Detectar:** dashboards/alertas baseados em contagem de linhas de log; batch acompanhado só por "processado com sucesso".
- **Por quê:** caro, lento e frágil (mudou a mensagem, quebrou a contagem); ausência não alerta.
- **Correção:** counter/histograma; gauge de último sucesso para jobs. Origem: `signals.md`.

**LOG-06 · Mesmo evento em várias linhas · baixo**
- **Detectar:** sequência de logs "iniciando…", "passo 1…", "concluído" para uma operação.
- **Por quê:** volume e ruído; contexto espalhado.
- **Correção:** um wide event no fim ou span com eventos. Origem: `logs.md`.

## TRC — tracing

**TRC-01 · Nome de span com alta cardinalidade · alto**
- **Detectar:** IDs, URLs completas, SQL com valores no nome do span.
- **Por quê:** backends agrupam e geram métricas por nome; explode cardinalidade e impede agrupar.
- **Correção:** `GET /users/{id}`, `order.process` + atributos. Origem: `tracing.md`.

**TRC-02 · Propagação de contexto quebrada · alto**
- **Detectar:** traces que terminam num serviço/fila; spans órfãos; thread/executor/callback sem contexto; proxy sem repassar headers.
- **Por quê:** a investigação para na fronteira, exatamente onde o problema costuma estar.
- **Correção:** checklist de trace quebrado em `tracing.md`; filas em `async-and-batch.md`.

**TRC-03 · Processor de spans síncrono em produção · alto**
- **Detectar:** `SimpleSpanProcessor` (ou equivalente) fora de testes.
- **Por quê:** exporta na thread da requisição; adiciona latência e falhas de rede viram lentidão.
- **Correção:** `BatchSpanProcessor`. Origem: `tracing.md`.

**TRC-04 · 100% dos traces em produção sem amostragem · crítico**
- **Detectar:** sampler `always_on` em produção sem tail sampling depois; volume de spans desproporcional.
- **Por quê:** custo cresce linearmente com o tráfego.
- **Correção:** tail sampling no gateway ou `parentbased_traceidratio`. Origem: `tracing.md`, `collector.md`.

**TRC-05 · `spanmetrics` calculado depois da amostragem · alto**
- **Detectar:** connector `spanmetrics` num pipeline após `tail_sampling`/`probabilistic_sampler`.
- **Por quê:** taxas e contagens derivadas saem N vezes menores.
- **Correção:** derivar métricas antes da amostragem. Origem: `collector.md`.

**TRC-06 · Confiar no `traceparent` vindo da internet · médio**
- **Detectar:** endpoints públicos continuando o trace recebido do cliente sem restrição.
- **Por quê:** clientes podem forçar amostragem (custo) e injetar IDs.
- **Correção:** trace novo no edge com link para o recebido. Origem: `tracing.md`.

**TRC-07 · `traceparent`/`baggage` enviados a terceiros · alto**
- **Detectar:** instrumentação de cliente HTTP/fetch propagando para todos os domínios.
- **Por quê:** vaza identificadores e, com baggage, dados internos; pode quebrar CORS de terceiros.
- **Correção:** propagar só para domínios internos. Origem: `tracing.md`, `frontend-mobile.md`.

## SLO

**SLO-01 · SLO de CPU ou memória · médio**
- **Detectar:** `slo.yaml`/objetivos baseados em uso de recurso.
- **Por quê:** o usuário não sente CPU; o SLO não reflete a experiência.
- **Correção:** SLI de jornada (disponibilidade, latência). Origem: `slo.md`.

**SLO-02 · Meta de 100% · médio**
- **Detectar:** `target: 1` ou "zero erros".
- **Por quê:** budget zero: qualquer falha viola; impossível operar e evoluir.
- **Correção:** meta baseada em dados. Origem: `slo.md`.

**SLO-03 · SLOs demais · baixo**
- **Detectar:** dezenas de SLOs por serviço, um por rota.
- **Por quê:** ninguém acompanha; alertas multiplicados.
- **Correção:** 3–5 por serviço, por jornada. Origem: `slo.md`.

**SLO-04 · Limite de latência fora de fronteira de bucket · médio**
- **Detectar:** SLI "< 800 ms" com buckets `…0.75, 1…`.
- **Por quê:** valor interpolado; SLI impreciso.
- **Correção:** limite numa fronteira ou bucket adicionado via View. Origem: `slo.md`, `metrics.md`.

**SLO-05 · Meta sem dados históricos · médio**
- **Detectar:** meta definida sem medição prévia e sem marcação de provisória.
- **Por quê:** meta folgada demais (inútil) ou apertada demais (alertas constantes).
- **Correção:** SLO provisório por 2–4 semanas, alertas como ticket. Origem: `slo.md`.

## ALR — alertas

**ALR-01 · Page por causa (ex.: CPU > 80%) · alto**
- **Detectar:** alertas de page sobre CPU, memória, contagem de pods, sem relação com sintoma.
- **Por quê:** acorda alguém sem impacto no usuário; treina a ignorar alertas.
- **Correção:** burn rate de SLO; causa só quando a falha é iminente (previsão de disco). Origem: `alerting.md`.

**ALR-02 · Alerta sem runbook ou sem dono · alto**
- **Detectar:** regras sem `runbook_url` ou sem label `team`; runbooks vazios.
- **Por quê:** quem recebe às 3h não sabe o que fazer nem a quem escalar.
- **Correção:** runbook por alerta, label `team`. Origem: `alerting.md`.

**ALR-03 · Flapping · alto**
- **Detectar:** alerta que dispara e resolve várias vezes por hora; regra sem `for`.
- **Por quê:** ruído e fadiga.
- **Correção:** `for`, janelas duplas, histerese. Origem: `alerting.md`.

**ALR-04 · Sem volume mínimo de tráfego · alto**
- **Detectar:** alerta de taxa de erro/burn rate sem condição de número mínimo de eventos.
- **Por quê:** 1 falha em 1 requisição à noite vira "100% de erro" e acorda alguém.
- **Correção:** `E eventos na janela > N`. Origem: `alerting.md`.

**ALR-05 · Um incidente gerando dezenas de alertas · alto**
- **Detectar:** histórico de incidentes com muitos alertas simultâneos; ausência de inibição/agrupamento.
- **Por quê:** a causa se perde no meio do barulho.
- **Correção:** agrupamento, inibição por dependência, alertar no sintoma. Origem: `alerting.md`.

**ALR-06 · Job que não rodou sem alerta de ausência · alto**
- **Detectar:** cron/batch sem gauge de último sucesso nem heartbeat.
- **Por quê:** a falha mais comum de jobs é não rodar — e isso não gera erro.
- **Correção:** gauge de último sucesso + alerta `agora − último sucesso > intervalo × N`. Origem: `async-and-batch.md`.

**ALR-09 · Serviço sem alerta de ausência · alto**
- **Detectar:** nenhuma regra com `up == 0`, `absent()`/`absent_over_time()` (ou "no data"/"loss of signal" no fornecedor) para o serviço; alertas só sobre taxa/latência.
- **Por quê:** se o serviço ou a coleta caem, as séries somem — e alertas de taxa sobre séries inexistentes **não disparam**. O pior incidente fica em silêncio.
- **Correção:** alerta de ausência de telemetria (`absent_over_time(target_info{job="x"}[10m])` ou `up == 0`) + watchdog do pipeline. Origem: `alerting.md` (seção 5), `templates/alert-rules.yaml`.

**ALR-07 · Webhook legado do Teams (Office 365 Connector) · alto**
- **Detectar:** URLs `webhook.office.com/webhookb2/…` em contact points, Alertmanager (`msteams_configs`) ou variáveis de ambiente.
- **Por quê:** os connectors foram aposentados pela Microsoft; as notificações deixam de chegar em silêncio.
- **Correção:** webhook de Workflows (Power Automate) por canal + contact point `teams` / `msteamsv2_configs`; teste dispara/resolve. Origem: `alerting.md`, `backends/prometheus-grafana.md`.

**ALR-08 · Page enviado só para chat · alto**
- **Detectar:** regras `severity=page` roteadas apenas para Teams/Slack.
- **Por quê:** chat não acorda ninguém; o incidente espera até alguém olhar o canal.
- **Correção:** ferramenta de plantão para page; chat como cópia (`continue: true`). Origem: `alerting.md`.

## DSH — dashboards

**DSH-01 · Mais de ~20 painéis · baixo**
- **Detectar:** dashboard com dezenas de painéis sem hierarquia.
- **Por quê:** ninguém acha o que importa sob pressão.
- **Correção:** dashboard padrão + dashboards de componente/debug com links. Origem: `dashboards.md`.

**DSH-02 · Ambientes misturados · médio**
- **Detectar:** gráficos sem filtro de `deployment.environment.name`; variável "All" em ambiente.
- **Por quê:** tráfego de staging distorce produção.
- **Correção:** variável `env` com padrão `production`. Origem: `dashboards.md`.

**DSH-03 · Painel sem unidade · baixo**
- **Detectar:** eixos sem unidade definida.
- **Por quê:** "0.3" pode ser segundos, minutos ou porcentagem.
- **Correção:** unidade em todo painel. Origem: `dashboards.md`.

**DSH-04 · Contagem sem taxa · médio**
- **Detectar:** counter cumulativo plotado em valor bruto; erros em contagem absoluta.
- **Por quê:** linha sempre subindo, sem significado; contagem não compara horários.
- **Correção:** `rate`/derivada; erro como proporção. Origem: `dashboards.md`.

**DSH-05 · Edição só pela interface · baixo**
- **Detectar:** dashboards sem versão em `observability/dashboards/`; diferença entre o arquivo e o backend.
- **Por quê:** mudanças se perdem ou são sobrescritas.
- **Correção:** dashboard como código; exportar e versionar. Origem: `dashboards.md`.

**DSH-06 · Negócio e serviço no mesmo dashboard · médio**
- **Detectar:** dashboard de serviço (`<serviço>-overview`, RED/USE/SLO) com painéis de métricas de domínio (pedidos, conversão, receita, recusas, logins); ou dashboard de negócio com RED, saturação, pools ou CPU; dashboard sem pergunta e público únicos.
- **Por quê:** o dashboard de serviço deixa de ser igual em todos os serviços e o plantão perde tempo com ruído; produto não sabe ler p99. Erro de negócio (recusa) ao lado da taxa de erro parece incidente.
- **Correção:** dois dashboards, com dono, público, pasta e tags próprios, ligados por link com `keepTime` e as mesmas marcações e variáveis. Métrica de negócio que é SLI de jornada entra no de serviço como SLO, não como painel. Origem: `dashboards.md` §7.

## COL — Collector

**COL-01 · Sem `memory_limiter` ou fora da ordem · crítico**
- **Detectar:** pipelines sem `memory_limiter` ou com ele depois de outros processors.
- **Por quê:** pico de tráfego derruba o Collector por OOM e todos os dados em memória se perdem.
- **Correção:** `memory_limiter` primeiro, `batch` por último. Origem: `collector.md`.

**COL-02 · Portas 4317/4318 expostas à internet · crítico**
- **Detectar:** receiver OTLP em `0.0.0.0` com Service/LoadBalancer público, sem autenticação.
- **Por quê:** qualquer um envia dados (custo, poluição, injeção).
- **Correção:** rede interna, TLS e autenticação; endpoint público dedicado para RUM. Origem: `collector.md`.

**COL-03 · Sem fila persistente · alto**
- **Detectar:** exporters sem `sending_queue` com `storage`.
- **Por quê:** restart durante falha do backend perde o que estava em memória.
- **Correção:** `file_storage` + `sending_queue.storage`. Origem: `collector.md`.

**COL-04 · Componente alpha em produção · médio**
- **Detectar:** componentes com estabilidade development/alpha na versão usada.
- **Por quê:** configuração e comportamento podem mudar sem aviso.
- **Correção:** alternativa estável ou aceite consciente documentado. Origem: `collector.md`.

**COL-05 · Tail sampling sem `loadbalancing` · alto**
- **Detectar:** `tail_sampling` em várias réplicas sem exporter `loadbalancing` por `traceID` antes.
- **Por quê:** spans do mesmo trace caem em réplicas diferentes; decisões inconsistentes e traces incompletos.
- **Correção:** duas camadas com `loadbalancing`. Origem: `collector.md`.

## CST — custo

**CST-01 · Métrica sem uso · médio**
- **Detectar:** (com acesso ao backend) métricas não consultadas por dashboards, alertas ou recording rules há N dias.
- **Por quê:** custo sem valor.
- **Correção:** parar de coletar (View/filter). Origem: `cost-and-cardinality.md`.

**CST-02 · Histograma com buckets demais · médio**
- **Detectar:** dezenas de buckets explícitos; buckets sem relação com SLOs.
- **Por quê:** cada bucket multiplica as séries.
- **Correção:** ~10–15 buckets alinhados ao SLO ou histograma exponencial. Origem: `metrics.md`, `cost-and-cardinality.md`.

**CST-03 · Dev enviando para a conta de produção · médio**
- **Detectar:** mesmas credenciais/endpoint em todos os ambientes; `deployment.environment.name` ausente.
- **Por quê:** custo e dados misturados.
- **Correção:** credenciais e destinos por ambiente. Origem: `cost-and-cardinality.md`.

**CST-04 · Sem orçamento de cardinalidade · médio**
- **Detectar:** ausência de `observability/budget.yaml` ou de revisão de métricas novas.
- **Por quê:** explosões descobertas na fatura.
- **Correção:** orçamento + lint no CI + alerta de explosão. Origem: `cost-and-cardinality.md`.

## FE — frontend e mobile

**FE-01 · Média de Web Vitals · médio**
- **Detectar:** painéis/SLIs com média de LCP/INP/CLS.
- **Por quê:** esconde usuários em dispositivos e redes ruins.
- **Correção:** p75 por rota e dispositivo. Origem: `frontend-mobile.md`.

**FE-02 · Erros sem source maps / símbolos · médio**
- **Detectar:** stack traces minificados; build sem upload de source maps, dSYM ou mapping R8.
- **Por quê:** erros ilegíveis, impossível achar a linha.
- **Correção:** upload privado no build. Origem: `frontend-mobile.md`.

**FE-03 · Session replay sem máscara · crítico**
- **Detectar:** replay habilitado sem mascarar inputs e textos por padrão.
- **Por quê:** grava senhas, documentos e dados pessoais.
- **Correção:** opt-in, máscara total por padrão, consentimento. Origem: `frontend-mobile.md`.

**FE-04 · Chave de leitura no cliente · crítico**
- **Detectar:** chave de API com permissão de leitura/admin no bundle ou no app.
- **Por quê:** qualquer um extrai a chave e lê ou apaga dados.
- **Correção:** chave só de escrita com limite de taxa, ou proxy. Origem: `frontend-mobile.md`.

## ASY — assíncrono

**ASY-01 · Fila monitorada só pelo tamanho · alto**
- **Detectar:** alertas/painéis só com número de mensagens ou offset lag.
- **Por quê:** tamanho não diz quanto tempo o usuário espera.
- **Correção:** idade da mensagem mais antiga + latência de ponta a ponta. Origem: `async-and-batch.md`.

**ASY-02 · Processo curto sem flush · crítico**
- **Detectar:** CLI, cron, batch ou função serverless sem `forceFlush`/`shutdown` no fim e nos caminhos de erro.
- **Por quê:** a telemetria fica no buffer e se perde; justamente as falhas somem.
- **Correção:** flush no fim, no handler de sinal e no handler global de exceções. Origem: `async-and-batch.md`.

**ASY-03 · DLQ sem alerta · alto**
- **Detectar:** DLQ configurada sem métrica/alerta de entrada.
- **Por quê:** mensagens perdidas em silêncio.
- **Correção:** alerta de taxa de entrada > 0 (ticket) com runbook de reprocessamento. Origem: `async-and-batch.md`.

**ASY-04 · Consumer sem ligação com o producer · alto**
- **Detectar:** spans de consumer como raiz sem link; headers de contexto não injetados/extraídos.
- **Por quê:** o trace para na fila; não dá para saber a origem de uma mensagem problemática.
- **Correção:** injetar/extrair contexto nos headers; filho ou link. Origem: `async-and-batch.md`.

## LLM

**LLM-01 · Prompt e resposta logados por padrão · crítico**
- **Detectar:** captura de conteúdo habilitada sem opt-in; prompts em logs/atributos de span.
- **Por quê:** dados pessoais, segredos e propriedade intelectual em telemetria amplamente copiada.
- **Correção:** opt-in, redação, retenção curta, evento separado. Origem: `llm.md`.

**LLM-02 · Custo sem atribuição · médio**
- **Detectar:** custo só total, sem feature/modelo; ou tenant/usuário como label de métrica.
- **Por quê:** impossível saber o que gasta; ou cardinalidade explode.
- **Correção:** métrica por feature e modelo; tenant/usuário em span/log. Origem: `llm.md`.

**LLM-03 · 429 do provedor ignorado · alto**
- **Detectar:** retries silenciosos em 429 sem métrica; nenhum alerta de cota.
- **Por quê:** cota estourando aparece como lentidão ou falha intermitente sem causa visível.
- **Correção:** `error.type="429"`, métrica e alerta de cota. Origem: `llm.md`, `errors.md`.
