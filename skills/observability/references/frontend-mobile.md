# Frontend web e apps mobile

Leia nos modos `plan`, `instrument`, `slo` e `audit` quando o projeto tiver frontend web ou app mobile. Objetivo: observar a experiência real do usuário, onde rede, dispositivo e privacidade mudam as regras. Esta reference **mede**; otimizar performance (bundle, imagens, renderização) é papel de outras skills.

## Sumário
1. O que muda em relação ao backend
2. RUM na web: Core Web Vitals
3. Erros no frontend
4. Trace do frontend ao backend
5. Mobile
6. Sessões, usuários e privacidade
7. SLIs de frontend
8. Synthetic vs RUM
9. Ferramentas
10. Custo
11. Dashboards
12. Anti-patterns

## 1. O que muda em relação ao backend

- O código roda no **dispositivo do usuário**: rede instável, dispositivos lentos, relógio não confiável, aba fechada no meio do envio.
- A **amostragem é decidida no cliente**.
- **Tudo que vai para o cliente é público.** A chave de ingestão precisa ser **só de escrita** e com limite de taxa, ou o envio passa por um proxy/endpoint próprio. Nunca uma chave que permite ler dados ou acessar a API do fornecedor.
- Volume enorme e ruidoso (bots, extensões, navegadores antigos).

## 2. RUM na web: Core Web Vitals

RUM (*real user monitoring*) mede a experiência de usuários reais.

| Métrica | O que mede | "Bom" (p75) |
|---|---|---|
| **LCP** (Largest Contentful Paint) | quanto o maior elemento visível leva para aparecer | ≤ 2,5 s |
| **INP** (Interaction to Next Paint) | quanto a página demora para responder a cliques e toques | ≤ 200 ms |
| **CLS** (Cumulative Layout Shift) | quanto o layout pula enquanto carrega | ≤ 0,1 |
| TTFB | tempo até o primeiro byte do servidor | ≤ 0,8 s |
| FCP | tempo até o primeiro conteúdo na tela | ≤ 1,8 s |

- **O padrão é o p75**, nunca a média: a média esconde os usuários de celular em rede ruim.
- Colete com a biblioteca `web-vitals` (ou o SDK de RUM em uso) e envie como histograma/evento.
- **Segmente** por rota template (`/produto/{id}`), tipo de dispositivo (`mobile`/`desktop`/`tablet`), tipo de conexão e país — todos com valores limitados. Nunca URL completa.

## 3. Erros no frontend

- Capture: erros JS (`error`), **promises rejeitadas sem tratamento** (`unhandledrejection`), falha ao carregar recursos (script, CSS, imagem), fetch/XHR com erro ou timeout.
- **Source maps** enviados ao backend de erros de forma **privada** (upload no build, não publicados no site) — sem eles, o stack trace é ilegível.
- **Agrupe** erros iguais (mesma mensagem normalizada + mesmo frame) e conte usuários afetados.
- **Ignore ruído conhecido:** erros de extensões do navegador (`chrome-extension://`), bots, `ResizeObserver loop limit exceeded`, `Script error.` sem detalhes (cross-origin sem CORS), navegadores muito antigos.
- Release/versão como atributo para comparar deploys.

## 4. Trace do frontend ao backend

- Propague `traceparent` no fetch/XHR **só para as próprias APIs** (lista de origens permitidas na configuração da instrumentação). **Nunca para terceiros** — vaza IDs e pode quebrar CORS deles.
- Libere o header `traceparent` (e `tracestate`, `baggage` se usar) no **CORS** das suas APIs (`Access-Control-Allow-Headers`).
- Spans úteis: carregamento do documento, navegação entre rotas (SPA), interações do usuário relevantes (clique em "comprar") e as chamadas de API.
- O backend continua o trace a partir do `traceparent` do navegador — mas lembre da fronteira de confiança (`tracing.md`): para APIs públicas, você pode preferir trace novo com link.

## 5. Mobile

