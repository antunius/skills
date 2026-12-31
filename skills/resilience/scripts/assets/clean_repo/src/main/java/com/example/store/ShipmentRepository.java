package com.example.store;

import java.util.List;
import java.util.Optional;
import org.springframework.data.mongodb.repository.MongoRepository;

interface ShipmentRepository extends MongoRepository<Shipment, String> {
    Optional<Shipment> findByTrackingCode(String trackingCode);

    List<Shipment> findByCustomerId(String customerId);
}
