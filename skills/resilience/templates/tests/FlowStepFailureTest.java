package com.example.app.resilience; // ADJUST: src/test/java/<project's package>/resilience/

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

import java.lang.reflect.Proxy;
import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;

/**
 * COMPONENT test of a long flow: only the class that runs the steps, with in-memory fakes. No Spring, no Docker, seconds.
 *
 * It proves what the CODE decides: a swallowed error, an error inside a 200, the order of the steps.
 * It does not prove transactions, commits, redelivery or drivers: that is FlowStepFailureIT.
 *
 * Fakes written by hand instead of mocks: they count effects, which is what matters, and do not depend on the Java version.
 * If the fix changes the collaborators, change the fakes, never the assertions.
 */
class FlowStepFailureTest {

    // ADJUST: the project's message, service and collaborators
    private static final OrderPlaced ORDER = new OrderPlaced("o-1", "c-1", "SKU-1", 2, new BigDecimal("150.00"));

    private final List<String> applied = new ArrayList<>();
    private String failingStep = "";

    private final FulfillmentService service = new FulfillmentService(new FakeOrders(), new FakeLedger(), new FakePayment(),
            new FakeShipping(), new FakeRedis());

    /** Never marked as a known failure: if the flow does not work without a failure, the other tests prove nothing. */
    @Test
    void everyStepRunsOnceAndInOrder() {
        service.fulfill(ORDER);

        assertThat(applied).containsExactly("order", "stock", "charge", "ledger", "points", "shipment", "invoice", "complete");
    }

    @Test
    @KnownFailure(id = "F1", scenario = "order-fulfillment-07-invoice-error",
            description = "the invoice error dies in the catch and the order is completed without an invoice")
    void orderIsNotCompletedWithoutAnInvoice() {
        failingStep = "invoice";

        assertThatThrownBy(() -> service.fulfill(ORDER)).isInstanceOf(StepFailure.class);
        assertThat(applied).doesNotContain("complete");
    }

    @Test
    @KnownFailure(id = "F2", scenario = "order-fulfillment-03-charge-error-in-body",
            description = "a refused charge (200 with an error in the body) is taken as paid")
    void chargeRefusedInsideA200IsAnError() {
        assertThatThrownBy(() -> paymentAnswering("{\"status\": \"ERROR\"}").charge(ORDER)).isInstanceOf(RuntimeException.class);
    }

    @Test
    @KnownFailure(id = "F2", scenario = "order-fulfillment-03-charge-empty-body",
            description = "an empty 200 is taken as paid")
    void chargeWithoutAConfirmationIsAnError() {
        assertThatThrownBy(() -> paymentAnswering("").charge(ORDER)).isInstanceOf(RuntimeException.class);
    }

    @Test
    @KnownFailure(id = "F3", scenario = "order-fulfillment-06-shipment-error-in-body",
            description = "a refused shipment (200 with an error in the body) is taken as scheduled")
    void shipmentRefusedInsideA200IsAnError() {
        var rest = new RestTemplate();
        MockRestServiceServer.createServer(rest).expect(requestTo("http://shipping/shipments"))
                .andRespond(withSuccess("{\"status\": \"ERROR\"}", MediaType.APPLICATION_JSON));

        assertThatThrownBy(() -> new ShippingClient(rest, "http://shipping").schedule(ORDER)).isInstanceOf(RuntimeException.class);
    }

    // ------------------------------------------------------------------ support

    private static PaymentClient paymentAnswering(String body) {
        var rest = new RestTemplate();
        MockRestServiceServer.createServer(rest).expect(requestTo("http://payment/charges"))
                .andRespond(withSuccess(body, MediaType.APPLICATION_JSON));
        return new PaymentClient(rest, "http://payment");
    }

    private static class StepFailure extends RuntimeException {
        StepFailure(String step) {
            super("injected failure in " + step);
        }
    }

    private void apply(String step) {
        if (step.equals(failingStep)) {
            throw new StepFailure(step);
        }
        applied.add(step);
    }

    // ADJUST: one fake per collaborator, overriding only the methods that write
    private class FakeOrders extends OrderRepository {
        FakeOrders() {
            super(null);
        }

        @Override
        public boolean insertIfNew(OrderPlaced order) {
            apply("order");
            return true;
        }

        @Override
        public void decreaseStock(OrderPlaced order) {
            apply("stock");
        }

        @Override
        public void markCompleted(String orderId) {
            apply("complete");
        }
    }

    private class FakeLedger extends LedgerRepository {
        FakeLedger() {
            super(null);
        }

        @Override
        public void saveEntry(OrderPlaced order) {
            apply("ledger");
        }

        @Override
        public void saveInvoice(OrderPlaced order) {
            apply("invoice");
        }
    }

    private class FakePayment extends PaymentClient {
        FakePayment() {
            super(null, "");
        }

        @Override
        public void charge(OrderPlaced order) {
            apply("charge");
        }
    }

    private class FakeShipping extends ShippingClient {
        FakeShipping() {
            super(null, "");
        }

        @Override
        public void schedule(OrderPlaced order) {
            apply("shipment");
        }
    }

    private class FakeRedis extends StringRedisTemplate {
        @Override
        @SuppressWarnings("unchecked")
        public ValueOperations<String, String> opsForValue() {
            return (ValueOperations<String, String>) Proxy.newProxyInstance(getClass().getClassLoader(),
                    new Class<?>[] {ValueOperations.class}, (proxy, method, args) -> {
                        apply("points");
                        return 1L;
                    });
        }
    }
}
