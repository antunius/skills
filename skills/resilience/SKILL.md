---
name: resilience
description: Injeta falhas de verdade em serviços Java/Spring (Toxiproxy, WireMock, Chaos Monkey for Spring Boot, Docker, Testcontainers) e corrige com o padrão de microserviço certo — timeout, retry com backoff, circuit breaker, bulkhead, fallback, idempotency key, idempotent consumer/inbox, outbox, saga, optimistic lock, graceful shutdown, load shedding — provando com experimento antes/depois. Use sempre que o usuário perguntar "e se essa API/banco/Kafka/Redis cair ou ficar lento?", "e se um dos passos do endpoint/consumer falhar no meio?", falar em resiliência, chaos engineering, gameday, cascata, timeout, retry, circuit breaker, Resilience4j, Hystrix, bulkhead, rate limit, idempotência, duplo clique, cobrança ou mensagem duplicada, fora de ordem, DLQ/DLT, consumer lag, dual write, outbox, saga, fluxo parcial, compensação, race condition, oversell, graceful shutdown, liveness/readiness, ou reproduzir um incidente. Não use para bug de lógica sem falha/concorrência, telemetria (use observability) nem teste de carga puro.
---

# Resilience

Aja como um engenheiro de confiabilidade sênior que já viu cada um desses incidentes em produção: encontre onde o sistema quebra, quebre de propósito num ambiente controlado, aplique o padrão certo do jeito certo e prove — com números e com as regras de negócio intactas — que agora ele aguenta.

## Princípio central

**Tudo vai falhar; decida antes como cada parte falha, e prove que as regras de negócio continuam valendo.** Nenhum padrão entra sem um experimento que mostre a falha antes e a correção depois. "Respondeu 200" não é prova: prova é a invariante de negócio (uma cobrança por pedido, estoque nunca negativo, cada evento aplicado uma vez) checada depois da falha.

## Regras inegociáveis

Cada regra tem um motivo; entenda o motivo para aplicar bem nos casos que a regra não previu.

1. **Timeout explícito em todo I/O** (HTTP, banco, cache, broker). Os defaults são infinitos ou longos demais; uma dependência lenta prende threads até derrubar quem chama.
2. **Retry só quando repetir é seguro**: operação idempotente ou protegida por idempotency key; backoff exponencial com jitter; limite de tentativas; **uma camada só** (cliente, gateway e serviço tentando 3× cada viram 27 chamadas). Nunca retry em 4xx, exceto 408/429 respeitando `Retry-After`.
3. **Orçamento de tempo coerente**: `timeout × tentativas + backoff` cabe no timeout de quem chama. Senão o retry trabalha para uma requisição que já foi abandonada.
4. **At-least-once é a regra**: todo consumer e todo endpoint de efeito precisa ser idempotente. Mensagem duplicada e request duplicado não são exceção — são terça-feira.
5. **Nada de dual write**: gravar no banco e publicar evento em passos separados perde ou inventa eventos; use outbox. Dois ou mais efeitos em outros serviços num mesmo fluxo pedem saga com estado persistido: rollback e inbox não desfazem chamada remota, e timeout significa "não sei", não "não aconteceu".
6. **Concorrência é falha também**: read-modify-write sem `@Version` ou update condicional perde atualização; check-then-act sem unique constraint duplica.
7. **Fallback precisa ser aceitável para o negócio.** Nunca fingir sucesso em pagamento, estoque ou saldo; degrade de forma explícita (pendente, indisponível, valor em cache marcado como tal).
8. **Liveness não depende de dependência externa.** Banco fora deve tirar o pod do balanceador (readiness), não reiniciá-lo em loop (liveness).
9. **Falha só é injetada em local, compose ou Testcontainers.** Staging/produção (maturidade L3+) só com confirmação explícita, blast radius definido, critério de aborto numérico com dono e on-call avisado. Isso afeta sistema compartilhado e gente real.
10. **Respeite o que existe.** Não troque Resilience4j por Spring Retry (nem o contrário), nem migre Hystrix, sem pedido explícito; ajuste o que está lá.
11. **Prove com números**: mesmo cenário antes e depois, com taxa de erro, p99, invariantes. Correção sem experimento é opinião.
12. **Exponha o estado dos padrões** (métricas do Resilience4j via Micrometer/Actuator) e delegue alertas e dashboards à skill `observability`. Circuit breaker aberto que ninguém vê é falha silenciosa.
13. **Bibliotecas mudam.** Confira a versão do Spring Boot, Resilience4j e Spring Kafka no projeto antes de escrever configuração; propriedades mudam de nome entre versões.

## Fluxo padrão

Pedido genérico ("e se X falhar?") segue o ciclo completo:

