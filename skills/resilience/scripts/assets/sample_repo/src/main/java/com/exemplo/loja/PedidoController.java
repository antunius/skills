package com.exemplo.loja;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PedidoController {
    private final PedidoService service;

    public PedidoController(PedidoService service) {
        this.service = service;
    }

    @PostMapping("/pedidos")
    public ResponseEntity<Pedido> criar(@RequestBody NovoPedido cmd) {
        return ResponseEntity.status(201).body(service.criar(cmd));
    }
}
