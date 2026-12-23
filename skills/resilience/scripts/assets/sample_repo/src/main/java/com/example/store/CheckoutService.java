package com.example.store;

import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** Partial flow: several remote writes in sequence, in a transaction, in a loop and with a swallowed error. */
@Service
public class CheckoutService {
    private static final Logger log = LoggerFactory.getLogger(CheckoutService.class);

    private final ReservationClient reservationClient;
    private final PaymentGateway paymentGateway;
    private final DeliveryClient deliveryClient;
    private final NotificationClient notificationClient;

    public CheckoutService(ReservationClient reservationClient, PaymentGateway paymentGateway,
                           DeliveryClient deliveryClient, NotificationClient notificationClient) {
        this.reservationClient = reservationClient;
        this.paymentGateway = paymentGateway;
        this.deliveryClient = deliveryClient;
        this.notificationClient = notificationClient;
    }

    public void placeOrder(Order order) {
        reservationClient.reserve(order.getId());
        paymentGateway.charge(Charge.from(order));
        deliveryClient.schedule(order.getId());
        notificationClient.sendNotification(order.getId());
    }

    @Transactional
    public void cancel(Order order) {
        order.setStatus("CANCELLED");
        reservationClient.release(order.getId());
    }

    public void scheduleBatch(List<Order> orders) {
        for (Order p : orders) {
            deliveryClient.schedule(p.getId());
        }
    }

    public void pay(Order order) {
        try {
            paymentGateway.charge(Charge.from(order));
        } catch (Exception e) {
            log.error("failed to charge", e);
        }
    }
}
