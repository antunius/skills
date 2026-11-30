# LLM e agentes

Leia em qualquer modo quando a `coverage.md` encontrar chamadas a provedores de LLM (OpenAI, Anthropic, Google, Bedrock, Azure OpenAI, modelos self-hosted) ou frameworks de agentes. Objetivo: desempenho, custo, confiabilidade do provedor e qualidade das respostas, sem vazar dados.

A semconv de GenAI (`gen_ai.*`) ainda evolui rápido; confira a versão suportada pela instrumentação em uso.

## Sumário
1. Métricas
2. Confiabilidade do provedor
3. Traces de agente
4. Qualidade
5. Privacidade
6. Custo
7. SLIs
8. Instrumentação
9. Anti-patterns

## 1. Métricas

| Métrica | Nome | Atributos |
|---|---|---|
| Duração da chamada | `gen_ai.client.operation.duration` (unit `s`) | `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.operation.name`, `error.type` |
| Tokens | `gen_ai.client.token.usage` (unit `{token}`) | os acima + `gen_ai.token.type` (`input`/`output`) |
| **Tempo até o primeiro token** (streaming) | do lado cliente, se a versão da semconv não tiver métrica equivalente, crie no namespace do domínio — ex.: `assistant.llm.time_to_first_token` (unit `s`) — **não** invente nomes em `gen_ai.*` | provedor, modelo |
| Custo estimado | `assistant.llm.cost` (unit da moeda, ex.: `USD`) — counter | provedor, modelo, feature |
| Cache | acerto de cache de prompt (tokens em cache, se o provedor informa) e de cache semântico próprio | `cache.result` |

Em streaming, a duração total sozinha engana: o usuário sente o **primeiro token**. Meça os dois.

## 2. Confiabilidade do provedor

- **429 / limite de taxa e de tokens:** `error.type="429"`, métrica própria; costuma pedir alerta (cota) — ver `errors.md`.
- **Timeouts** e erros 5xx por provedor e modelo.
- **Fallback entre modelos/provedores** como métrica própria (`assistant.llm.fallback` com motivo) — a requisição "deu certo", mas com outro modelo.
- **Retries:** span por tentativa, como em `errors.md`.
- **Respostas truncadas** (limite de tokens atingido, `finish_reason=length`) e **recusas** como atributos/contadores.

## 3. Traces de agente

- **Span por chamada de modelo** (`CLIENT`, atributos `gen_ai.*`: provedor, modelo pedido e respondido, tokens, `finish_reason`).
- **Span por tool call** (`execute_tool` na semconv): nome da ferramenta, sucesso/erro, duração.
- **Span por etapa do agente** (planejar, agir, refletir) agrupando as chamadas.
- Atributos do agente: número de passos por execução, ferramenta mais usada, **loops** (mesma tool chamada N vezes) — limite e alerte.
- Spans de retrieval (RAG): consulta ao vetor, número de documentos, duração — sem o conteúdo.

## 4. Qualidade

Métricas de negócio (não `error.type`):

- **Feedback do usuário** (polegar para cima/baixo, edição da resposta);
- **Notas de avaliação** (evals online por amostragem, com outro modelo ou regras; offline por dataset);
- **Recusas**, respostas vazias ou truncadas;
- **Versão do modelo e do prompt** como atributos **limitados** (`assistant.prompt.version="v12"`), para comparar versões como deploys.

## 5. Privacidade

- **Prompt e resposta só com opt-in**, nunca por padrão. Contêm dados pessoais, segredos colados pelo usuário e propriedade intelectual. As instrumentações oficiais costumam ter uma variável para captura de conteúdo desligada por padrão (o nome varia por linguagem/biblioteca — confira em `languages/`).
- Quando habilitado: **redação de PII**, **retenção curta**, acesso restrito, preferencialmente como evento/log separado do span (que vai para muitos lugares).
- **Nunca em métrica.**
- Embeddings e documentos recuperados também podem conter dados sensíveis.

## 6. Custo

- **Custo por requisição** = tokens de entrada × preço + tokens de saída × preço (+ cache, se aplicável). Mantenha a tabela de preços em configuração versionada (preços mudam); a métrica de custo é estimativa.
- Atribua por **feature** e por **modelo** (métrica) e por **tenant/usuário** (**só em span/log**, nunca em métrica — alta cardinalidade).
- **Alerta de gasto anormal:** custo por hora acima de N× a média, ou orçamento diário perto do fim (ticket; page se houver risco de corte pelo provedor).

## 7. SLIs

- **Latência:** tempo até o primeiro token abaixo do limite (ex.: 95% em < 2 s).
- **Disponibilidade:** chamadas bem-sucedidas (incluindo via fallback) ÷ chamadas.
- **Qualidade mínima:** proporção de respostas com nota/feedback acima do limite (SLI de qualidade, revisado com mais calma que os técnicos).

Como montar o SLO: `slo.md`.

## 8. Instrumentação

- Prefira **instrumentação OTel oficial** (pacotes `opentelemetry-instrumentation-*` para os SDKs dos provedores, quando houver) ou as integrações nativas dos frameworks de agentes que emitem `gen_ai.*`.
- Ferramentas especializadas de observabilidade de LLM existem (algumas compatíveis com OTel): respeite a que o projeto já usa.
- Sem instrumentação disponível: envolva o cliente do provedor num wrapper que cria o span, registra tokens (da resposta), custo e erros.

```
# pseudocódigo de wrapper
with tracer.start_span(f"chat {model}", kind=CLIENT) as span:
    span.set_attributes({"gen_ai.provider.name": provider, "gen_ai.request.model": model,
                         "gen_ai.operation.name": "chat"})
    t0 = now(); first = None
    for chunk in client.stream(...):
        if first is None: first = now(); ttft.record(first - t0, attrs)
        ...
    usage = response.usage
    tokens.record(usage.input_tokens,  {**attrs, "gen_ai.token.type": "input"})
    tokens.record(usage.output_tokens, {**attrs, "gen_ai.token.type": "output"})
    span.set_attributes({"gen_ai.usage.input_tokens": usage.input_tokens,
                         "gen_ai.usage.output_tokens": usage.output_tokens,
                         "gen_ai.response.finish_reasons": [response.finish_reason]})
```

## 9. Anti-patterns

Detalhe em `anti-patterns.md`: `LLM-01` (prompt logado por padrão), `LLM-02` (custo sem atribuição), `LLM-03` (429 do provedor ignorado), `MET-01` (usuário/tenant como label de métrica de custo).