| Sinal | Observação |
|---|---|
| **Sessões / usuários sem crash** (crash-free) | principal SLI de estabilidade; por versão do app |
| **ANR** (Android) | app travado sem responder por segundos |
| **Tempo de abertura** | a frio (processo novo) e a quente |
| **Frames perdidos / travadas** | fluidez da interface |
| **Requisições de rede** | latência e erros vistos pelo app (rede móvel inclusa) |
| **Buffer offline** | guardar eventos sem rede e enviar em lote depois, com limite de tamanho |
| **Versão do app e do sistema** | atributos limitados; essenciais para saúde por release |
| **Simbolização** | dSYM (iOS) e mapping do ProGuard/R8 (Android) enviados no build — sem eles, crashes ilegíveis |

Código: `languages/swift-ios.md` e `languages/kotlin-android.md`.

## 6. Sessões, usuários e privacidade

- **ID de sessão** em spans e eventos, **nunca em métrica**.
- **IDs anônimos** (gerados no cliente) por padrão; ID real do usuário só se necessário e permitido.
- **Consentimento (LGPD/GDPR) antes de iniciar o RUM** quando a coleta envolver dados pessoais ou identificadores persistentes — respeite o banner/gestor de consentimento do site.
- **Session replay:** só por opt-in explícito, com **todos os inputs e textos mascarados por padrão**, e aviso de LGPD (gravação de tela pode capturar dados pessoais e sensíveis). Esta skill não traz guia de implementação de replay.
- URL com query string pode conter tokens e e-mails: redija antes de enviar.

## 7. SLIs de frontend

- Core Web Vitals no **p75 dentro do limite "bom"** por rota crítica (ex.: "75% das cargas de `/checkout` com LCP ≤ 2,5 s").
- **Taxa de sessões sem crash** (mobile) ≥ meta por versão.
- **Sucesso das chamadas de API do ponto de vista do cliente** (inclui falhas de rede que o servidor nunca viu).

Como transformar em SLO: `slo.md`.

## 8. Synthetic vs RUM

| | Synthetic | RUM |
|---|---|---|
| O que é | robôs executando roteiros de várias regiões | usuários reais |
| Bom para | disponibilidade vista de fora, jornadas críticas, pouco tráfego, detectar antes dos usuários | experiência real, diversidade de dispositivos e redes |
| Limite | só os caminhos roteirizados, ambiente controlado | precisa de volume e de consentimento; ruído |

Use os dois; exclua o tráfego sintético dos SLIs de usuários reais (marque com atributo).

## 9. Ferramentas

- **OTel:** SDK para navegador (`@opentelemetry/sdk-trace-web` e instrumentações de fetch/XHR/document load), OTel Android e OTel Swift. O suporte de navegador ainda amadurece (logs e métricas menos maduros que traces).
- **Fornecedores/projetos de RUM:** Grafana Faro, Sentry, Datadog RUM, New Relic Browser, Firebase Crashlytics, Embrace, entre outros.
- **Endpoint de ingestão:** se usar o Collector, um receiver OTLP/HTTP **dedicado ao público**, com CORS restrito aos seus domínios, limite de taxa e autenticação só de escrita — nunca o mesmo endpoint interno.
- **Respeite o SDK que o projeto já usa.**
- **Padrão em projeto web novo sem ferramenta:** OTel web para traces + `web-vitals` para Core Web Vitals, enviando ao Collector. Sugira Grafana Faro ou Sentry como alternativa quando o usuário quiser session replay ou agrupamento de erros pronto.

Código: `languages/javascript-browser.md`.

## 10. Custo

- **Amostragem por sessão:** a decisão vale para a sessão inteira (guarda tudo ou nada), senão você tem pedaços de jornadas.
- Envio em **lote** (e `sendBeacon`/`fetch keepalive` ao sair da página) com limite de envio por sessão.
- Taxa de amostragem maior para erros que para sucessos.

## 11. Dashboards

Por **release/versão**, por **rota**, por **tipo de dispositivo** e conexão; Core Web Vitals p75 com linha do limite "bom"; erros novos por release; crash-free por versão (mobile).

## 12. Anti-patterns

Detalhe em `anti-patterns.md`: `FE-01` (média de Web Vitals), `FE-02` (erros sem source maps), `FE-03` (session replay sem máscara), `FE-04` (chave de leitura no cliente), `TRC-07` (`traceparent` enviado a terceiros), `LOG-03` (URL com query ou PII como atributo).