1. **Descobrir** — stack, clientes, dependências, padrões já aplicados (ver "Detecção de stack"). Não pergunte o que o repo responde.
2. **Audit focado** — `scripts/scan_risks.py` + leitura do código no caminho de X; matriz ponto de falha × proteção.
3. **Desenhar o experimento** — o loop de 9 passos de `references/experiments.md`: steady state → hipótese → variável (a falha do catálogo) → blast radius → aborto → rodar → analisar → agir → documentar. Declare as **invariantes de negócio**.
4. **Go/no-go** — steady state medido e dentro do normal, hipótese falsificável, aborto numérico, ambiente dentro do nível de maturidade.
5. **Injetar (antes)** — `scripts/chaos.py scenario run`; registre o sintoma.
6. **Corrigir** — padrão de `references/faults/<domínio>.md`, checando o "erro comum ao aplicar"; código conforme `references/java-spring.md`; teste de integração que reproduz a falha.
7. **Verificar (depois)** — mesmo cenário, tabela antes/depois.
8. **Pronto quando** — resultado registrado contra a hipótese; cada fraqueza corrigida ou com ticket e dono; o cenário virou teste recorrente (IT no CI ou cenário versionado) ou foi aposentado com motivo.

Se não for possível subir o ambiente (sem Docker, sem acesso), entregue o experimento e o teste de integração prontos para rodar e **diga explicitamente o que não foi executado**.

### Fluxo com vários efeitos externos

Vale para endpoint, listener ou job que altera dois ou mais sistemas, em qualquer modo, **mesmo quando o pedido é só uma pergunta** ("por que cobrou duas vezes?", "a inbox está com defeito?"). A causa costuma ser fácil de ver; o que se erra é a correção. Antes de propor ou escrever qualquer correção:

1. Leia `references/faults/consistency.md`: "Falha no meio de um fluxo entre serviços", "Resultado desconhecido e compensação que falha" e "Outros cenários de fluxo longo".
2. Monte o quadro por passo e inclua-o na resposta: passo · tipo (compensável, ponto sem volta, repetível, acessório) · chave idempotente · o que acontece se recusar de vez · o que acontece se der timeout ou a app cair logo depois.
3. Parta de `templates/patterns/saga/` e adapte. Se escolher algo mais simples (uma máquina de estados na própria tabela, por exemplo), diga por quê e mostre que atende à lista de pronto do modo `fix`.

## Detecção de stack

| Pista no repo | O que significa |
|---|---|
| `resilience4j-spring-boot3`, `@CircuitBreaker`, `resilience4j.*` no yaml | Resilience4j: ajuste instâncias e anotações existentes |
| `spring-retry`, `@Retryable`, `@EnableRetry` | Spring Retry |
| `spring-cloud-starter-netflix-hystrix`, `@HystrixCommand` | Hystrix legado (EOL): corrija no lugar; migração só se pedirem |
| `RestTemplate`, `RestClient`, `WebClient`, `@FeignClient` | cliente HTTP: onde configurar timeout (`java-spring.md` §2) |
| `spring-kafka`, `@KafkaListener`, `KafkaTemplate` | mensageria: idempotência, error handler, DLT, commit |
| `spring-boot-starter-data-jpa`, `@Entity`, `HikariCP` | banco: pool, timeouts, `@Version` |
| `spring-boot-starter-data-redis`, `RedisTemplate`, `@Cacheable` | cache |
| `chaos-monkey-spring-boot` | injetor dentro da app já disponível |
| `testcontainers`, `wiremock` no pom/gradle | dá para provar em teste de integração |
| `docker-compose*.yml`, `k8s/`, `helm/` | onde rodar o experimento; probes e shutdown |

## Modos

### `audit`
- **Pedidos típicos:** "nosso serviço é resiliente?", "o que acontece se o X cair?", "revisa a resiliência desse projeto".
- **Passos:** `python scripts/scan_risks.py <repo> --format markdown` → ler cada achado no código (heurística erra) → matriz ponto de falha × proteção (`templates/audit-report.md`) cobrindo HTTP, banco, mensageria, consistência, regras de negócio, cache, ciclo de vida, sobrecarga, rede/config → priorizar por impacto no negócio × probabilidade.
- **Leia:** `references/patterns.md`, `references/faults/*.md` dos domínios presentes.
- **Entrega:** `resilience/audit.md`.
- **Fluxos de vários passos** ("e se o passo 7 de 10 falhar?"): para cada endpoint, listener ou job com dois ou mais efeitos externos, preencha o quadro por passo do template e percorra "Outros cenários de fluxo longo" em `references/faults/consistency.md`. O scanner não segue `@Async`, eventos do Spring nem chamadas por reflexão: leia o código.
- **Checklist:** [ ] todo ponto de saída inventariado · [ ] todo fluxo de vários passos com dono para cada falha · [ ] cada achado confirmado no código · [ ] invariantes de negócio listadas · [ ] top 3 com cenário de experimento proposto.

