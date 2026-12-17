# Python

Frameworks foco: FastAPI, Django, Flask, Celery.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io e opentelemetry-python.readthedocs.io.
- **Versões:** SDK `opentelemetry-sdk` 1.x; instrumentações `opentelemetry-instrumentation-*` 0.x (versões casadas — instale pelo `opentelemetry-bootstrap`). Confira o número atual no PyPI antes de fixar.
- **Docs:** https://opentelemetry.io/docs/languages/python/ · https://opentelemetry.io/docs/zero-code/python/
- Se a versão instalada no projeto for diferente, confira o changelog antes de escrever código.

## 1. Detectar

- **Manifestos:** `pyproject.toml`, `requirements*.txt`, `Pipfile`, `poetry.lock`, `uv.lock`.
- **Instrumentação existente:** `opentelemetry-*`, `prometheus_client`, `ddtrace`, `newrelic`, `sentry_sdk`, `elasticapm`, `statsd`.
- **Entradas:** `@app.get/@app.post` e `APIRouter` (FastAPI), `@app.route`/`Blueprint` (Flask), `urls.py` com `path()` (Django), `@shared_task`/`@app.task` (Celery), `beat_schedule`, `APScheduler`, `click`/`typer` (CLI), consumers `confluent_kafka`/`aiokafka`/`pika`/`boto3.client("sqs")`.
- **Saídas:** `requests`, `httpx`, `aiohttp`, `urllib3`; `psycopg`/`psycopg2`, `asyncpg`, `SQLAlchemy`, `pymongo`, `redis`; producers de fila; `boto3` (S3); `openai`, `anthropic`, `google-genai`.

## 2. Setup

**Sem mudar código (zero-code) — preferido para começar:**

```bash
pip install "opentelemetry-distro[otlp]"
opentelemetry-bootstrap -a install            # instala as instrumentações das libs presentes

export OTEL_SERVICE_NAME=checkout
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
export OTEL_TRACES_SAMPLER=parentbased_traceidratio OTEL_TRACES_SAMPLER_ARG=0.1
export OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true   # logs via OTLP (opcional)

opentelemetry-instrument uvicorn app.main:app --host 0.0.0.0
```

**No código** (quando precisa de controle — Views, buckets, testes):

```python
# telemetry.py
from opentelemetry import trace, metrics
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter

def setup_telemetry() -> None:
    resource = Resource.create()   # lê OTEL_SERVICE_NAME e OTEL_RESOURCE_ATTRIBUTES
    tp = TracerProvider(resource=resource)
    tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tp)
    mp = MeterProvider(resource=resource,
                       metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())])
    metrics.set_meter_provider(mp)
```

## 3. Resource attributes

Por variável de ambiente (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) — `Resource.create()` as lê. Desde o SDK 1.44, `service.instance.id` é gerado por processo e regenerado após fork.

## 4. Auto-instrumentação

| Tipo | Pacote | Observação |
|---|---|---|
| Servidor HTTP | `-fastapi`, `-flask`, `-django`, `-starlette`, `-asgi`, `-wsgi` | preenchem `http.route` com o template |
| Cliente HTTP | `-requests`, `-httpx`, `-aiohttp-client`, `-urllib3` | propagam `traceparent` para todos os hosts — restrinja (seção 6) |
| Banco/cache | `-psycopg`, `-psycopg2`, `-asyncpg`, `-sqlalchemy`, `-pymongo`, `-redis` | `db.query.text` parametrizada |
| Fila | `-celery`, `-confluent-kafka`, `-aiokafka`, `-pika`, `-aio-pika`, `-botocore` | Celery propaga; outras: confira a propagação |
| gRPC | `-grpc` | |
| LLM | `opentelemetry-instrumentation-openai-v2` e similares | captura de conteúdo desligada por padrão (`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`) |
| Logs | `-logging` | injeta trace/span no `LogRecord` |
| Threads | `-threading` | propaga contexto para `ThreadPoolExecutor`/`Thread` |

## 5. Métricas

```python
from opentelemetry import metrics
from opentelemetry.metrics import Observation

meter = metrics.get_meter("checkout")

SECONDS_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]
payment_duration = meter.create_histogram(
    "checkout.payment.duration", unit="s", description="Tempo para autorizar o pagamento",
    explicit_bucket_boundaries_advisory=SECONDS_BUCKETS)
orders_created = meter.create_counter("checkout.orders.created", unit="{order}")
in_flight = meter.create_up_down_counter("checkout.requests.in_flight", unit="{request}")

def _pool_used(options):
    yield Observation(pool.in_use(), {"db.namespace": "orders"})
meter.create_observable_gauge("checkout.pool.connections.used", unit="{connection}",
                              callbacks=[_pool_used])

orders_created.add(1, {"checkout.payment.method": "pix"})
```

**Views** (trocar buckets ou remover atributos de instrumentação de terceiros):

```python
from opentelemetry.sdk.metrics.view import View, ExplicitBucketHistogramAggregation
views = [
    View(instrument_name="http.server.request.duration",
         aggregation=ExplicitBucketHistogramAggregation(SECONDS_BUCKETS)),
    View(instrument_name="http.client.request.duration",
         attribute_keys={"http.request.method", "server.address", "http.response.status_code", "error.type"}),
]
MeterProvider(resource=resource, metric_readers=[...], views=views)
```

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta|cumulative` conforme o backend.

## 6. Traces

```python
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

