package com.example.billing;

import java.time.LocalDate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClientException;

@Component
public class BillingJob {

    private static final Logger log = LoggerFactory.getLogger(BillingJob.class);

    private final InvoiceRepository invoices;
    private final PaymentGateway gateway;

    public BillingJob(InvoiceRepository invoices, PaymentGateway gateway) {
        this.invoices = invoices;
        this.gateway = gateway;
    }

    @Scheduled(cron = "0 0 2 * * *")
    public void chargeDueInvoices() {
        for (Invoice invoice : invoices.findByStatusAndDueDateLessThanEqual(Invoice.Status.DUE, LocalDate.now())) {
            try {
                invoice.paid(gateway.charge(invoice.getCustomerId(), invoice.getAmount()));
            } catch (RestClientException e) {
                log.warn("charge of invoice {} failed", invoice.getId(), e);
                invoice.failed();
            }
            invoices.save(invoice);
        }
    }
}
