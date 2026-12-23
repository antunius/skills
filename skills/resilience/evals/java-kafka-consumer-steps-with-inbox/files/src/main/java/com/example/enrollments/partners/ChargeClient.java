package com.example.enrollments.partners;

import java.math.BigDecimal;
import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class ChargeClient {

    private final RestClient http;

    public ChargeClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://charge.internal:8080").build();
    }

    public void chargeFee(String enrollmentId, BigDecimal amount) {
        http.post().uri("/fees").body(Map.of("enrollmentId", enrollmentId, "amount", amount)).retrieve().toBodilessEntity();
    }
}
