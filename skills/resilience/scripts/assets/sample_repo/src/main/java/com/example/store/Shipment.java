package com.example.store;

import org.springframework.data.annotation.Id;
import org.springframework.data.mongodb.core.index.Indexed;
import org.springframework.data.mongodb.core.mapping.Document;

@Document("shipments")
class Shipment {
    @Id
    private String id;
    // RES-MONGO-02: nothing creates it, auto-index-creation is off
    @Indexed(unique = true)
    private String trackingCode;
    private String customerId;
    private String carrier;
}
