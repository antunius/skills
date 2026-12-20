package com.example.pedidos.pedido;

import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.time.Instant;

@Entity
public class HistoricoPedido {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private Long pedidoId;
    private String evento;
    private Instant em = Instant.now();

    protected HistoricoPedido() {
    }

    public HistoricoPedido(Long pedidoId, String evento) {
        this.pedidoId = pedidoId;
        this.evento = evento;
    }
}
