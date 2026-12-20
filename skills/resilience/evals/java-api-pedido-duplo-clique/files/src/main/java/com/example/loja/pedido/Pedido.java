package com.example.loja.pedido;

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

    private String clienteId;
    private String carrinhoId;
    private BigDecimal total;
    private String status;
    private Instant criadoEm = Instant.now();

    protected Pedido() {
    }

    public Pedido(String clienteId, String carrinhoId, BigDecimal total) {
        this.clienteId = clienteId;
        this.carrinhoId = carrinhoId;
        this.total = total;
        this.status = "AGUARDANDO_PAGAMENTO";
    }

    public Long getId() { return id; }
    public String getClienteId() { return clienteId; }
    public String getCarrinhoId() { return carrinhoId; }
    public BigDecimal getTotal() { return total; }
    public String getStatus() { return status; }
    public Instant getCriadoEm() { return criadoEm; }
}
