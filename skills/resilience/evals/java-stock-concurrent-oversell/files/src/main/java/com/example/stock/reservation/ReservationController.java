package com.example.stock.reservation;

import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class ReservationController {

    public record ReservationRequest(int quantity) {}
    public record ReservationResponse(Long productId, int remaining) {}

    private final StockService stockService;

    public ReservationController(StockService stockService) {
        this.stockService = stockService;
    }

    @PostMapping("/products/{productId}/reservations")
    public ReservationResponse reserve(@PathVariable Long productId, @RequestBody ReservationRequest request) {
        int remaining = stockService.reserve(productId, request.quantity());
        return new ReservationResponse(productId, remaining);
    }
}
