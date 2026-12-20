package com.exemplo.loja;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PedidoController {
    private final PedidoService service;
    private final IdempotencyStore idempotency;

    public PedidoController(PedidoService service, IdempotencyStore idempotency) {
        this.service = service;
        this.idempotency = idempotency;
    }

    @PostMapping("/pedidos")
    public ResponseEntity<Pedido> criar(@RequestHeader("Idempotency-Key") String key, @RequestBody NovoPedido cmd) {
        return idempotency.execute(key, cmd, () -> ResponseEntity.status(201).body(service.criar(cmd)));
    }
}
