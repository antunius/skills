package com.example.store;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    private final OrderService service;
    private final IdempotencyStore idempotency;

    public OrderController(OrderService service, IdempotencyStore idempotency) {
        this.service = service;
        this.idempotency = idempotency;
    }

    @PostMapping("/orders")
    public ResponseEntity<Order> create(@RequestHeader("Idempotency-Key") String key, @RequestBody NewOrder cmd) {
        return idempotency.execute(key, cmd, () -> ResponseEntity.status(201).body(service.create(cmd)));
    }
}
