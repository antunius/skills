# Alertas e runbooks

Leia nos modos `alerts`, `slo` e `audit`. Objetivo: alertas que acordam alguém só quando o usuário está sendo afetado e há uma ação a tomar — cada alerta com dono e runbook.

## Sumário
1. Princípios
2. Severidades
3. Burn rate com duas janelas
4. Alertas por causa que continuam válidos
5. Alertas de ausência
6. Anatomia da regra
7. Runbook
8. Redução de ruído
9. Roteamento e dono
10. Higiene
11. Deploy
12. Health checks e synthetic
13. Testar
14. Como aplicar
15. Idioma
16. Incidentes
17. Anti-patterns

## 1. Princípios

- **Sintoma, não causa.** Alerte no que o usuário sente (erro, lentidão, dado velho). CPU a 90% pode ser saudável; checkout falhando nunca é.
- Todo **page** (alerta que acorda alguém) precisa ser:
  - **acionável** — existe algo a fazer agora;
  - **urgente** — não pode esperar o dia útil;
  - **real** — afeta usuários ou vai afetar em breve.
- Nada de alerta "só para saber" indo para o plantão. Informação vai para dashboard; o resto vira ticket.

## 2. Severidades

| Nível | Significado | Exemplos |
|---|---|---|
| **page** | acorda alguém agora | burn rate rápido, serviço fora do ar, disco enchendo em horas |
| **ticket** | resolver no próximo dia útil | budget sendo consumido devagar, certificado vencendo em 14 dias, DLQ com mensagens |
| **info** | só no dashboard, sem notificar | tendências, capacidade |

## 3. Burn rate com duas janelas

A forma recomendada de alertar sobre SLO. Cada alerta exige que **as duas janelas** estejam acima do limite:

| Burn rate | Janela longa | Janela curta | Budget consumido (janela de 30 dias) | Ação |
|---|---|---|---|---|
| 14,4× | 1h | 5m | 2% | page |
| 6× | 6h | 30m | 5% | page |
| 1× | 3d | 6h | 10% | ticket |

- **Por que duas janelas:** a longa garante que o problema é significativo (um pico de 1 minuto não acorda ninguém); a curta faz o alerta **desligar logo** depois que o problema é resolvido, em vez de ficar disparado por uma hora.
- **Fórmula:** dispara quando `taxa_de_erro(janela_longa) > B × (1 − SLO)` **e** `taxa_de_erro(janela_curta) > B × (1 − SLO)`, onde B é o burn rate da linha. Com SLO 99,9% e B = 14,4: taxa de erro > 1,44% nas duas janelas.
- Budget consumido = `B × janela_longa ÷ período do SLO` (14,4 × 1h ÷ 720h = 2%). Com janela de 28 dias os números mudam pouco.
- Gere as regras **a partir do `slo.yaml`** (Sloth/Pyrra ou função de SLO do fornecedor — `slo.md`). SLO provisório → todas como ticket.
- O mesmo vale para SLIs de latência: "taxa de erro" vira "proporção de requisições acima do limite".

## 4. Alertas por causa que continuam válidos

Só quando a falha é **iminente e previsível** e ainda não aparece no sintoma:

| Alerta | Condição | Severidade típica |
|---|---|---|
| Disco/volume enchendo | **previsão** de encher em N horas (regressão linear), não limite fixo de 80% | page se < 4h; ticket se < 3 dias |
| Certificado TLS vencendo | expira em < 14 dias / < 3 dias | ticket / page |
| Cota ou limite de API perto do fim | > 80% da cota | ticket |
| Atraso de consumo crescendo | idade da mensagem mais antiga acima do limite e subindo | page se jornada crítica |
| DLQ com mensagens | taxa de entrada > 0 | ticket (page se volume alto) |
| Backup falhou | último backup bem-sucedido > 26h | ticket |
| Pool de conexões saturado | espera por conexão > 0 sustentada | ticket (vira sintoma rápido) |

## 5. Alertas de ausência

O silêncio é o modo de falha mais difícil de perceber.

- **Telemetria parou de chegar** (`ALR-09`) de um serviço que deveria estar emitindo (`absent()` ou equivalente) → ticket/page conforme criticidade.
- **Job agendado que não rodou:** `agora − último sucesso > intervalo × N` (`async-and-batch.md`).
- **Watchdog:** um alerta **sempre disparado** de propósito, roteado para um serviço de "dead man's switch"; se ele **parar** de chegar, o pipeline de alertas está quebrado.

## 6. Anatomia da regra

```yaml
- alert: CheckoutErrorBudgetBurnFast
  expr: <burn rate 1h E burn rate 5m acima de 14.4 × (1 − SLO) E volume mínimo>
  for: 2m
  labels:
    severity: page
    team: payments
    service: checkout
    env: production
  annotations:
    summary: "Checkout consumindo o error budget 14x mais rápido que o normal"
    description: "Taxa de erro de {{ $value | humanizePercentage }} na última hora (SLO 99,5%)."
    runbook_url: "https://…/observability/runbooks/checkout-availability.md"
    dashboard_url: "https://…/d/checkout-overview"
```

- `for`: tempo mínimo com a condição verdadeira antes de disparar — evita flapping. Curto (1–5 min) para page de burn rate; mais longo para ticket.
- `description` com os **valores atuais**, não só "está alto".
- Template completo: `templates/alert-rules.yaml`.

## 7. Runbook

Um por alerta, em `observability/runbooks/`, linkado na regra. Template: `templates/runbook.md`.

