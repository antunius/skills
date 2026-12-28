package com.example.orders;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.ResponseStatus;

@ResponseStatus(HttpStatus.UNPROCESSABLE_ENTITY)
class ChargeDeclinedException extends RuntimeException {
    ChargeDeclinedException(String chargeId) { super("charge declined: " + chargeId); }
}
