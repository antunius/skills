package com.example.orders;

import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.*;

@FeignClient(name = "payments", url = "${clients.payments.url}")
interface PaymentClient {
    @PostMapping("/v1/charges")
    ChargeResult authorize(@RequestBody Charge charge);

    @PostMapping("/v1/charges/{id}/refund")
    ChargeResult refund(@PathVariable("id") String id);
}
