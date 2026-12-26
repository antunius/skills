package com.example.orders;

import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.*;

@FeignClient(name = "stock", url = "${clients.stock.url}")
interface StockClient {
    @GetMapping("/v1/stock/{sku}")
    Availability availability(@PathVariable("sku") String sku);

    @PostMapping("/v1/stock/{sku}/reservations")
    void reserve(@PathVariable("sku") String sku, @RequestBody Reservation reservation);
}
