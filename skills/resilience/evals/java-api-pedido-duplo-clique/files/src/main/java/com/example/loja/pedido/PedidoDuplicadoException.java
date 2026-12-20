package com.example.loja.pedido;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.ResponseStatus;

@ResponseStatus(HttpStatus.CONFLICT)
public class PedidoDuplicadoException extends RuntimeException {
    public PedidoDuplicadoException(String carrinhoId) {
        super("já existe pedido para o carrinho " + carrinhoId);
    }
}
