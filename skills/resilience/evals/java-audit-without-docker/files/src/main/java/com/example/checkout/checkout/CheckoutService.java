package com.example.checkout.checkout;

import com.example.checkout.shipping.ShippingQuote;
import com.example.checkout.shipping.ShippingQuoteRequest;
import com.example.checkout.shipping.ShippingClient;
import java.math.BigDecimal;
import org.springframework.stereotype.Service;

@Service
public class CheckoutService {

    private static final String WAREHOUSE_ZIP = "06454-000";

    private final ShippingClient shippingClient;

    public CheckoutService(ShippingClient shippingClient) {
        this.shippingClient = shippingClient;
    }

    public CheckoutSummary summarize(CheckoutRequest request) {
        BigDecimal subtotal = request.items().stream()
                .map(i -> i.unitPrice().multiply(BigDecimal.valueOf(i.quantity())))
                .reduce(BigDecimal.ZERO, BigDecimal::add);
        BigDecimal weight = request.items().stream()
                .map(i -> i.weightKg().multiply(BigDecimal.valueOf(i.quantity())))
                .reduce(BigDecimal.ZERO, BigDecimal::add);

        ShippingQuote quote = shippingClient.quote(new ShippingQuoteRequest(WAREHOUSE_ZIP, request.destinationZip(), weight, subtotal));

        return new CheckoutSummary(subtotal, quote.amount(), quote.deliveryDays(), subtotal.add(quote.amount()));
    }
}
