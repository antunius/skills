package com.example.store;

import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;

@FeignClient(name = "shipping", url = "${shipping.url}")
public interface ShippingClient {
    @GetMapping("/quotes/{zip}")
    Quote quote(@PathVariable("zip") String zip);
}
