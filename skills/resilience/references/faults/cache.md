# Falhas de cache (Redis + Lettuce + Spring Cache)

Cache existe para deixar o sistema mais rápido, não para mantê-lo de pé. Se o serviço cai quando o Redis cai, o cache virou dependência crítica sem ninguém decidir isso. As falhas abaixo testam as duas direções: o cache some (a origem aguenta?) e o cache mente (dado velho, todo mundo indo à origem ao mesmo tempo). Redis atrás do Toxiproxy funciona direto (`spring.data.redis.port` apontando para o proxy no profile `chaos`).

## Redis fora ou lento

**Sintoma:** com Redis fora, 500 em rotas com `@Cacheable` (`RedisConnectionFailureException`); com Redis pendurado, requisições lentas exatamente pelo `spring.data.redis.timeout` (60 s se não configurado) e threads presas.

**Como injetar:** `proxy-down` (recusado) e, separado, toxic `timeout` (pendurado), que é o caso pior.
```yaml
faults:
  - type: toxic
    proxy: redis
    toxic: timeout
    attributes: {timeout: 0}
load: {method: GET, path: /produtos/42, requests: 300, concurrency: 30}
assertions: {max_error_rate: 0.01, max_p99_ms: 600}
```

**O que quebra sem proteção:** `@Cacheable` propaga a exceção do cache (o `SimpleCacheErrorHandler` padrão relança): o produto existe no banco e a rota dá 500. Lettuce, por padrão, **enfileira comandos enquanto desconectado** (`DisconnectedBehavior.DEFAULT` com auto-reconnect), então cada chamada espera o timeout inteiro.

**Padrão correto:** cache-aside com fallback para a origem:
- `CacheErrorHandler` que loga/conta e segue para a origem (implemente `CachingConfigurer.errorHandler()`); em código manual, `try/catch` em volta do `get`/`put`.
- timeout curto no cache (`spring.data.redis.timeout: 100–200ms`, `connect-timeout: 500ms`, `java-spring.md` §2): cache lento deve ser tratado como miss.
- `ClientOptions.disconnectedBehavior(REJECT_COMMANDS)` via `LettuceClientConfigurationBuilderCustomizer`, para falhar na hora enquanto desconectado.
- opcional: circuit breaker no acesso ao cache para não pagar o timeout em toda chamada durante a queda.

**Erro comum ao aplicar:** fallback para a origem sem verificar se a origem aguenta 100% do tráfego (o cache tinha 95% de hit: a origem recebe 20× a carga, ver "Stampede"); timeout de cache igual ao da origem; usar Redis como **fonte de verdade** (sessão, carrinho, lock, rate limit) sem tratar esse caso separadamente: lá a falha não é "miss", é perda de estado.

**Como verificar:** erro < 1% com Redis fora; p99 ≤ origem + timeout do cache (não 60 s); `hikaricp_connections_active` do banco durante a falha cabe no pool (se não cabe, o próximo item).

## Stampede (cache miss em massa)

**Sintoma:** depois de expirar uma chave popular, de um deploy que limpa o cache ou do Redis voltar vazio, a origem recebe pico de chamadas idênticas; banco com CPU a 100% por segundos; latência em onda.

**Como injetar:** origem lenta (aqui um serviço de preços no WireMock; para origem no banco, Chaos Monkey com `watchers: {repository: true}`) + journal zerado + flush do cache; meça quantas vezes a origem foi chamada.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: GET, urlPath: /precos/42}
      response: {status: 200, fixedDelayMilliseconds: 800, jsonBody: {preco: 10.0}}
  - type: command
    run: "curl -s -XDELETE localhost:8089/__admin/requests && docker exec redis redis-cli FLUSHALL"
load: {method: GET, path: /produtos/42, requests: 500, concurrency: 100}
invariants:
  - name: origem chamada poucas vezes para a mesma chave
    command: "curl -s -XPOST localhost:8089/__admin/requests/count -d '{\"method\":\"GET\",\"urlPath\":\"/precos/42\"}' | sed 's/[^0-9]//g'"
    expect_max: 5
