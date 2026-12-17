# Runbook: <NomeDoAlerta>

| | |
|---|---|
| **Alerta** | `<NomeDoAlerta>` (regra em `observability/alerts/<arquivo>`) |
| **Severidade** | <page \| ticket> |
| **Dono** | <time> · escala: <link da escala de plantão> |
| **SLO relacionado** | <`observability/slo/<jornada>.yaml`> — meta <99,5%> em 28 dias |
| **Dashboard** | <link> |
| **Última revisão** | <AAAA-MM-DD> por <nome> |

## O que significa

<Uma frase para quem nunca viu este alerta. Ex.: "O checkout está falhando para mais de 7% das requisições
há pelo menos 1 hora e continua falhando nos últimos 5 minutos — nesse ritmo, o error budget do mês acaba em ~2 dias.">

## Impacto no usuário

<Quem é afetado e como. Ex.: "Clientes não conseguem finalizar compras; parte vê erro 500 no pagamento.">

## Primeiras checagens (5 minutos)

1. **Dashboard do serviço** (<link>): a taxa de erro é de um `error.type` só ou de vários? Começou junto com um deploy (marcação azul)?
2. **Dependências** (painel "RED das dependências"): alguma dependência crítica com erro ou latência alta?
3. **Traces de exemplo** (<link para o Explore/Tempo com filtro `status=error` e rota>): onde o erro nasce?
4. **Logs** (<link com filtro `service_name` + `severity=ERROR`>): mensagem e `error.type` predominantes.

## Hipóteses comuns → ação

| Sinal | Provável causa | Ação |
|---|---|---|
| Começou num deploy | regressão | rollback (<comando/link>) |
| `error.type` = `503` da dependência X | X fora ou degradada | ver status de X; ativar fallback/flag <nome> |
| `error.type` = `timeout` + latência do banco alta | banco saturado | ver dashboard do banco; <ação> |
| Só um `tenant.tier`/região | problema localizado | <ação> |

## Mitigação

- <Rollback: comando ou link do pipeline>
- <Desligar feature flag: nome e onde>
- <Escalar réplicas / failover: comando>

## Escalonamento

- Sem melhora em <15> minutos → <secundário / time da dependência / gestor>.
- Incidente com impacto amplo → <processo de incidente, canal>.

## Histórico

| Data | Causa | Ação | Postmortem |
|---|---|---|---|
| <AAAA-MM-DD> | <…> | <…> | <link> |
