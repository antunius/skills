package com.example.store;

import org.springframework.data.annotation.Id;
import org.springframework.data.mongodb.core.mapping.Document;

@Document("shipments")
class Shipment {
    @Id
    private String id;
    private String trackingCode;
    private String customerId;
    private String carrier;
}
