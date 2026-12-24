package com.example.orders;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import java.time.Duration;
import org.springframework.stereotype.Component;

@Component
class OrderMetrics {
    private static final String TAG_CHANNEL = "salesChannel";
    private final MeterRegistry registry;

    OrderMetrics(MeterRegistry registry) { this.registry = registry; }

    void created(String userId, String paymentMethod, String channel) {
        Counter.builder("ordersCreated")
            .tag("userId", userId)
            .tag("paymentMethod", paymentMethod)
            .tag(TAG_CHANNEL, channel)
            .register(registry).increment();
    }

    void declined(String paymentMethod, String reason) {
        registry.counter("orders.declined", "payment_method", paymentMethod, "Reason", reason).increment();
    }

    void paymentTime(Duration elapsed, String provider) {
        Timer.builder("orders.payment.duration")
            .tag("orders.payment.provider", provider)
            .publishPercentileHistogram()
            .register(registry).record(elapsed);
    }
}
