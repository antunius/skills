package com.example.payments.payment;

import com.example.payments.gateway.ChargeRequest;
import com.example.payments.gateway.ChargeResponse;
import com.example.payments.gateway.PaymentGatewayClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PaymentService {

    private final PaymentGatewayClient gateway;
    private final PaymentRepository repository;

    public PaymentService(PaymentGatewayClient gateway, PaymentRepository repository) {
        this.gateway = gateway;
        this.repository = repository;
    }

    @Transactional
    public Payment pay(Long orderId, long amountCents, String cardToken) {
        ChargeResponse response = gateway.charge(
                new ChargeRequest(amountCents, "BRL", cardToken, "Order " + orderId));

        PaymentStatus status = "succeeded".equals(response.status())
                ? PaymentStatus.APPROVED
                : PaymentStatus.DECLINED;

        return repository.save(new Payment(orderId, amountCents, response.chargeId(), status));
    }
}
