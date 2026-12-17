# Atributos (labels) em todos os sinais

Leia sempre que for decidir que atributos colocar em métricas, spans ou logs, ou criar o catálogo `observability/attributes.yaml`. As tabelas por protocolo (HTTP, gRPC, banco, fila, LLM) estão em `coverage.md`.

## Sumário
1. Resource attributes vs atributos do sinal
2. Cardinalidade por sinal
3. Conjunto por tipo de ponto (ver `coverage.md`)
4. Normalização
5. Atributos próprios
6. Consistência entre serviços: o catálogo
7. Baggage
8. Anti-patterns

## 1. Resource attributes vs atributos do sinal

**Resource attributes** identificam **quem emite** e são iguais em todos os sinais do processo. Configure uma vez, de preferência por variável de ambiente (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) e por detectores (`resourcedetection`/`k8sattributes` no Collector).

| Atributo | Exemplo | Obrigatório? |
|---|---|---|
| `service.name` | `checkout` | **sim** — sem ele, tudo vira `unknown_service` |
| `service.version` | `1.42.0` ou SHA do commit | sim — permite comparar deploys |
| `deployment.environment.name` | `production`, `staging` | sim — nunca misture ambientes |
| `service.namespace` | `payments` | recomendado (time/domínio) |
| `service.instance.id` | ID do pod/processo | gerado automaticamente; cuidado com churn (`cost-and-cardinality.md`) |
| `cloud.region`, `cloud.provider` | `sa-east-1` | via detector |
| `k8s.namespace.name`, `k8s.pod.name`, `k8s.deployment.name` | — | via `k8sattributes` |

### Quando você não controla a infra

Env vars e Collector são só formas de **entregar** os valores; quem monta o resource é o SDK, dentro do processo. Se o time de infra não define `OTEL_RESOURCE_ATTRIBUTES` nem roda `resourcedetection`/`k8sattributes`, não troque resource por label: suba um nível na lista abaixo até algum funcionar.

1. **No código, na inicialização do SDK** (resolve quase sempre). Monte o resource explicitamente e faça merge com os detectores — a sintaxe de cada SDK está no guia da linguagem em `languages/`.
   - `service.version`: gravado no build (git SHA via `ldflags`/build arg, `package.json`, `pom.xml`). Não depende de infra.
   - `deployment.environment.name`: mapeie a variável que o app já lê (`APP_ENV`, `NODE_ENV`, `SPRING_PROFILES_ACTIVE`, `RAILS_ENV`, `ASPNETCORE_ENVIRONMENT`). Sem valor, use `unknown` — nunca deixe ausente nem chute `production`.
   - `cloud.region`/`cloud.provider`: os resource detectors de nuvem (AWS EC2/ECS/EKS/Lambda, GCP, Azure) rodam **dentro do processo** e consultam o metadata endpoint; não precisam de Collector.
   - Se o valor puder vir de env var no futuro, leia a env var primeiro e use o valor do código só como padrão, para a infra poder sobrescrever sem deploy.
2. **O resource chega, mas o backend não mostra como label** (ex.: Prometheus sem `promote_resource_attributes`): os valores estão em `target_info`. Traga-os na query com join — receita em `backends/prometheus-grafana.md` (seção 3). Funciona sem mexer em infra; o custo é query mais verbosa.
3. **Último recurso: label constante em todas as métricas** — opção do exporter Prometheus que converte resource em labels constantes (Go: `WithResourceAsConstantLabels`; Collector: `resource_to_telemetry_conversion`) ou `const_labels` do client. Não aumenta cardinalidade (um valor por processo), mas duplica dado. Regras:
   - Use os **nomes semânticos** traduzidos (`deployment_environment_name`, `service_version`, `cloud_region`), nunca `env`, `region`, `version` inventados — assim, quando a infra passar a promover os atributos, queries e dashboards continuam iguais.
   - Registre como dívida (no catálogo `observability/attributes.yaml` ou num TODO com dono), não como padrão.

Nunca resolva isso com namespace no nome da métrica (`checkout_prod_requests`) nem com um label por métrica escolhido à mão — vira inconsistência entre serviços.

**Atributos do sinal** descrevem **o evento**: a rota, o status, o erro, o cliente. Variam por requisição.

## 2. Cardinalidade por sinal

Cada combinação distinta de atributos de métrica é uma série armazenada para sempre (enquanto ativa). Em spans e logs, um atributo a mais é só alguns bytes num evento. Por isso a regra muda por sinal:

