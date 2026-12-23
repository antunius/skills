package com.example.store.order;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {

    private final OrderRepository orderRepository;

    public OrderService(OrderRepository orderRepository) {
        this.orderRepository = orderRepository;
    }

    @Transactional
    public Order create(CreateOrderRequest request) {
        if (orderRepository.existsByCustomerIdAndCartId(request.customerId(), request.cartId())) {
            throw new DuplicateOrderException(request.cartId());
        }
        return orderRepository.save(new Order(request.customerId(), request.cartId(), request.total()));
    }
}
