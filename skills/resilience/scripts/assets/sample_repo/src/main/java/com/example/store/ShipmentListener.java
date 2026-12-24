package com.example.store;

import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.transaction.annotation.Transactional;

class ShipmentListener {
    private final StockRepository stock;
    private final MongoTemplate mongo;

    ShipmentListener(StockRepository stock, MongoTemplate mongo) {
        this.stock = stock;
        this.mongo = mongo;
    }

    // RES-CONS-06: the transaction covers only the first write
    @KafkaListener(topics = "shipments")
    @Transactional
    void on(ShipmentEvent event) {
        stock.save(new Stock(event.eventId(), event.quantity()));
        mongo.insert(event);
    }
}