tracer = trace.get_tracer("checkout")

def authorize_payment(order):
    with tracer.start_as_current_span("checkout.payment.authorize") as span:
        span.set_attribute("order.id", order.id)
        span.set_attribute("checkout.payment.method", order.method)
        try:
            return gateway.authorize(order)
        except GatewayTimeout as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, "gateway timeout"))
            raise
```

`start_as_current_span` já registra exceções não tratadas e marca `Error` ao sair com exceção.

**Propagação manual (fila):**

```python
from opentelemetry.propagate import inject, extract
from opentelemetry.trace import Link

# producer
with tracer.start_as_current_span("send orders", kind=SpanKind.PRODUCER):
    headers = {}
    inject(headers)
    producer.produce("orders", value=body, headers=list(headers.items()))

# consumer
ctx = extract(dict(msg.headers() or []))
link = Link(trace.get_current_span(ctx).get_span_context())
with tracer.start_as_current_span("process orders", kind=SpanKind.CONSUMER, links=[link]):
    handle(msg)
```

**Contexto assíncrono:** `asyncio` copia o contexto (contextvars) para tasks automaticamente. **Threads não**: use `opentelemetry-instrumentation-threading` ou `contextvars.copy_context().run(fn)` ao submeter ao executor.

**Restringir propagação a domínios internos:** as instrumentações de cliente HTTP injetam em todo request. Para terceiros, use `excluded_urls`/hooks da instrumentação ou um propagator customizado que só injeta para hosts permitidos; confira as opções da versão em uso.

## 7. Logs

- `logging` padrão + `opentelemetry-instrumentation-logging` (`OTEL_PYTHON_LOG_CORRELATION=true`) adiciona `otelTraceID`/`otelSpanID` ao `LogRecord`.
- JSON: `python-json-logger` ou `structlog`, renomeando para `trace_id`/`span_id`.

```python
import logging
from pythonjsonlogger import jsonlogger

handler = logging.StreamHandler()
handler.setFormatter(jsonlogger.JsonFormatter(
    "%(asctime)s %(levelname)s %(message)s %(otelTraceID)s %(otelSpanID)s",
    rename_fields={"levelname": "severity", "otelTraceID": "trace_id", "otelSpanID": "span_id"}))
logging.basicConfig(handlers=[handler], level=logging.INFO)

log = logging.getLogger("checkout")
log.error("payment failed", extra={"order.id": order.id, "error.type": "timeout"})
```

Envio padrão em projeto novo: stdout + `filelog` (`logs.md`).

## 8. Erros

- **FastAPI:** `@app.exception_handler(Exception)` para registrar no span atual e logar uma vez; a instrumentação já marca 5xx.
- **Django:** middleware no fim da cadeia; **Flask:** `@app.errorhandler(Exception)`.
- `error.type` = `f"{type(e).__module__}.{type(e).__qualname__}"`.
- Handler global: `sys.excepthook` (e `threading.excepthook`) que registra, loga e faz `force_flush()`.

## 9. Convivência com o que já existe

- `prometheus_client` existente: mantenha; a métrica nova pode seguir o padrão Prometheus do projeto. Não exporte as mesmas métricas pelos dois caminhos.
- `ddtrace`/`newrelic` ativos: **não** rode `opentelemetry-instrument` junto (instrumentação dupla). Use o modo OTel do agente do fornecedor ou migre de forma planejada.

## 10. Desligar com segurança

```python
import atexit
atexit.register(lambda: (trace.get_tracer_provider().shutdown(), metrics.get_meter_provider().shutdown()))
```

Jobs curtos e Celery: `force_flush()` no fim da tarefa/execução.

## 11. Testes

```python
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

def test_authorize_creates_span():
    exporter = InMemorySpanExporter()
    tp = TracerProvider(); tp.add_span_processor(SimpleSpanProcessor(exporter))   # síncrono só em teste
    tracer = tp.get_tracer("test")
    ...  # injete tracer/meter na unidade testada
    span = exporter.get_finished_spans()[0]
    assert span.name == "checkout.payment.authorize"
    assert span.attributes["checkout.payment.method"] == "pix"

def test_orders_counter():
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader]).get_meter("test")
    ...
    data = reader.get_metrics_data()
```

## 12. Armadilhas

- **Servidores com fork (gunicorn, uWSGI):** o `BatchSpanProcessor` e os metric readers não sobrevivem ao fork. Inicialize **depois** do fork, em cada worker:

  ```python
  # gunicorn.conf.py
  def post_fork(server, worker):
      from opentelemetry.instrumentation.auto_instrumentation import initialize
      initialize()
  ```
  e rode `gunicorn -c gunicorn.conf.py app:app` (sem `opentelemetry-instrument` com vários workers). uWSGI: `@postfork`.
- **Celery:** inicialize no sinal `worker_process_init`.
- **`uvicorn --reload`:** o processo filho pode perder a instrumentação; em dev, use sem reload ou instrumente no código.
- **Threads** não herdam contexto (seção 6).
- Importar e instrumentar **antes** de criar o app em instrumentação programática (`FastAPIInstrumentor.instrument_app(app)`).

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=console OTEL_LOGS_EXPORTER=console \
  opentelemetry-instrument python -m app
# ou stack local:
docker compose -f observability/collector/docker-compose.observability.yaml up -d
```

Faça uma requisição e confira span, métrica e log com `trace_id` no Grafana local (http://localhost:3000).
