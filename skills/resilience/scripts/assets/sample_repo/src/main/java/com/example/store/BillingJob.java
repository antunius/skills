package com.example.store;

import java.math.BigDecimal;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class BillingJob {
    private final RestTemplate rest;

    public BillingJob(RestTemplate rest) {
        this.rest = rest;
    }

    // RES-JOB-01: with three pods, the monthly fee is charged three times
    @Scheduled(cron = "0 0 2 1 * *")
    public void chargeMonthlyFee() {
        rest.postForObject("/fees", new BigDecimal("9.90"), String.class);
    }
}
