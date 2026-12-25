package com.example.orders;

import java.util.List;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;

@RestController
class OrderController {
    private final OrderService service;

    OrderController(OrderService service) { this.service = service; }

    /** Customer places the order; ~2% of the traffic, all of the revenue. */
    @PostMapping("/orders")
    @ResponseStatus(HttpStatus.CREATED)
    Order create(@RequestBody NewOrder body) { return service.create(body); }

    /** Customer returns the order. */
    @PostMapping("/orders/{id}/refund")
    void refund(@PathVariable String id) { service.refund(id); }

    /** Customer follows the order; the app polls this every 30 s. */
    @GetMapping("/orders/{id}")
    Order get(@PathVariable String id) { return service.get(id); }

    /** Home page; ~90% of the traffic. */
    @GetMapping("/products")
    List<Product> products() { return service.products(); }

    /** Used by two people in the back office. */
    @PostMapping("/admin/reindex")
    void reindex() { service.reindex(); }
}