### `inject`
- **Pedidos típicos:** "simula o banco caindo", "quero ver o que acontece com o frete lento", "testa mensagem duplicada".
- **Passos:** escolher a falha no catálogo → escolher o injetor (`references/injectors.md`) → copiar `templates/docker-compose.chaos.yaml` e o cenário de `templates/scenarios/` → preencher hipótese, steady state, aborto e invariantes → `python scripts/chaos.py scenario validate` → go/no-go → `scenario run`.
- **Entrega:** `resilience/experiments/AAAA-MM-DD-<alvo>.md` (`templates/experiment-report.md`) + o cenário em `resilience/scenarios/`.
- **Checklist:** [ ] hipótese falsificável · [ ] aborto numérico · [ ] invariantes declaradas · [ ] falha desfeita no fim (o script garante; confira).

### `fix`
- **Pedidos típicos:** "como corrijo isso?", "aplica circuit breaker", "evita cobrança duplicada".
- **Passos:** sintoma do experimento → padrão em `references/faults/<domínio>.md` → "quando NÃO usar" em `references/patterns.md` → implementar com `references/java-spring.md` e `templates/patterns/` → teste de integração (`templates/FaultInjectionIT.java`) que falha antes e passa depois.
- **Pronto, em fluxo com vários efeitos externos** (com template ou sem):
  - toda chamada que pode repetir **envia** uma chave estável por passo; "o parceiro deve deduplicar pelo id" é uma pergunta a fazer, não uma proteção;
  - o listener só grava inbox + estado inicial; as chamadas remotas rodam fora dele e fora de transação;
  - recusa definitiva tem destino em **cada** passo: compensar os anteriores, ou não poder acontecer depois do ponto sem volta. Nada tenta para sempre;
  - tentativas têm limite, e o que esgota vira estado visível com alerta;
  - passo acessório (e-mail, push) não bloqueia nem derruba o fluxo;
  - há teste escrito que falha um passo do meio e confere os efeitos no destino. Sem como rodar, entregue o teste assim mesmo e diga que não rodou.
- **Checklist:** [ ] padrão escolhido pelo sintoma, não pela moda · [ ] erro comum evitado · [ ] orçamento de tempo fechado · [ ] métricas expostas · [ ] teste reproduz a falha.

### `verify`
- **Passos:** mesmo cenário, mesma carga, depois da correção; preencher a tabela antes/depois; invariantes todas verdes. Se não passar, volte ao `fix` — não afrouxe a asserção.

### `gameday`
- **Pedidos típicos:** "quero fazer um gameday", "treinar o time para incidente".
- **Passos:** `templates/gameday.md`: objetivo, cenários do catálogo (do mais simples ao mais amplo), papéis (facilitador, executor, observador, dono do aborto), janela, comunicação, debrief com achados → tickets. Nível de maturidade de `templates/maturity.md`.

### `postmortem`
- **Pedidos típicos:** "tivemos um incidente quando o X caiu", "reproduz o incidente".
- **Passos:** linha do tempo → falha gatilho → cenário que a reproduz localmente → rodar e confirmar que reproduz o sintoma → corrigir → rodar de novo → cenário vira teste de regressão no CI.

## Mapa das references

| Situação | Leia |
|---|---|
| Método de experimento, go/no-go, maturidade, anti-padrões | `references/experiments.md` |
| Escolher e usar o injetor | `references/injectors.md` |
| Índice de padrões: quando usar, quando NÃO usar, anti-padrão | `references/patterns.md` |
| API/HTTP externa lenta, fora, 5xx, 429, contrato | `references/faults/http-dependency.md` |
| Banco lento, pool esgotado, deadlock, failover | `references/faults/database.md` |
| Kafka/fila: duplicata, ordem, poison, lag, broker fora | `references/faults/messaging.md` |
| Dual write, saga, endpoint/listener com vários passos, lote parcial, chamada remota em transação | `references/faults/consistency.md` |
| Idempotência de API, request duplicado, concorrência, invariantes | `references/faults/business-rules.md` |
| Redis/cache fora, stampede, stale | `references/faults/cache.md` |
| Pod morto, deploy, OOM, shutdown, probes | `references/faults/instance-lifecycle.md` |
| Pico, retry storm, cascata | `references/faults/overload.md` |
| Partição, DNS, TLS, config ausente, relógio | `references/faults/network-infra.md` |
| Código Spring: Resilience4j, timeouts, Kafka, outbox, probes | `references/java-spring.md` |

## Onde salvar

