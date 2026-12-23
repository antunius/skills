package com.example.app.order; // ADJUST

import com.example.app.inbox.InboxRepository; // ADJUST
import com.example.app.saga.SagaDefinition;
import com.example.app.saga.SagaDefinition.Context;
import com.example.app.saga.SagaDefinition.Step;
import com.example.app.saga.SagaDefinition.PermanentRejection;
import com.example.app.saga.SagaDefinition.Type;
import com.example.app.saga.SagaOrchestrator;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import java.util.function.Function;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.RestClient;

/**
 * Example: order → stock reservation → charge → delivery → confirmation + e-mail.
 *
 * BEFORE: the steps ran in sequence in the endpoint's (or listener's) method.
 * AFTER: the endpoint/listener only writes order + saga and responds; the SagaOrchestrator executes the steps.
 * The endpoint returns 202 with the order in PROCESSING, and the client queries the status.
 */
@Configuration
public class OrderSagaExample {

    public static final String TYPE = "order";

    /** The RestClient needs connect/read timeouts, and their sum must be shorter than the orchestrator's LEASE. */
    @Bean
    SagaDefinition orderSaga(JdbcTemplate jdbc, RestClient partners) {
        return new SagaDefinition(TYPE, Duration.ofMinutes(10), List.of( // ADJUST: business deadline
                // first step = last one to be compensated: the order only becomes CANCELLED with everything undone
                step("order", Type.COMPENSABLE,
                        ctx -> null,
                        ctx -> changeStatus(jdbc, ctx.businessKey(), "CANCELLED")),
                step("stock", Type.COMPENSABLE,
                        ctx -> post(partners, "/stock/reservations", ctx.key(), ctx.payload()),
                        ctx -> post(partners, "/stock/reservations/cancellations", ctx.compensationKey(), original(ctx))),
                step("payment", Type.POINT_OF_NO_RETURN,
                        ctx -> post(partners, "/charges", ctx.key(), ctx.payload()),
                        ctx -> post(partners, "/charges/refunds", ctx.compensationKey(), original(ctx))),
                step("delivery", Type.RETRIABLE,
                        ctx -> post(partners, "/deliveries", ctx.key(), ctx.payload()),
                        ctx -> { }),
                // local step. The e-mail goes out from here through the outbox (patterns/outbox), never before the point of no return
                step("confirmation", Type.RETRIABLE,
                        ctx -> {
                            changeStatus(jdbc, ctx.businessKey(), "CONFIRMED");
                            return null;
                        },
                        ctx -> { })));
    }

    /** Conditional: repeating has no effect, and a final state is never overwritten. */
    private static void changeStatus(JdbcTemplate jdbc, String orderId, String status) {
        jdbc.update("update orders set status = ? where id = ? and status = 'PROCESSING'", status, orderId);
    }

    /** The destination cancels by the original key, even if it has never seen it. */
    private static Map<String, String> original(Context ctx) {
        return Map.of("originalKey", ctx.key());
    }

    private static String post(RestClient http, String uri, String key, Object body) {
        try {
            return http.post().uri(uri)
                    .header("Idempotency-Key", key)
                    .header("Content-Type", "application/json")
                    .body(body)
                    .retrieve().body(String.class);
        } catch (HttpClientErrorException e) {
            // 408/409/425/429 = try later (409: the same key is still being processed there).
            // 401/403 = our credential, not a business refusal: retries and ends in an alert.  ADJUST to the contract
            if (List.of(401, 403, 408, 409, 425, 429).contains(e.getStatusCode().value())) {
                throw e;
            }
            throw new PermanentRejection(uri + " responded " + e.getStatusCode().value(), e);
        }
    }

    private static Step step(String name, Type type, Function<Context, String> execute, Consumer<Context> compensate) {
        return new Step() {
            @Override public String name() { return name; }
            @Override public Type type() { return type; }
            @Override public String execute(Context ctx) { return execute.apply(ctx); }
            @Override public void compensate(Context ctx) { compensate.accept(ctx); }
        };
    }

    /** Entry through the endpoint and through Kafka: no remote call here. */
    @Service
    public static class OrderIntake {

        private final JdbcTemplate jdbc;
        private final InboxRepository inbox;
        private final SagaOrchestrator sagas;

        public OrderIntake(JdbcTemplate jdbc, InboxRepository inbox, SagaOrchestrator sagas) {
            this.jdbc = jdbc;
            this.inbox = inbox;
            this.sagas = sagas;
        }

        /** Called by the controller, which responds 202. orderId comes from the client or from the Idempotency-Key. */
        @Transactional
        public void receive(String orderId, String payloadJson) {
            jdbc.update("insert into orders (id, status) values (?, 'PROCESSING') on conflict (id) do nothing", orderId);
            sagas.start(TYPE, orderId, payloadJson);
        }

        /** inbox + order + saga in a single commit. Takes milliseconds: does not exceed max.poll.interval.ms. */
        @KafkaListener(topics = "orders.received", groupId = "order-service") // ADJUST
        @Transactional
        public void onOrderReceived(OrderReceived event) {
            if (inbox.register("order-service.received", event.eventId(), "orders.received", 0, 0) == 0) {
                return;
            }
            receive(event.orderId(), event.payloadJson());
        }
    }

    public record OrderReceived(String eventId, String orderId, String payloadJson) {}
}