1. **O que significa** — em uma frase, para quem nunca viu o alerta.
2. **Impacto no usuário** — quem é afetado e como.
3. **Primeiras checagens** — links para o dashboard, a query, o trace de exemplo; o que olhar em cada um.
4. **Hipóteses comuns → ação** — "se o erro é `503` da dependência X → …".
5. **Mitigação** — rollback, desligar feature flag, escalar, failover.
6. **Escalonamento** — para quem, quando.
7. **Histórico** — data, causa, ação de cada ocorrência.
8. **Última revisão** — data.

## 8. Redução de ruído

- **Agrupamento:** alertas do mesmo serviço/incidente numa notificação só.
- **Inibição:** dependência fora suprime os alertas dos serviços que dependem dela (banco caiu → não mande 15 alertas de serviços).
- **Deduplicação** entre réplicas/regiões.
- **Silêncio programado** durante manutenção.
- **`for` e histerese** contra flapping (liga-desliga).
- **Taxa, não contagem.**
- **Volume mínimo de tráfego — obrigatório** nos alertas de taxa de erro e burn rate: acrescente à condição "e o número de eventos na janela > N" (configurável por serviço). Uma falha em uma requisição às 3h não é "100% de erro".

## 9. Roteamento e dono

- O label `team` decide o destino (escala de plantão, canal).
- Todo alerta tem um time dono; **nunca** mande para um canal genérico sem dono.
- Escalonamento definido (primário → secundário → gestor).
- **Chat (Teams, Slack, Google Chat)** serve para ticket e info, ou como cópia de um page — **não** como único destino de page, porque não acorda ninguém. Microsoft Teams: use webhooks de **Workflows** (os Office 365 Connectors foram aposentados); passo a passo no Grafana em `backends/prometheus-grafana.md`, passo 4b. Outros backends têm integração própria com Teams (ver `backends/`).
- A skill **gera regras e labels de roteamento**; só configura rotas e escalas (Alertmanager, PagerDuty, Opsgenie, ferramenta do fornecedor) se o projeto **já tiver** essa ferramenta configurada.

## 10. Higiene

Acompanhe:
- alertas por semana de plantão (mais de ~2 pages por turno é sinal de excesso);
- % de alertas que geraram ação (os que nunca geram ação: apague ou rebaixe);
- tempo até alguém reconhecer o alerta.

Revise a cada trimestre e depois de cada incidente: **os alertas detectaram antes do usuário?** Se não, ajuste; se dispararam 20 alertas, agrupe.

## 11. Deploy

- Alerta (ticket ou page conforme volume) quando aparece um **`error.type` novo** depois de um deploy.
- Em canary, compare a versão nova com a estável (taxa de erro e latência por `service.version`) e interrompa automaticamente se piorar.
- Marque deploys nos dashboards (`dashboards.md`).

## 12. Health checks e synthetic

- **Liveness:** o processo está vivo e não travado. **Nunca checa dependências** — senão o orquestrador reinicia todos os pods quando o banco cai, piorando tudo.
- **Readiness:** pode receber tráfego agora (aqueceu, conectou). Pode checar dependências essenciais.
- **Checagem de dependências:** endpoint separado para diagnóstico, não para o orquestrador.
- Health checks **não são alerta de page** por si só; o sintoma (SLO) é.
- **Synthetic monitoring:** requisições roteirizadas de fora (várias regiões) para jornadas críticas — detecta indisponibilidade mesmo sem tráfego real e cobre serviços de pouco tráfego (`frontend-mobile.md`). Exclua do SLI de usuários reais.

## 13. Testar

- **Testes unitários das regras:** `promtool test rules` (ou equivalente do fornecedor) com casos "dispara" e "não dispara", incluindo pouco tráfego. Template: `templates/alert-rules.test.yaml`.
- **Simulação em staging:** injete o erro e confira que o alerta dispara e desliga.
- **Confirme que a notificação chega** no destino certo.

## 14. Como aplicar

1. **Como código (padrão):** os arquivos em `observability/alerts/` aplicados pelo pipeline do projeto — provisioning de alerting do Grafana, Terraform (`grafana_rule_group`, `datadog_monitor`, …) ou arquivos de regras do Prometheus/Mimir/Loki.
2. **API direta, com confirmação:** `scripts/grafana_apply.py` (ou MCP do Grafana, se configurado). **Dry-run sempre primeiro**, mostre o diff, peça confirmação explícita, token só por variável de ambiente, UID estável. Os demais fornecedores usam Terraform na v1.

Detalhes por backend, incluindo as três formas de alerta no Grafana: `backends/<fornecedor>.md`. **Grafana:** o passo a passo completo (regra, contact point, notification policy, provisioning por arquivo, Terraform, API e verificação) está em `backends/prometheus-grafana.md`, seção 5.1.

## 15. Idioma

Alertas e runbooks seguem o idioma do projeto; na dúvida, inglês (idioma das ferramentas de plantão).

## 16. Incidentes

Processo de incidente e postmortem estão fora do escopo; o essencial para esta skill: depois de cada incidente, registre no histórico do runbook e revise se os alertas e o SLI capturaram o problema.

## 17. Anti-patterns

Detalhe em `anti-patterns.md`: `ALR-01` (page por causa, ex.: CPU > 80%), `ALR-02` (sem runbook ou sem dono), `ALR-03` (flapping), `ALR-04` (sem volume mínimo de tráfego), `ALR-05` (um incidente gerando dezenas de alertas), `ALR-06` (job que não rodou sem alerta de ausência), `ALR-07` (webhook legado do Teams), `ALR-08` (page só para chat), `ALR-09` (serviço sem alerta de ausência), `ASY-03` (DLQ sem alerta).
