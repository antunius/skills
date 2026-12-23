package com.example.store;

import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {
    private final OrderRepository orders;
    private final CustomerRepository customers;
    private final StockRepository stockRepository;
    private final KafkaTemplate<String, Object> kafkaTemplate;

    public OrderService(OrderRepository orders, CustomerRepository customers,
                         StockRepository stockRepository, KafkaTemplate<String, Object> kafkaTemplate) {
        this.orders = orders;
        this.customers = customers;
        this.stockRepository = stockRepository;
        this.kafkaTemplate = kafkaTemplate;
    }

    @Transactional
    public Order create(NewOrder cmd) {
        Order order = orders.save(Order.from(cmd));
        kafkaTemplate.send("orders", order.getId().toString(), new OrderCreated(order.getId()));
        return order;
    }

    @Transactional
    public void reserve(long id, int qty) {
        var e = stockRepository.findById(id).orElseThrow();
        if (e.getQuantity() < qty) {
            throw new IllegalStateException("insufficient stock");
        }
        e.setQuantity(e.getQuantity() - qty);
    }

    @Transactional
    public Customer register(NewCustomer cmd) {
        if (customers.existsByEmail(cmd.email())) {
            throw new IllegalArgumentException("email already registered");
        }
        return customers.save(Customer.from(cmd));
    }
}
