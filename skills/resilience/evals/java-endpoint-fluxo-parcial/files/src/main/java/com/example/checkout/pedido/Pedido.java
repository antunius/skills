package com.example.checkout.pedido;

import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.math.BigDecimal;
import java.time.Instant;

@Entity
public class Pedido {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private String sku;
    private int quantidade;
    private BigDecimal valor;
    private String status = "CRIADO";
    private Instant criadoEm = Instant.now();

    protected Pedido() {
    }

    public Pedido(String sku, int quantidade, BigDecimal valor) {
        this.sku = sku;
        this.quantidade = quantidade;
        this.valor = valor;
    }

    public Long getId() { return id; }
    public String getSku() { return sku; }
    public int getQuantidade() { return quantidade; }
    public BigDecimal getValor() { return valor; }
    public String getStatus() { return status; }
    public void setStatus(String status) { this.status = status; }
}
