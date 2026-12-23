package com.example.enrollments.partners;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class SeatClient {

    private final RestClient http;

    public SeatClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://seats.internal:8080").build();
    }

    public void reserve(String enrollmentId, String classId) {
        http.post().uri("/reservations").body(Map.of("enrollmentId", enrollmentId, "classId", classId)).retrieve().toBodilessEntity();
    }
}
