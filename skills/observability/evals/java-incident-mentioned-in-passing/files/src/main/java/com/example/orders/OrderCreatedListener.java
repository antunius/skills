package com.example.orders;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

/** Sends the confirmation e-mail. The customer waits for it to know that the order went through. */
@Component
class OrderCreatedListener {
    @KafkaListener(id = "order-confirmation", topics = "orders.created")
    void on(OrderCreated event) { /* renders and sends the e-mail */ }
}
