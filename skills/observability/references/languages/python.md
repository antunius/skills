# Python

Focus frameworks: FastAPI, Django, Flask, Celery.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io and opentelemetry-python.readthedocs.io.
- **Versions:** `opentelemetry-sdk` SDK 1.x; `opentelemetry-instrumentation-*` instrumentations 0.x (matched versions — install through `opentelemetry-bootstrap`). Check the current number on PyPI before pinning.
- **Docs:** https://opentelemetry.io/docs/languages/python/ · https://opentelemetry.io/docs/zero-code/python/
- If the version installed in the project is different, check the changelog before writing code.

## 1. Detect

- **Manifests:** `pyproject.toml`, `requirements*.txt`, `Pipfile`, `poetry.lock`, `uv.lock`.
- **Existing instrumentation:** `opentelemetry-*`, `prometheus_client`, `ddtrace`, `newrelic`, `sentry_sdk`, `elasticapm`, `statsd`.
- **Entries:** `@app.get/@app.post` and `APIRouter` (FastAPI), `@app.route`/`Blueprint` (Flask), `urls.py` with `path()` (Django), `@shared_task`/`@app.task` (Celery), `beat_schedule`, `APScheduler`, `click`/`typer` (CLI), consumers `confluent_kafka`/`aiokafka`/`pika`/`boto3.client("sqs")`.
- **Exits:** `requests`, `httpx`, `aiohttp`, `urllib3`; `psycopg`/`psycopg2`, `asyncpg`, `SQLAlchemy`, `pymongo`, `redis`; queue producers; `boto3` (S3); `openai`, `anthropic`, `google-genai`.

## 2. Setup

**Without changing code (zero-code) — preferred to start with:**

```bash
pip install "opentelemetry-distro[otlp]"
opentelemetry-bootstrap -a install            # installs the instrumentations for the libs present

export OTEL_SERVICE_NAME=checkout
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
export OTEL_TRACES_SAMPLER=parentbased_traceidratio OTEL_TRACES_SAMPLER_ARG=0.1
export OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true   # logs through OTLP (optional)

opentelemetry-instrument uvicorn app.main:app --host 0.0.0.0
```

**In code** (when you need control — Views, buckets, tests):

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
    resource = Resource.create()   # reads OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES
    tp = TracerProvider(resource=resource)
    tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tp)
    mp = MeterProvider(resource=resource,
                       metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())])
    metrics.set_meter_provider(mp)
```

## 3. Resource attributes

Through environment variables (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) — `Resource.create()` reads them. Since SDK 1.44, `service.instance.id` is generated per process and regenerated after a fork.

## 4. Auto-instrumentation

| Type | Package | Note |
|---|---|---|
| HTTP server | `-fastapi`, `-flask`, `-django`, `-starlette`, `-asgi`, `-wsgi` | fill in `http.route` with the template |
| HTTP client | `-requests`, `-httpx`, `-aiohttp-client`, `-urllib3` | propagate `traceparent` to every host — restrict it (section 6) |
| Database/cache | `-psycopg`, `-psycopg2`, `-asyncpg`, `-sqlalchemy`, `-pymongo`, `-redis` | parameterized `db.query.text` |
| Queue | `-celery`, `-confluent-kafka`, `-aiokafka`, `-pika`, `-aio-pika`, `-botocore` | Celery propagates; others: check the propagation |
| gRPC | `-grpc` | |
| LLM | `opentelemetry-instrumentation-openai-v2` and similar | content capture off by default (`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`) |
| Logs | `-logging` | injects trace/span into the `LogRecord` |
| Threads | `-threading` | propagates context to `ThreadPoolExecutor`/`Thread` |

## 5. Metrics

```python
from opentelemetry import metrics
from opentelemetry.metrics import Observation

meter = metrics.get_meter("checkout")

SECONDS_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]
payment_duration = meter.create_histogram(
    "checkout.payment.duration", unit="s", description="Time to authorize the payment",
    explicit_bucket_boundaries_advisory=SECONDS_BUCKETS)
orders_created = meter.create_counter("checkout.orders.created", unit="{order}")
in_flight = meter.create_up_down_counter("checkout.requests.in_flight", unit="{request}")

