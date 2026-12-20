package com.example.pagamentos.pagamento;

import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.time.Instant;

@Entity
public class Pagamento {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private Long pedidoId;
    private long valorCentavos;
    private String chargeId;

    @Enumerated(EnumType.STRING)
    private StatusPagamento status;

    private Instant criadoEm = Instant.now();

    protected Pagamento() {
    }

    public Pagamento(Long pedidoId, long valorCentavos, String chargeId, StatusPagamento status) {
        this.pedidoId = pedidoId;
        this.valorCentavos = valorCentavos;
        this.chargeId = chargeId;
        this.status = status;
    }

    public Long getId() { return id; }
    public Long getPedidoId() { return pedidoId; }
    public long getValorCentavos() { return valorCentavos; }
    public String getChargeId() { return chargeId; }
    public StatusPagamento getStatus() { return status; }
}
