# Sinais: qual usar para cada pergunta

Leia no início do modo `plan` e sempre que estiver em dúvida entre métrica, log, trace ou profile.

## Sumário
1. O que é cada sinal
2. Monitoramento vs observabilidade
3. Métodos: RED, USE, Golden Signals
4. Tabela de decisão
5. Tabela de custo
6. Correlação entre sinais
7. Derivar em vez de duplicar
8. Profiles
9. Logs de auditoria
10. Anti-patterns

## 1. O que é cada sinal

**Métrica** — um número agregado ao longo do tempo (contagem, soma, distribuição). Barata por evento porque não guarda eventos individuais, só agregados. É a base dos alertas e dos SLOs. Não responde "qual requisição?" — responde "quantas, quão rápido, com que taxa de erro".

**Log / evento** — o registro de um acontecimento discreto com contexto (campos). Responde "o que aconteceu aqui, com que dados". Caro em volume; ótimo para detalhes que não cabem em métrica.

**Trace** — a árvore de spans de uma operação atravessando serviços: mostra a ordem, as dependências e quanto cada parte gastou do tempo total. Responde "onde foi o tempo?" e "qual serviço falhou primeiro?".

**Profile** — amostras de onde o código gasta CPU, memória, locks. Responde "qual função?" quando o trace já disse "qual serviço".

**Wide event** — um evento rico por unidade de trabalho (requisição, job), com dezenas de campos de alta cardinalidade. Permite fatiar por qualquer dimensão depois. Na prática, um span bem atributado ou uma canonical log line por requisição.

## 2. Monitoramento vs observabilidade

- **Monitoramento** responde perguntas que já sabemos fazer: "a taxa de erro passou de 1%?". Vive em métricas, dashboards e alertas.
- **Observabilidade** permite investigar perguntas que ninguém previu: "por que só clientes do plano X na região Y estão lentos desde ontem?". Exige eventos com contexto rico (traces, wide events) e a capacidade de fatiar por atributos arbitrários.

Você precisa dos dois: monitoramento detecta, observabilidade explica.

## 3. Métodos

| Método | Para | Sinais |
|---|---|---|
| **RED** | serviços (algo que recebe trabalho) | **R**ate (requisições/s), **E**rrors (taxa de erro), **D**uration (distribuição de latência) |
| **USE** | recursos (algo que é consumido) | **U**tilization (% ocupado), **S**aturation (fila/espera), **E**rrors |
| **Golden Signals** | visão unificada | latência, tráfego, erros, saturação |

Aplicações:

- **API HTTP** — RED na entrada (`http.server.request.duration` com `http.route` e `error.type` dá os três de uma vez) e RED de cada dependência de saída. USE do pool de conexões e do event loop/threads.
- **Worker de fila** — RED do processamento por mensagem, mais saturação: **idade da mensagem mais antiga** e latência de ponta a ponta (ver `async-and-batch.md`).
- **Banco de dados** — USE: conexões em uso vs máximo (utilização), espera por conexão/locks (saturação), erros; do lado do cliente, RED de `db.client.operation.duration` por operação.

## 4. Tabela de decisão

| Pergunta | Sinal | Por quê |
|---|---|---|
| A taxa de erro subiu? | métrica | agregado barato, alertável |
| A latência p99 está dentro do SLO? | métrica (histograma) | percentis exigem distribuição |
| Quantos pedidos por minuto? | métrica de negócio | contagem agregada |
| Por que o pedido 123 falhou? | trace + log | precisa do caso individual |
| Em qual serviço está a lentidão? | trace | decomposição do tempo entre serviços |
| Qual função consome CPU? | profile | resolução de código |
| Quais clientes foram afetados? | trace/wide event (`tenant.id`, `user.id`) | alta cardinalidade não cabe em métrica |
| O job noturno rodou? | métrica (gauge de último sucesso) | ausência precisa de alerta, log não alerta |
| O que mudou desde ontem? | métrica com marcação de deploy + traces por versão | comparar antes/depois |
| Essa query SQL está lenta para quem? | trace (span de banco) | contexto da chamada |
| A fila está acumulando? | métrica (idade da mais antiga) | saturação |
| Quem acessou o dado X? | log de auditoria (fora da telemetria) | ver seção 9 |

## 5. Tabela de custo

| Sinal | Custo por evento | Tolera alta cardinalidade? | Retenção típica | Consulta | Serve para alertar? |
|---|---|---|---|---|---|
| Métrica | muito baixo (agregado) | **não** | meses/anos (com downsampling) | muito rápida | **sim** |
| Log | médio a alto (bytes) | sim | dias a semanas | média | com ressalvas (prefira métrica) |
| Trace | alto (spans × atributos) | sim | dias | média | indiretamente (via métricas derivadas) |
| Profile | médio (contínuo) | — | dias | média | raramente |

## 6. Correlação entre sinais

Sinais isolados obrigam a investigar em três ferramentas sem ligação. Ligue-os:

- **Mesmos resource attributes em tudo** — `service.name`, `service.version`, `deployment.environment.name`, `service.instance.id`. É o que permite filtrar métricas, logs e traces do mesmo serviço e versão.
- **`trace_id` e `span_id` em todo log** emitido dentro de um span (via log bridge, nunca à mão).
- **Exemplars** nos histogramas: um ponto da métrica aponta para um trace real daquela faixa de latência.
- **Mesmos nomes de atributos** (`http.route`, `error.type`) em métricas, spans e logs — ver `attributes.md`.

## 7. Derivar em vez de duplicar

Se os spans já existem e não há métrica nativa, gere as métricas RED a partir deles com o connector `spanmetrics` do Collector (ver `collector.md`), em vez de instrumentar a mesma coisa duas vezes. Atenção: calcule antes da amostragem, senão as taxas saem erradas.

Prefira métrica nativa quando a biblioteca já emite (`http.server.request.duration`): é mais barata e não depende do pipeline de traces.

## 8. Profiles

Use quando o trace já apontou o serviço e a operação, mas não explica o porquê (CPU alta, GC, contenção de lock, alocação). Ferramentas neutras: `pprof` (Go e outros), async-profiler (JVM), py-spy (Python), Pyroscope e Parca (profiling contínuo). O sinal de profiles do OTel ainda está amadurecendo — não o torne requisito; use a ferramenta nativa e, quando possível, ligue o profile ao span (alguns backends fazem isso por labels de span).

## 9. Logs de auditoria

"Quem fez o quê, quando" para compliance não é telemetria operacional: tem retenção, imutabilidade e controle de acesso próprios. Mantenha separado do pipeline de logs operacionais (que é amostrado, redigido e descartado em dias). Esta skill só aponta essa separação; não projeta o sistema de auditoria.

## 10. Anti-patterns

Detalhe e correção em `anti-patterns.md`:
- contar eventos com grep nos logs em vez de counter (`LOG-05`);
- labels de alta cardinalidade em métricas para fazer papel de trace (`MET-01`);
- 100% dos traces sem amostragem (`TRC-04`);
- o mesmo evento logado em várias linhas (`LOG-06`).
