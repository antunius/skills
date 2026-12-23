package com.example.payments.payment;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PaymentController {

    public record PayRequest(long amountCents, String cardToken) {}

    private final PaymentService service;

    public PaymentController(PaymentService service) {
        this.service = service;
    }

    @PostMapping("/orders/{orderId}/payment")
    @ResponseStatus(HttpStatus.CREATED)
    public Payment pay(@PathVariable Long orderId, @RequestBody PayRequest request) {
        return service.pay(orderId, request.amountCents(), request.cardToken());
    }
}
