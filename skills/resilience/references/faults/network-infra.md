# Falhas de rede e infraestrutura

Falhas que não são de uma dependência específica, e sim do chão onde o serviço roda: rede particionada, DNS, certificados, configuração e relógio. São raras, duram pouco ou acontecem uma vez por ano (certificado), e por isso ninguém testa. Quando acontecem, derrubam tudo ao mesmo tempo. A maioria se injeta com `command` (Docker network, arquivos, variáveis de ambiente) ou com Toxiproxy em vários proxies de uma vez.

## Partição de rede

**Sintoma:** parte das instâncias enxerga uma dependência e parte não; erros só em uma réplica; conexões penduradas (pacotes descartados não geram RST, então o cliente espera o timeout inteiro); em Kafka, consumer expulso do grupo; em lock distribuído, dois donos.

**Como injetar:** desconectar o contêiner da rede do compose (pacotes somem, sem RST), ou blackhole em todos os proxies de uma instância.
```yaml
faults:
  - type: command
    run: "docker network disconnect resilience_default app-2"
    undo: "docker network connect resilience_default app-2"
load: {method: GET, path: /pedidos/p-1, requests: 500, concurrency: 20, client_timeout_s: 3}
```

**O que quebra sem proteção:** sem connect/read timeout, threads presas até o TCP desistir (minutos, pelas retransmissões do kernel); a réplica isolada continua "ready" porque a readiness não testa nada, e o balanceador manda tráfego para ela; lock por TTL no Redis sem fencing permite que a instância isolada continue achando que tem o lock.

**Padrão correto:** timeouts explícitos em todo I/O (`java-spring.md` §2) transformam partição em erro rápido; readiness com as dependências **essenciais** tira a instância isolada do balanceador (`instance-lifecycle.md`); idempotência e retry no cliente para a requisição ser refeita na outra réplica; operações que exigem exclusividade usam o banco (unique, update condicional, `for update`) ou fencing token, não só lock com TTL.

**Erro comum ao aplicar:** testar só com `proxy-down` (conexão recusada é a partição "boazinha", o cliente descobre na hora); readiness checando a dependência com o mesmo timeout longo da aplicação (a probe também fica pendurada e o kubelet marca falha tarde).

**Como verificar:** com a partição, erro concentrado no tempo do timeout (não minutos); depois do `undo`, a réplica volta à readiness `UP` sozinha; invariantes de unicidade se havia lock/efeito em jogo.

## DNS falhando

**Sintoma:** `UnknownHostException` em rajada; ou o contrário: depois de a dependência mudar de IP (failover, novo pod, blue/green), o serviço continua batendo no IP antigo por muito tempo.

**Como injetar:** parar o contêiner da dependência faz o DNS interno do Docker deixar de resolver o nome (NXDOMAIN, diferente do `proxy-down`, que recusa a conexão). Para IP que muda: recriar o contêiner com outro IP.
```yaml
faults:
  - type: docker
    action: stop
    container: frete-api
load: {method: POST, path: /checkout, body: {pedidoId: p-1}, requests: 200, concurrency: 20}
```

**O que quebra sem proteção:** a JVM guarda resolução positiva por `networkaddress.cache.ttl` (30 s por padrão sem security manager; infinito em configurações antigas com security manager) e negativa por `networkaddress.cache.negative.ttl` (10 s); pools de conexão (Hikari, HTTP keep-alive, Lettuce) mantêm conexões para o IP antigo até fechá-las.

**Padrão correto:** TTL de DNS controlado e curto (`-Dsun.net.inetaddr.ttl=30` ou `networkaddress.cache.ttl` no `java.security`), coerente com o TTL do registro; conexões com vida máxima (Hikari `max-lifetime`, `maxLifeTime`/evict idle no pool HTTP) para reabrir e re-resolver; `UnknownHostException` tratado como falha transitória pelo CB/retry (é `ResourceAccessException` no `RestClient`); fallback igual ao de dependência fora.

**Erro comum ao aplicar:** TTL 0 (cada requisição consulta o DNS, que vira gargalo e ponto de falha); pool HTTP sem limite de vida, então o TTL de DNS não adianta nada.

**Como verificar:** durante a falha, CB abre e fallback responde; ao voltar a dependência com outro IP, o serviço recupera em ≤ TTL de DNS + vida máxima da conexão.

## TLS / certificado expirado

**Sintoma:** `SSLHandshakeException: PKIX path validation failed: … validity check failed` em 100% das chamadas a partir de um horário exato; ou, do lado servidor, todos os clientes falhando ao mesmo tempo.

**Como injetar:** subir a dependência (WireMock HTTPS) com um certificado vencido gerado localmente, ou confiável mas para outro host.
```yaml
faults:
  - type: command
    run: "keytool -genkeypair -alias wm -keyalg RSA -keystore /tmp/expirado.jks -storepass senha123 -dname CN=localhost -startdate -2d -validity 1 && docker compose -f resilience/docker-compose.chaos.yaml run -d --name wiremock-tls -v /tmp/expirado.jks:/ks.jks -p 8443:8443 wiremock --https-port 8443 --https-keystore /ks.jks --keystore-password senha123"
    undo: "docker rm -f wiremock-tls"
```

