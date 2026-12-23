package com.example.enrollments.partners;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class AccessClient {

    private final RestClient http;

    public AccessClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://access.internal:8080").build();
    }

    public void grant(String enrollmentId, String studentId) {
        http.post().uri("/access-grants").body(Map.of("enrollmentId", enrollmentId, "studentId", studentId)).retrieve().toBodilessEntity();
    }
}