def _pool_used(options):
    yield Observation(pool.in_use(), {"db.namespace": "orders"})
meter.create_observable_gauge("checkout.pool.connections.used", unit="{connection}",
                              callbacks=[_pool_used])

orders_created.add(1, {"checkout.payment.method": "pix"})
```

**Views** (change buckets or remove attributes from third-party instrumentation):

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

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta|cumulative` depending on the backend.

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

`start_as_current_span` already records unhandled exceptions and marks `Error` when exiting with an exception.

**Manual propagation (queue):**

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

**Async context:** `asyncio` copies the context (contextvars) to tasks automatically. **Threads do not**: use `opentelemetry-instrumentation-threading` or `contextvars.copy_context().run(fn)` when submitting to the executor.

**Restricting propagation to internal domains:** the HTTP client instrumentations inject into every request. For third parties, use the instrumentation's `excluded_urls`/hooks or a custom propagator that only injects for allowed hosts; check the options in the version in use.

## 7. Logs

- Standard `logging` + `opentelemetry-instrumentation-logging` (`OTEL_PYTHON_LOG_CORRELATION=true`) adds `otelTraceID`/`otelSpanID` to the `LogRecord`.
- JSON: `python-json-logger` or `structlog`, renaming to `trace_id`/`span_id`.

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

Default shipping for a new project: stdout + `filelog` (`logs.md`).

## 8. Errors

- **FastAPI:** `@app.exception_handler(Exception)` to record on the current span and log once; the instrumentation already marks 5xx.
- **Django:** middleware at the end of the chain; **Flask:** `@app.errorhandler(Exception)`.
- `error.type` = `f"{type(e).__module__}.{type(e).__qualname__}"`.
- Global handler: `sys.excepthook` (and `threading.excepthook`) that records, logs and calls `force_flush()`.

## 9. Coexisting with what is already there

- Existing `prometheus_client`: keep it; the new metric can follow the project's Prometheus standard. Do not export the same metrics through both paths.
- Active `ddtrace`/`newrelic`: do **not** run `opentelemetry-instrument` alongside (double instrumentation). Use the vendor agent's OTel mode or migrate in a planned way.

## 10. Shutting down safely

```python
import atexit
atexit.register(lambda: (trace.get_tracer_provider().shutdown(), metrics.get_meter_provider().shutdown()))
```

Short jobs and Celery: `force_flush()` at the end of the task/run.

## 11. Tests

```python
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

def test_authorize_creates_span():
    exporter = InMemorySpanExporter()
    tp = TracerProvider(); tp.add_span_processor(SimpleSpanProcessor(exporter))   # synchronous only in tests
    tracer = tp.get_tracer("test")
    ...  # inject tracer/meter into the unit under test
    span = exporter.get_finished_spans()[0]
    assert span.name == "checkout.payment.authorize"
    assert span.attributes["checkout.payment.method"] == "pix"

def test_orders_counter():
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader]).get_meter("test")
    ...
    data = reader.get_metrics_data()
```

## 12. Pitfalls

- **Forking servers (gunicorn, uWSGI):** the `BatchSpanProcessor` and the metric readers do not survive the fork. Initialize **after** the fork, in each worker:

  ```python
  # gunicorn.conf.py
  def post_fork(server, worker):
      from opentelemetry.instrumentation.auto_instrumentation import initialize
      initialize()
  ```
  and run `gunicorn -c gunicorn.conf.py app:app` (without `opentelemetry-instrument` when there are several workers). uWSGI: `@postfork`.
- **Celery:** initialize on the `worker_process_init` signal.
- **`uvicorn --reload`:** the child process may lose the instrumentation; in dev, run without reload or instrument in code.
- **Threads** do not inherit context (section 6).
- Import and instrument **before** creating the app in programmatic instrumentation (`FastAPIInstrumentor.instrument_app(app)`).

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=console OTEL_LOGS_EXPORTER=console \
  opentelemetry-instrument python -m app
# or local stack:
docker compose -f observability/collector/docker-compose.observability.yaml up -d
```

Make a request and check the span, metric and log with `trace_id` in the local Grafana (http://localhost:3000).
