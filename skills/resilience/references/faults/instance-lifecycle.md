# Falhas de ciclo de vida da instância

Instâncias morrem o tempo todo por motivos normais: deploy, autoscaling, node drenado, OOM, preempção. Cada uma dessas mortes acontece com requisições em andamento, mensagens a meio caminho e conexões abertas. O serviço resiliente trata "fui desligado" como evento comum: termina o que pode, sai do balanceador antes de parar e deixa o resto seguro para ser refeito. Configuração base em `java-spring.md` §8. Os cenários usam `docker` com `when: during` para atingir a carga no meio.

## Pod morto no meio da requisição (SIGKILL / crash)

**Sintoma:** rajada de `connection reset`/502 no gateway na hora do crash; operações que o cliente vê como falha mas que foram parcialmente aplicadas; mensagens reprocessadas depois do restart.

**Como injetar:**
```yaml
faults:
  - type: docker
    action: kill
    container: app
    signal: KILL
    when: during
    delay_s: 3
load: {method: POST, path: /pedidos, body: {clienteId: c-1, carrinhoId: car-5, valor: 100}, requests: 200, concurrency: 20, retries: 2, idempotency_key: same}
invariants:
  - name: um pedido por carrinho mesmo com o crash e o retry
    sql: "select count(*) from pedido where carrinho_id = 'car-5'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**O que quebra sem proteção:** requisição morta depois do commit e antes da resposta: o cliente refaz e duplica; fluxo em várias etapas parado no meio (estado intermediário sem dono); trabalho em memória (`@Async`, fila interna, buffer) perdido para sempre.

**Padrão correto:** SIGKILL não tem tratamento possível, então o desenho precisa tolerar: requisições de efeito idempotentes para o retry (`business-rules.md`); transações curtas e um commit por passo, com estado explícito (`consistency.md`); statelessness: nada que importa só em memória (fila interna → tabela/Kafka, sessão → store externo); consumer Kafka idempotente (o lote não comitado volta).

**Erro comum ao aplicar:** `@Async` para "responder rápido" com o trabalho só em memória; cache local como fonte de verdade; idempotência que guarda a chave em memória.

**Como verificar:** invariante de unicidade; nenhum estado intermediário órfão depois de um tempo T (`consistency.md`); após o `start`, lag do consumer volta a 0 e a invariante de efeito único vale.

## Deploy / rolling restart (SIGTERM)

**Sintoma:** pico de 502/503 a cada deploy; conexões recusadas por 1–2 s; `Connection reset` em requisições longas; "deploy só no fim da tarde porque dá erro".

**Como injetar:** SIGTERM durante a carga; com o compose rodando duas réplicas atrás de um proxy/LB, simula o rolling.
```yaml
faults:
  - type: docker
    action: signal
    signal: TERM
    container: app-1
    when: during
    delay_s: 3
load: {method: GET, path: /pedidos/p-1, requests: 1000, concurrency: 30}
assertions: {max_error_rate: 0.0}
```

**O que quebra sem proteção:** sem `server.shutdown=graceful`, o Tomcat fecha conexões em andamento imediatamente; mesmo com graceful, o balanceador continua mandando tráfego por alguns segundos depois do SIGTERM (o Kubernetes remove o endpoint em paralelo, não antes).

**Padrão correto:** `server.shutdown: graceful` + `spring.lifecycle.timeout-per-shutdown-phase` ≥ p99 da requisição mais longa; no SIGTERM o Spring muda readiness para `REFUSING_TRAFFIC`; `preStop: sleep 5–10` para o endpoint sair do Service antes de o Tomcat parar de aceitar; `terminationGracePeriodSeconds` > `preStop` + `timeout-per-shutdown-phase`; deployment com `maxUnavailable: 0`, `maxSurge: 1`; `PodDisruptionBudget` para drenagem de node não derrubar todas as réplicas.

**Erro comum ao aplicar:** `terminationGracePeriodSeconds: 30` (padrão) com `timeout-per-shutdown-phase: 30s` + `preStop` de 10 s (o kubelet manda SIGKILL no meio do drain); consumer Kafka ou `@Scheduled` longo sem respeitar o shutdown; esquecer o `preStop` achando que o graceful resolve sozinho.

**Como verificar:** `assertions.max_error_rate: 0` atravessando o SIGTERM com duas réplicas; logs mostram "Commencing graceful shutdown" e "Graceful shutdown complete" antes do fim do processo.

## SIGTERM ignorado

**Sintoma:** todo deploy demora exatamente o grace period (10 s no Docker, 30 s no Kubernetes) e termina com exit code 137; graceful shutdown configurado mas nunca roda (nenhum log de shutdown).

**Como injetar:** o mesmo `signal: TERM` acima, observando o tempo até o contêiner parar e o exit code (`docker inspect -f '{{.State.ExitCode}}' app-1`).

**O que quebra sem proteção:** a JVM não é PID 1. `ENTRYPOINT java -jar app.jar` em **shell form** (ou `sh -c "java …"`, script de entrada sem `exec`) faz o `sh` virar PID 1, e ele não repassa o SIGTERM: o Spring nunca sabe que vai morrer e leva SIGKILL.

**Padrão correto:** `ENTRYPOINT ["java", "-jar", "/app.jar"]` (exec form) ou `exec java …` no script; com processos filhos, `tini`/`docker run --init`. Imagens geradas pelo `spring-boot:build-image` (Buildpacks) já tratam isso.

**Erro comum ao aplicar:** consertar o Dockerfile e manter um script de entrada que faz `java … &` e `wait`; script de entrada com `exec java … | tee app.log` (o pipe mantém o shell como PID 1 e o sinal não chega à JVM).

**Como verificar:** depois do SIGTERM, o contêiner termina em < grace period com exit code 143 (SIGTERM tratado) e o log de graceful shutdown aparece.

## OOM

**Sintoma:** contêiner reinicia com exit code 137 e `OOMKilled: true` sem `OutOfMemoryError` no log (o kernel matou antes da JVM perceber); ou `OutOfMemoryError: Java heap space` seguido de comportamento errático (threads mortas, consumer parado mas pod "saudável").

**Como injetar:** limite de memória baixo + carga que aloca (relatório, upload, listagem sem paginação), ou Chaos Monkey `memoryActive`.
```yaml
faults:
  - type: docker
    action: limit
    container: app
    memory: 384m
    restore_memory: 1g
