# Audit de observabilidade — <serviço/projeto>

> Gerado pela skill `observability` (modo `audit`). Salvar em `observability/audits/<AAAA-MM-DD>.md`.
> Data: <AAAA-MM-DD> · Escopo: <repositório, serviços, configs analisadas> · Catálogo: `references/anti-patterns.md`

## Resumo

| Severidade | Achados |
|---|---:|
| crítico | <n> |
| alto | <n> |
| médio | <n> |
| baixo | <n> |

**Corrigir primeiro:**
1. <ID — achado — por que é o mais urgente>
2. <…>
3. <…>

**Não verificado:** <ex.: métricas sem uso (`CST-01`) — sem acesso ao backend; cardinalidade real — estimada pelo código>

## Achados

### Crítico

| ID | Onde | Achado | Correção |
|---|---|---|---|
| `MET-01` | `src/orders/metrics.go:42` | `orders_created_total` com label `user_id` | trocar por `tenant.tier`; `user.id` só no span |

### Alto

| ID | Onde | Achado | Correção |
|---|---|---|---|
| | | | |

### Médio

| ID | Onde | Achado | Correção |
|---|---|---|---|
| | | | |

### Baixo

| ID | Onde | Achado | Correção |
|---|---|---|---|
| | | | |

## Cobertura

Matriz atualizada em [`../coverage.md`](../coverage.md). Lacunas principais:

| Ponto | Lacuna | Correção |
|---|---|---|
| | | |

## Comparação com o audit anterior

<Link para o audit anterior; achados resolvidos, novos e persistentes.>

## Próximos passos

- [ ] <correção — responsável — prazo>