| Atributo | Métrica | Span | Log | Motivo |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | ~9 valores |
| `http.route` (template) | ✅ | ✅ | ✅ | limitado ao número de rotas |
| `http.response.status_code` | ✅ | ✅ | ✅ | dezenas de valores |
| `error.type` (lista fechada) | ✅ | ✅ | ✅ | limitado por design (`errors.md`) |
| `server.address` (dependência) | ✅ | ✅ | ✅ | número de dependências |
| `url.path`, `url.full` | ❌ | ✅ | ✅ | ilimitado |
| `user.id`, `tenant.id`, `order.id` | ❌ | ✅ | ✅ | ilimitado — desejável em span/log |
| `session.id`, `request.id` | ❌ | ✅ | ✅ | ilimitado |
| `client.address` (IP) | ❌ | ✅ | ✅ | ilimitado; pode ser dado pessoal |
| `user_agent.original` | ❌ | ✅ | ✅ | ilimitado |
| `db.query.text` (parametrizada) | ❌ | ✅ | ❌ | grande; só no span |
| `exception.stacktrace` | ❌ | ✅ (evento) | ✅ | grande |
| `feature_flag.key` + variante | ⚠️ só se poucos flags | ✅ | ✅ | — |
| `tenant.tier` (`free`, `pro`, `enterprise`) | ✅ | ✅ | ✅ | limitado: forma de recortar sem cardinalidade |

Truque útil: quando precisar recortar uma métrica por algo de alta cardinalidade, use uma **versão limitada** (`tenant.tier` em vez de `tenant.id`, `http.response.status_code` em vez de mensagem de erro).

## 3. Conjunto por tipo de ponto

Os atributos obrigatórios para cada ponto de entrada/saída (HTTP servidor e cliente, gRPC, banco, mensageria, LLM), separados por sinal, estão nas tabelas de `coverage.md` (seção 4). Não repita aqui; use aquelas tabelas como fonte.

## 4. Normalização

- **Rota como template:** `/users/{id}`, nunca `/users/42`. Use o template do framework de roteamento. Sem rota casada (404 de scanner), deixe `http.route` **vazio** — nunca use o path como fallback.
- **`error.type` com valores fechados:** status code como string, classe da exceção, `timeout`, `_OTHER` (`errors.md`).
- **Status code cru:** `404`, não `4xx`. Agrupar por classe é trabalho da consulta; o inverso é impossível.
- **Método HTTP:** os padrões em maiúsculas; qualquer outro vira `_OTHER`.
- **Hosts e filas:** `server.address` com o host lógico (`api.stripe.com`), não IP nem URL com path. Nomes de fila/tópico com parte dinâmica (`orders-{tenant}`) precisam do template, não do nome concreto.
- **Valores booleanos e enums:** minúsculas e consistentes (`hit`/`miss`, não `HIT`/`Miss`/`true`).

## 5. Atributos próprios

1. Antes de criar, procure na semconv (`http.*`, `url.*`, `db.*`, `messaging.*`, `rpc.*`, `gen_ai.*`, `user.*`, `feature_flag.*`, `error.*`, `exception.*`). Não reinvente `http.status` se existe `http.response.status_code`.
2. Use namespace do domínio: `checkout.payment.method`, `checkout.cart.items_count`. Nunca o nome do serviço como prefixo.
3. Minúsculas, ponto como separador de namespace, `snake_case` dentro do componente.
4. Documente no catálogo (seção 6): significado, valores permitidos, onde pode ir.

## 6. Consistência entre serviços: o catálogo

O mesmo conceito precisa ter o mesmo nome e os mesmos valores em todos os serviços; senão dashboards e queries quebram nas fronteiras. Mantenha `observability/attributes.yaml` no projeto (template em `templates/attributes.yaml`):

```yaml
attributes:
  checkout.payment.method:
    description: Meio de pagamento escolhido
    type: string
    values: [card, pix, boleto, wallet]
    allowed_in: [metric, span, log]
  tenant.id:
    description: Identificador do cliente
    type: string
    allowed_in: [span, log]        # nunca em métrica
    pii: false
```

O `scripts/lint_metrics.py` lê esse arquivo e acusa atributo de métrica fora do catálogo, valor fora da lista e atributo proibido em métrica.

## 7. Baggage

Baggage propaga pares chave-valor junto com o contexto do trace para **todos** os serviços seguintes, inclusive terceiros se você propagar para eles.

Use para: contexto de negócio que serviços abaixo precisam como atributo (`tenant.tier`, `synthetic=true` para tráfego de teste).

Não use para:
- dados sensíveis (vai em header, para todo mundo, e aparece em logs de proxy);
- valores grandes (cada requisição carrega o header);
- substituir parâmetros de API.

Baggage **não** vira atributo sozinho: copie explicitamente para o span/log onde precisar (há processors de span que fazem isso).

## 8. Anti-patterns

Detalhe em `anti-patterns.md`: `ATR-01` (path cru em `http.route`), `ATR-02` (`error.type` aberto), `ATR-03` (nomes inconsistentes entre serviços), `ATR-04` (atributo próprio que duplica a semconv), `MET-01` (alta cardinalidade em métrica).
