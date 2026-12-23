"""Checkout's own metrics. SDK configured through OTEL_* (opentelemetry-instrument)."""
from opentelemetry import metrics

meter = metrics.get_meter("checkout")

orders_started = meter.create_counter(
    "checkout.orders.started", unit="{order}", description="Checkouts started (valid POST /checkout)")
orders_created = meter.create_counter(
    "checkout.orders.created", unit="{order}", description="Orders created with approved payment")
payments_declined = meter.create_counter(
    "checkout.payments.declined", unit="{payment}",
    description="Payments declined by the issuer (business error — does not consume error budget)")
payment_duration = meter.create_histogram(
    "checkout.payment.duration", unit="s", description="Time to authorize the payment",
    explicit_bucket_boundaries_advisory=[0.05, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5])