```

**O que quebra sem proteção:** 100 requisições concorrentes dão miss juntas e as 100 vão à origem para calcular o mesmo valor.

**Padrão correto:** request coalescing: uma busca por chave, o resto espera o resultado.
- Por instância: `@Cacheable(sync = true)` (só funciona com um único cache na anotação e serializa por chave dentro da JVM). Com N réplicas, ainda são N chamadas, o que costuma bastar.
- Entre instâncias: lock curto no Redis (`SET key:lock <id> NX PX 2000`), quem não pegou espera e relê, ou serve stale.
- Renovação antecipada (refresh-ahead/probabilístico) para chaves quentes, para que nunca expirem sob carga.

**Erro comum ao aplicar:** lock distribuído sem expiração (instância morre e trava a chave); `sync = true` achando que coordena entre réplicas; esquecer que o próprio Redis voltando vazio é um stampede em todas as chaves.

**Como verificar:** contagem de chamadas à origem ≤ réplicas × chaves; p99 sem pico depois do flush.

## Dado stale

**Sintoma:** cliente atualiza o cadastro e continua vendo o antigo; preço novo não aparece por minutos; divergência entre instâncias.

**Como injetar:** atualizar a origem por fora (sem passar pela app) e ler logo depois; ou corrida invalidação × leitura: escrita e leitura concorrentes com origem lenta.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"update produto set preco = 99.90 where id = 42\""
load: {method: GET, path: /produtos/42, requests: 50, concurrency: 5}
invariants:
  - name: preço novo visível após o TTL
    command: "sleep 6; curl -s localhost:8080/produtos/42 | sed -E 's/.*\"preco\":([0-9.]+).*/\\1/'"
    expect: 99.9
```

**O que quebra sem proteção:** sem TTL, o dado velho vive para sempre; com invalidação feita **antes** do commit, uma leitura concorrente repopula o cache com o valor antigo ainda visível no banco.

**Padrão correto:** TTL sempre (rede de segurança), mesmo com invalidação ativa; invalidar (`@CacheEvict` ou `delete`) **depois do commit** (`@TransactionalEventListener(phase = AFTER_COMMIT)` ou `TransactionAwareCacheManagerProxy`/`RedisCacheManager.builder().transactionAware()`); para dado que muda por fora da app, invalidação por evento (CDC) ou TTL curto. Dado crítico (saldo, estoque para decisão) não sai do cache: lê da origem.

**Erro comum ao aplicar:** `@CachePut` com o objeto antes do commit; decidir negócio (tem estoque?) com valor do cache; TTL longo "porque raramente muda".

**Como verificar:** invariante acima (valor novo visível em ≤ TTL); teste de concorrência escrita × leitura sem valor antigo persistindo após o TTL.

## TTL sincronizado (expiração em massa)

**Sintoma:** picos periódicos na origem a cada N minutos exatos depois de um warm-up ou deploy.

**Como injetar:** aquecer o cache com carga, esperar o TTL e repetir a carga (dois cenários seguidos, ou `hold_s` igual ao TTL entre eles), medindo a origem.

**O que quebra sem proteção:** chaves gravadas juntas expiram juntas: stampede agendado.

**Padrão correto:** TTL com jitter (ex.: 10 min ± 10%). Spring Data Redis 3.2+: `RedisCacheConfiguration.defaultCacheConfig().entryTtl((key, value) -> base.plusMillis(random(0, jitterMs)))` (`TtlFunction`); em versões antigas, `RedisTemplate` com TTL calculado por chave.

**Erro comum ao aplicar:** jitter pequeno demais (1 s em 10 min não espalha nada); jitter só no warm-up.

**Como verificar:** chamadas à origem por segundo sem pico após o TTL.

## Hot key

**Sintoma:** um único nó do Redis Cluster com CPU alta e latência, enquanto os outros estão ociosos; `SLOWLOG` e `redis-cli --hotkeys` apontam uma chave (produto em promoção, config global).

**Como injetar:** carga alta concentrada numa chave + latência no proxy do Redis para simular o nó saturado.
```yaml
faults:
  - type: toxic
    proxy: redis
    toxic: latency
    attributes: {latency: 150, jitter: 50}
load: {method: GET, path: /produtos/42, requests: 2000, concurrency: 200}
```

**O que quebra sem proteção:** toda requisição paga a latência do nó quente; com timeout de cache curto, vira miss em massa e cai na origem.

**Padrão correto:** cache local (L1, Caffeine) com TTL curto (1–5 s) na frente do Redis para chaves quentes; replicar a chave com sufixo (`produto:42:{0..N}`) e ler de uma aleatória; Lettuce com `ReadFrom.REPLICA_PREFERRED` para leitura em cluster com réplicas.

**Erro comum ao aplicar:** L1 com TTL longo em dado que precisa de consistência (cada instância vê um valor); invalidar só o Redis e esquecer o L1.

**Como verificar:** p99 da rota com a latência ativa ≈ baseline (L1 absorvendo); comandos por segundo no Redis caem.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Redis fora/lento | `proxy-down`, toxic `timeout` | `CacheErrorHandler` + timeout curto + `REJECT_COMMANDS` | origem não aguenta 100% da carga |
| Stampede | flush + origem lenta | `@Cacheable(sync = true)`, lock curto, refresh-ahead | lock sem expiração |
| Dado stale | update por fora, corrida escrita × leitura | TTL sempre + evict após commit | decisão de negócio com dado do cache |
| TTL sincronizado | warm-up + esperar TTL | TTL com jitter (`TtlFunction`) | jitter insignificante |
| Hot key | carga numa chave + latência | L1 Caffeine, chave replicada, leitura em réplica | L1 longo sem invalidação |