load: {method: GET, path: /relatorios/vendas?periodo=ano, requests: 20, concurrency: 5, client_timeout_s: 30}
```

**O que quebra sem proteção:** `-Xmx` fixo maior que o limite do contêiner, ou heap sem limite explícito somado a metaspace/threads/buffers diretos: o kernel mata o processo; listagem sem paginação carrega a tabela inteira.

**Padrão correto:** `-XX:MaxRAMPercentage=70–75` (deixa espaço para não-heap) em vez de `-Xmx` fixo; `-XX:+ExitOnOutOfMemoryError` para a JVM sair limpa em vez de continuar meio viva (o orquestrador reinicia); paginação/streaming em consultas grandes; limite de tamanho de upload e de payload; bulkhead nas rotas pesadas.

**Erro comum ao aplicar:** aumentar o limite de memória sem achar o vazamento; `-XX:+HeapDumpOnOutOfMemoryError` gravando dump em disco efêmero do tamanho do heap (disco cheio é a próxima falha).

**Como verificar:** com o limite, a rota pesada falha com 503/413 controlado e o resto do serviço segue no baseline; nenhum exit 137.

## Startup lento

**Sintoma:** pod em `CrashLoopBackOff` em ambiente mais lento ou sob carga: liveness mata a app antes de ela terminar de subir; ou tráfego chega antes do warm-up (primeiros segundos com p99 alto).

**Como injetar:** limitar CPU durante o start (`docker update --cpus 0.3` antes do `restart`).
```yaml
faults:
  - type: docker
    action: limit
    container: app
    cpus: "0.3"
    restore_cpus: "2"
  - type: docker
    action: restart
    container: app
```

**O que quebra sem proteção:** `livenessProbe` com `initialDelaySeconds` calibrado na máquina do dev; readiness verdadeira antes de caches, pools e consumidores estarem prontos.

**Padrão correto:** `startupProbe` (liveness e readiness só começam depois dela) com `failureThreshold × periodSeconds` ≥ pior start medido; readiness só `UP` depois do `ApplicationReadyEvent` (padrão do Spring com probes habilitados) e de warm-ups necessários; `minReadySeconds` no deployment.

**Erro comum ao aplicar:** "resolver" aumentando `initialDelaySeconds` da liveness para 5 min (também atrasa detectar travamento real); warm-up pesado na thread principal sem limite de tempo.

**Como verificar:** com CPU limitada, a app sobe sem reinício; primeira requisição só chega com readiness `UP`.

## Liveness ≠ readiness

**Sintoma:** banco fica fora 1 minuto e **todos** os pods reiniciam em loop; quando o banco volta, nenhum pod está pronto e o serviço demora minutos para voltar.

**Como injetar:** derrubar a dependência e observar `RestartCount` dos contêineres.
```yaml
faults:
  - type: proxy-down
    proxy: postgres
hold_s: 90
invariants:
  - name: app não reiniciou por causa do banco
    command: "docker inspect -f '{{.RestartCount}}' app"
    expect: 0
```

**O que quebra sem proteção:** liveness incluindo `db`/`redis`/`kafka` (o padrão antigo `/actuator/health` como liveness inclui tudo).

**Padrão correto:** `management.endpoint.health.group.liveness.include: livenessState` e readiness com as dependências essenciais (`java-spring.md` §8); liveness falha só quando a app está irrecuperável (deadlock interno, `LivenessState.BROKEN` publicado pela própria app).

**Erro comum ao aplicar:** readiness incluindo dependência **opcional** (Redis de cache fora tira todos os pods do balanceador); probe apontando para `/actuator/health` em vez de `/actuator/health/liveness`.

**Como verificar:** invariante de restart = 0; readiness vira `OUT_OF_SERVICE` durante a falha e volta `UP` sozinha após o `finally`.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Kill no meio da requisição | `docker kill` durante | idempotência + estado explícito + stateless | trabalho só em memória (`@Async`) |
| Deploy / rolling | `docker signal TERM` durante | graceful shutdown + `preStop` + grace period coerente + PDB | grace period menor que o drain |
| SIGTERM ignorado | `signal TERM` + exit code | ENTRYPOINT exec form / `tini` | shell form, script sem `exec` |
| OOM | `docker limit memory`, Chaos Monkey memória | `MaxRAMPercentage`, `ExitOnOutOfMemoryError`, paginação | `-Xmx` ≥ limite do contêiner |
| Startup lento | `docker limit cpus` + restart | `startupProbe`, readiness após warm-up | liveness com delay enorme |
| Liveness com dependência | `proxy-down` + `hold_s` | liveness só estado interno; readiness com essenciais | readiness com dependência opcional |