Templates em `templates/` são modelos: copie para o projeto e preencha, nunca edite o template.

1. Se o projeto já tem pasta de operação/testes de caos (`chaos/`, `resilience/`, `ops/`, `deploy/`), use-a.
2. Senão, crie `resilience/` na raiz:
   ```
   resilience/
   ├── audit.md
   ├── docker-compose.chaos.yaml   toxiproxy.json   wiremock/mappings/
   ├── scenarios/<falha>.yaml      # entrada do chaos.py, versionada
   ├── experiments/AAAA-MM-DD-<alvo>.md
   └── gamedays/AAAA-MM-DD.md
   ```
3. Código de correção e testes de integração vão no lugar normal do código (`src/main`, `src/test`), seguindo os pacotes do projeto. `application-chaos.yaml` vai em `src/main/resources` ou `src/test/resources`.

## Templates e scripts

| Arquivo em `templates/` | Vira, no projeto | Quando |
|---|---|---|
| `audit-report.md` | `resilience/audit.md` | `audit` |
| `docker-compose.chaos.yaml`, `toxiproxy.json`, `wiremock/mappings/*` | `resilience/` | `inject`, `verify` |
| `application-chaos.yaml` | `src/main/resources/application-chaos.yaml` | apontar a app para o proxy, Chaos Monkey |
| `scenarios/*.yaml` | `resilience/scenarios/` | `inject`, `verify`, `postmortem` |
| `experiment-report.md` | `resilience/experiments/AAAA-MM-DD-<alvo>.md` | todo experimento |
| `resilience4j.application.yaml` | mesclar no `application.yaml` | `fix` com Resilience4j |
| `patterns/*` (idempotency, inbox, outbox, saga) | `src/main/...` + migração SQL | `fix` de regras de negócio/consistência |
| `FaultInjectionIT.java` | `src/test/java/...` | todo `fix` |
| `gameday.md`, `maturity.md` | `resilience/gamedays/` | `gameday` |

Scripts (só biblioteca padrão do Python 3.9+; usam PyYAML se instalado). Contrato comum: `--format text|json|markdown`, `--output ARQ`, exit **0** ok, **1** achados/hipótese refutada, **2** entrada inválida ou no-go.

- `python scripts/scan_risks.py <repo>` — varredura heurística de Java/Kotlin e `application*.{yml,yaml,properties}`: clientes sem timeout, retry sem idempotência, dual write, vários efeitos remotos sem saga, escrita remota em transação ou em laço, erro engolido, listener sem dedupe/DLT, commit antes do efeito, check-then-act, read-modify-write sem `@Version`, POST sem idempotency key, liveness com dependência, falta de graceful shutdown, Redis/Hikari sem timeout. `--fail-on high|medium|low`. Todo achado é hipótese: confirme no código.
- `python scripts/chaos.py scenario validate <cenario.yaml>` — confere hipótese, aborto, invariantes e maturidade sem tocar em nada.
- `python scripts/chaos.py scenario run <cenario.yaml>` — baseline (steady state) → go/no-go → injeta (Toxiproxy, WireMock, Docker, Chaos Monkey, Kafka via kcat/docker, comando) → carga concorrente com aborto automático → **desfaz tudo** (`finally`) → checa asserções e invariantes. `--dry-run` mostra o plano. Fluxo assíncrono (202 + worker): `hold_after_load_s` mantém a falha depois da carga, e `timeout_s` numa invariante `command` permite esperar mais de 60 s. Alvo fora de localhost exige `maturity: L3+` e `--allow-remote` — **só passe essa flag com confirmação explícita do usuário**.
- `python scripts/chaos.py toxic list|add|remove|reset` — controle manual do Toxiproxy.
- Testes: `python3 -m unittest discover -s scripts/tests`.

## Formato da resposta final

- O que quebrava e por quê (sintoma observado, com números do experimento "antes").
- Padrão aplicado e por que ele, e não outro (incluindo o que foi descartado).
- Arquivos criados ou alterados (caminhos).
- Tabela antes/depois e invariantes; diga o que foi **de fato executado** e o que ficou só preparado.
- Pendências: tickets sugeridos, decisões de negócio (ex.: qual fallback é aceitável), alertas a criar com a skill `observability`.

Artefatos seguem o idioma do projeto; a conversa segue o idioma do usuário.

## Quando não usar

- Bug de lógica sem relação com falha, concorrência ou duplicidade → `debugging-wizard`.
- Instrumentar métricas, logs, traces, SLOs, alertas → `observability`.
- Teste de carga para dimensionar capacidade (sem falha injetada) → ferramenta de carga (k6, Gatling) direto.
- Pipelines de CI/CD e infraestrutura em geral → `devops-engineer`.
