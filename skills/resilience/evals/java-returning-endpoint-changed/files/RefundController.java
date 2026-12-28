package com.example.store;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.client.RestTemplate;

@RestController
public class RefundController {
    private final RestTemplate restTemplate;
    private final OrderRepository orders;

    public RefundController(RestTemplate restTemplate, OrderRepository orders) {
        this.restTemplate = restTemplate;
        this.orders = orders;
    }

    @PostMapping("/refunds")
    public ResponseEntity<Void> refund(@RequestBody Order order) {
        restTemplate.postForObject("http://payment-provider/refunds", order, String.class);
        orders.save(order);
        return ResponseEntity.ok().build();
    }
}
