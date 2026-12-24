package com.example.fulfillment;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class FulfillmentService {

    private static final Logger log = LoggerFactory.getLogger(FulfillmentService.class);

    private final OrderRepository orderRepository;
    private final LedgerRepository ledgerRepository;
    private final PaymentClient paymentClient;
    private final ShippingClient shippingClient;
    private final StringRedisTemplate redis;

    public FulfillmentService(OrderRepository orderRepository, LedgerRepository ledgerRepository, PaymentClient paymentClient,
                              ShippingClient shippingClient, StringRedisTemplate redis) {
        this.orderRepository = orderRepository;
        this.ledgerRepository = ledgerRepository;
        this.paymentClient = paymentClient;
        this.shippingClient = shippingClient;
        this.redis = redis;
    }

    @Transactional
    public void fulfill(OrderPlaced order) {
        if (!orderRepository.insertIfNew(order)) {
            log.info("order {} already processed", order.orderId());
            return;
        }
        orderRepository.decreaseStock(order);
        paymentClient.charge(order);
        ledgerRepository.saveEntry(order);
        redis.opsForValue().increment("points:" + order.customerId(), order.total().longValue());
        shippingClient.schedule(order);
        try {
            ledgerRepository.saveInvoice(order);
        } catch (Exception e) {
            log.error("could not issue the invoice of order {}", order.orderId(), e);
        }
        orderRepository.markCompleted(order.orderId());
    }
}
