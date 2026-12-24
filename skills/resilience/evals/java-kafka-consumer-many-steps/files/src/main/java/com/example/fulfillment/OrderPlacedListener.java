package com.example.fulfillment;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

@Component
public class OrderPlacedListener {

    private final ObjectMapper objectMapper;
    private final FulfillmentService fulfillmentService;

    public OrderPlacedListener(ObjectMapper objectMapper, FulfillmentService fulfillmentService) {
        this.objectMapper = objectMapper;
        this.fulfillmentService = fulfillmentService;
    }

    @KafkaListener(topics = "orders.placed")
    public void on(String payload) throws JsonProcessingException {
        fulfillmentService.fulfill(objectMapper.readValue(payload, OrderPlaced.class));
    }
}
