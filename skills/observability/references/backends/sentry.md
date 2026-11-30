# Sentry

Foco em **erros** e **performance** (traces), forte em frontend e mobile. Não é um backend de métricas de infraestrutura nem substitui SLOs/alertas de burn rate — combine com outro backend para isso.

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; a integração com OpenTelemetry e a ingestão OTLP evoluem — confira a documentação).
- **Docs:** https://docs.sentry.io/ · https://docs.sentry.io/concepts/otlp/

## 1. Detectar

`SENTRY_DSN`, pacotes `@sentry/*`, `sentry-sdk`, `sentry-java`, `Sentry` (.NET/Swift/Android), `sentry.properties`, plugin de upload de source maps/símbolos no build.

## 2. Envio

- **SDK do Sentry** (padrão): captura erros, performance, releases; em várias linguagens é construído sobre o OTel (ex.: JavaScript a partir da v8) — compartilhe o `TracerProvider` em vez de dois SDKs.
- **OTLP:** o Sentry aceita traces OTLP em alguns planos/linguagens — confira.
- **Source maps, dSYM, mapping R8:** upload no build (`sentry-cli` ou plugins) — essencial (`FE-02`).

## 3. Peculiaridades do modelo de dados

- **Issues:** erros agrupados por fingerprint; atributos como tags (alta cardinalidade tem limites por tag).
- **Releases e environments:** `service.version` → release; `deployment.environment.name` → environment.
- **Propagação:** o SDK usa `sentry-trace` + `baggage`; para interoperar com serviços OTel, habilite a propagação W3C (`traceparent`) se o SDK suportar na versão — confira — e restrinja a domínios próprios (`tracePropagationTargets`).
- **Privacidade:** `sendDefaultPii` desligado por padrão; scrubbing de dados no servidor; session replay com máscara (`FE-03`).

## 4. Receitas de query

| Pergunta | Onde |
|---|---|
| Taxa de erro, erros novos por release | Issues (filtro `release:`, `is:unresolved`, "first seen") e Releases (crash-free) |
| p95/p99 por rota/transação | Performance / Insights (`transaction:"/checkout"`) |
| Traces por atributo | Trace Explorer com filtros de span |
| Logs de um trace | Logs do Sentry (se habilitado) ou link para o backend de logs pelo `trace_id` |
| Crash-free sessions/users | Releases |
| Web Vitals | Insights → Web Vitals (p75) |

Cardinalidade e SLI/burn rate: fora do foco do Sentry.

## 5. SLO e alertas

- **Alertas de issue** (novo erro, regressão, frequência) e **alertas de métrica** (taxa de erro, latência, crash-free) com ações (Slack, PagerDuty, e-mail).
- Erro novo após deploy (`alerting.md`, seção 11) é um caso de uso natural do Sentry.
- SLOs formais: em outro backend.
- **Como aplicar:** Terraform (provider `jianyuan/sentry`, mantido pela comunidade) para projetos e regras de alerta; ou API do Sentry — fora da v1 da skill.

## 6. Dashboards

Dashboards do Sentry (widgets de erros e performance); para o dashboard padrão de serviço, use o backend principal.

## 7. Custo e uso

Cobrança por **eventos de erro**, **spans/transactions**, replays e anexos; controle com `sampleRate`/`tracesSampleRate`, filtros (`beforeSend`, inbound filters) e quotas por projeto (spike protection).

## 8. Limites e armadilhas

- Dois SDKs (Sentry + OTel) instrumentando HTTP sem compartilhar o provider → spans e headers duplicados.
- `tracePropagationTargets` amplo → headers para terceiros.
- Sem upload de source maps/símbolos → stack traces inúteis.
- Usar o Sentry como único monitoramento de backend: faltam métricas de saturação e SLOs.