**O que quebra sem proteção:** tudo, de uma vez, e sem degradação possível: não é falha transitória, retry não ajuda.

**Padrão correto:** renovação automática (cert-manager, ACME) e alerta de expiração com antecedência (dias, via skill `observability`); Spring Boot 3.1+ SSL bundles (`spring.ssl.bundle.pem.<nome>`) e, no 3.2+, `reload-on-update: true` para trocar o certificado sem restart; truststore explícito por cliente em vez do global da JVM; erro de TLS classificado como **não** retryable e com alarme próprio.

**Erro comum ao aplicar:** desligar a verificação (`TrustAllStrategy`, `NoopHostnameVerifier`) "para destravar a produção" e esquecer lá; retry e CB tratando TLS como transitório (esconde a causa como "dependência instável").

**Como verificar:** com o certificado vencido, a chamada falha rápido com erro classificado (log/métrica específicos), sem retry; teste de que a verificação continua ativa (certificado inválido **deve** falhar).

## Config ou segredo ausente

**Sintoma:** app sobe "saudável" e falha na primeira requisição que usa a config (`NullPointerException`, URL `null`, 401 por senha vazia); ou sobe com default de desenvolvimento em produção.

**Como injetar:** recriar a app sem a variável de ambiente.
```yaml
faults:
  - type: command
    run: "docker compose -f resilience/docker-compose.chaos.yaml stop app && docker compose -f resilience/docker-compose.chaos.yaml run -d --name app-sem-config -e FRETE_API_KEY= -p 8080:8080 app"
    undo: "docker rm -f app-sem-config && docker compose -f resilience/docker-compose.chaos.yaml start app"
hold_s: 30
```

**O que quebra sem proteção:** `@Value("${frete.api-key:}")` com default vazio; config lida só no momento do uso; a readiness fica `UP` e recebe tráfego.

**Padrão correto:** fail-fast no startup: `@ConfigurationProperties` + `@Validated` com `@NotBlank`/`@NotNull` (a app não sobe, o deploy para e a versão anterior continua servindo); sem default para segredos; secret manager com falha explícita no boot.

**Erro comum ao aplicar:** default "seguro" que mascara a ausência (`localhost`, `changeme`); validar config em `@PostConstruct` de um bean `@Lazy` (só roda na primeira chamada).

**Como verificar:** sem a variável, o contêiner termina no startup com mensagem clara (`Binding to target … failed`), e o rolling não avança; com a variável, sobe normal.

## Clock skew

**Sintoma:** JWT recusado por `exp`/`nbf` em uma réplica só; eventos ordenados errado; TTL/lock expirando cedo ou tarde; "o registro foi atualizado antes de ser criado".

**Como injetar:** relógio deslocado num contêiner com libfaketime (o Docker compartilha o relógio do kernel com o host, então `date -s` não serve).
```yaml
faults:
  - type: command
    run: "docker compose -f resilience/docker-compose.chaos.yaml stop app-2 && docker compose -f resilience/docker-compose.chaos.yaml run -d --name app-2-skew -e LD_PRELOAD=/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1 -e FAKETIME=-5m app-2"
    undo: "docker rm -f app-2-skew && docker compose -f resilience/docker-compose.chaos.yaml start app-2"
```
A imagem precisa ter `libfaketime` instalada; em Kubernetes, Chaos Mesh `TimeChaos` (`injectors.md` §8).

**O que quebra sem proteção:** ordenação e deduplicação baseadas em `Instant.now()` de máquinas diferentes; validação de token sem tolerância; "último a escrever vence" por timestamp.

**Padrão correto:** não confiar no relógio para ordenar: versão/sequence do agregado ou sequência do banco (`business-rules.md` "Eventos fora de ordem"); timestamps de negócio gerados num lugar só (banco, `now()` no insert); tolerância explícita em tokens (Spring Security `JwtTimestampValidator` usa 60 s por padrão, ajuste com consciência); NTP/chrony monitorado; injetar `Clock` nos serviços para testar regras temporais.

**Erro comum ao aplicar:** aumentar a tolerância do JWT para minutos e esconder o NTP quebrado; comparar timestamps de produtores diferentes para decidir "mais novo".

**Como verificar:** com a réplica deslocada, invariante de ordem (versão final correta) e tokens válidos aceitos em todas as réplicas; alerta de skew disparando.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Partição | `docker network disconnect` | timeouts + readiness com essenciais + exclusividade no banco/fencing | testar só com conexão recusada |
| DNS | `docker stop` da dependência (NXDOMAIN), IP novo | TTL de DNS curto e coerente + vida máxima de conexão | TTL 0; pool sem vida máxima |
| TLS expirado | WireMock HTTPS com cert vencido | renovação automática, alerta, SSL bundle com reload, TLS não retryable | desligar a verificação |
| Config ausente | recriar a app sem a variável | `@ConfigurationProperties` + `@Validated`, fail-fast | default que mascara |
| Clock skew | libfaketime / `TimeChaos` | versão/sequence, timestamp de fonte única, `Clock` injetável | ordenar por timestamp de máquinas diferentes |
