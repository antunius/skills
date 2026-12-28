package com.example.payments.gateway;

import java.util.UUID;

final class RequestKeys {

    private RequestKeys() {
    }

    static String next() {
        return UUID.randomUUID().toString();
    }
}
