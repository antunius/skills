package com.example.store;

import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {
    private final OrderRepository orders;
    private final CustomerRepository customers;
    private final StockRepository stockRepository;
    private final OutboxRepository outbox;

    public OrderService(OrderRepository orders, CustomerRepository customers,
                         StockRepository stockRepository, OutboxRepository outbox) {
        this.orders = orders;
        this.customers = customers;
        this.stockRepository = stockRepository;
        this.outbox = outbox;
    }

    @Transactional
    public Order create(NewOrder cmd) {
        Order order = orders.save(Order.from(cmd));
        outbox.save(OutboxEvent.of("order", order.getId(), "OrderCreated", order));
        return order;
    }

    @Transactional
    public void reserve(long id, int qty) {
        var e = stockRepository.findById(id).orElseThrow();
        if (e.getQuantity() < qty) {
            throw new IllegalStateException("insufficient stock");
        }
        e.setQuantity(e.getQuantity() - qty);   // @Version detects the race on flush
    }

    @Transactional
    public Customer register(NewCustomer cmd) {
        try {
            return customers.save(Customer.from(cmd));   // unique(email) is the lock
        } catch (DataIntegrityViolationException e) {
            throw new IllegalArgumentException("email already registered");
        }
    }
}
