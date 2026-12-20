package com.example.contas.conta;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import java.math.BigDecimal;

@Entity
public class Conta {

    @Id
    private String id;

    private String clienteId;
    private BigDecimal saldo = BigDecimal.ZERO;

    protected Conta() {
    }

    public Conta(String id, String clienteId) {
        this.id = id;
        this.clienteId = clienteId;
    }

    public String getId() { return id; }
    public String getClienteId() { return clienteId; }
    public BigDecimal getSaldo() { return saldo; }
    public void setSaldo(BigDecimal saldo) { this.saldo = saldo; }
}
