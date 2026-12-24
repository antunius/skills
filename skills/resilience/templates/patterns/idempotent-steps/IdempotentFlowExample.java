package com.example.app; // ADJUST

import org.springframework.stereotype.Service;

/**
 * Flow with several steps in different stores, where the redelivery can repeat everything without repeating any effect.
 *
 * BEFORE: @Transactional around all the steps. It covered one database: when a later step failed, the first database went back
 * and the others kept their writes, which the redelivery applied again. It also held a connection during the HTTP calls.
 *
 * AFTER:
 * - each step commits on its own and has a stable key (the order id), so repeating it changes nothing;
 * - no step swallows its error: the message is only done when all of them are;
 * - the order stays RECEIVED until the end, so an unfinished flow is visible in the table, not only in the logs;
 * - what may be refused for good comes before what is hard to undo.
 *
 * Use it when every destination accepts a key and every step can simply be repeated. If a step can be REFUSED after another
 * one that has to be undone, this is not enough: use the saga (templates/patterns/saga/). Here, a shipment refused for good
 * after the charge goes to the dead letter topic with the customer already charged: somebody has to decide.
 */
@Service
public class FulfillmentService {

    private final OrderRepository orderRepository;
    private final LedgerRepository ledgerRepository;
    private final PaymentClient paymentClient;
    private final ShippingClient shippingClient;
    private final PointsRepository pointsRepository;

    public FulfillmentService(OrderRepository orderRepository, LedgerRepository ledgerRepository, PaymentClient paymentClient,
                              ShippingClient shippingClient, PointsRepository pointsRepository) {
        this.orderRepository = orderRepository;
        this.ledgerRepository = ledgerRepository;
        this.paymentClient = paymentClient;
        this.shippingClient = shippingClient;
        this.pointsRepository = pointsRepository;
    }

    public void fulfill(OrderPlaced order) {
        if (orderRepository.isCompleted(order.orderId())) {
            return;                                             // duplicate of a finished order
        }
        orderRepository.receive(order);                         // order + stock: same database, one short transaction
        paymentClient.charge(order);
        ledgerRepository.saveEntry(order);
        pointsRepository.addOnce(order);
        shippingClient.schedule(order);
        ledgerRepository.saveInvoice(order);                    // an error goes up: the redelivery comes back here
        orderRepository.markCompleted(order.orderId());
    }
}
