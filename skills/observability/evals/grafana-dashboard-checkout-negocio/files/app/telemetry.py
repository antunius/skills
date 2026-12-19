"""Métricas próprias do checkout. SDK configurado por OTEL_* (opentelemetry-instrument)."""
from opentelemetry import metrics

meter = metrics.get_meter("checkout")

orders_started = meter.create_counter(
    "checkout.orders.started", unit="{order}", description="Checkouts iniciados (POST /checkout válido)")
orders_created = meter.create_counter(
    "checkout.orders.created", unit="{order}", description="Pedidos criados com pagamento aprovado")
payments_declined = meter.create_counter(
    "checkout.payments.declined", unit="{payment}",
    description="Pagamentos recusados pelo emissor (erro de negócio — não consome error budget)")
payment_duration = meter.create_histogram(
    "checkout.payment.duration", unit="s", description="Tempo para autorizar o pagamento",
    explicit_bucket_boundaries_advisory=[0.05, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5])
