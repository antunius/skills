package com.example.orders.order;

import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {

    static final String ORDER_CREATED_TOPIC = "orders.order-created";

    private final OrderRepository orderRepository;
    private final OrderHistoryRepository historyRepository;
    private final KafkaTemplate<String, Object> kafkaTemplate;

    public OrderService(OrderRepository orderRepository,
                         OrderHistoryRepository historyRepository,
                         KafkaTemplate<String, Object> kafkaTemplate) {
        this.orderRepository = orderRepository;
        this.historyRepository = historyRepository;
        this.kafkaTemplate = kafkaTemplate;
    }

    @Transactional
    public Order create(CreateOrderRequest request) {
        Order order = new Order(request.customerId());
        request.items().forEach(i -> order.addItem(i.sku(), i.quantity(), i.unitPrice()));
        orderRepository.save(order);

        OrderCreatedEvent event = new OrderCreatedEvent(
                order.getId(),
                order.getCustomerId(),
                order.getTotal(),
                order.getItems().stream()
                        .map(i -> new OrderCreatedEvent.Item(i.getSku(), i.getQuantity()))
                        .toList());
        kafkaTemplate.send(ORDER_CREATED_TOPIC, String.valueOf(order.getId()), event);

        historyRepository.save(new OrderHistory(order.getId(), "CREATED"));
        return order;
    }
}
