package com.example.app.payment; // ADJUST

import com.example.app.idempotency.IdempotencyService; // ADJUST
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import java.math.BigDecimal;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/**
 * Example of using IdempotencyService in a POST with an effect.
 *
 * - Idempotency-Key is mandatory (400 if absent, through header validation).
 * - The effect (charge) runs INSIDE the IdempotencyService transaction: the service's @Transactional
 *   (REQUIRED propagation) joins it, so effect and stored response commit together.
 * - Unique(order_id) on charge still exists: it protects the domain even with different keys.
 */
@Validated
@RestController
public class PaymentControllerExample {

    private final IdempotencyService idempotency;
    private final PaymentService payments; // ADJUST: the project's real service

    public PaymentControllerExample(IdempotencyService idempotency, PaymentService payments) {
        this.idempotency = idempotency;
        this.payments = payments;
    }

    @PostMapping("/payments")
    public ResponseEntity<String> charge(
            @RequestHeader("Idempotency-Key") @NotBlank @Size(max = 200) String idempotencyKey,
            @Valid @RequestBody ChargeRequest req) {
        return idempotency.execute("POST /payments", idempotencyKey, req,
                () -> ResponseEntity.status(HttpStatus.CREATED).body(payments.charge(req)));
    }

    public record ChargeRequest(@NotBlank String orderId, @NotNull @Positive BigDecimal amount) {}

    public record ChargeResponse(String chargeId, String orderId, String status) {}

    /** ADJUST: minimum contract expected from the payment service (annotated with @Transactional). */
    public interface PaymentService {
        ChargeResponse charge(ChargeRequest req);
    }
}
