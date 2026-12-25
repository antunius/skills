package com.example.store;

import java.util.concurrent.CompletableFuture;

public class InvoiceService {
    private final InvoiceGateway invoiceGateway;

    public InvoiceService(InvoiceGateway invoiceGateway) {
        this.invoiceGateway = invoiceGateway;
    }

    public void close(Order order) {
        issue(order);                                      // false means it failed, and nobody looks
    }

    private boolean issue(Order order) {
        try {
            invoiceGateway.issue(order.getId());
            return true;
        } catch (Exception e) {
            log.error("invoice not issued", e);
            return false;
        }
    }

    public void closeLater(Order order) {
        CompletableFuture.runAsync(() -> invoiceGateway.issue(order.getId()));
    }
}
