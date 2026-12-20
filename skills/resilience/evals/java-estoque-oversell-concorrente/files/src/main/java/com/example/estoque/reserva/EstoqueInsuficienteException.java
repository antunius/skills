package com.example.estoque.reserva;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.ResponseStatus;

@ResponseStatus(HttpStatus.CONFLICT)
public class EstoqueInsuficienteException extends RuntimeException {
    public EstoqueInsuficienteException(Long produtoId, int disponivel, int solicitado) {
        super("produto " + produtoId + ": disponível " + disponivel + ", solicitado " + solicitado);
    }
}
