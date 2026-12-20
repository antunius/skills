package com.example.pedidos.pedido;

import jakarta.persistence.CascadeType;
import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.OneToMany;
import java.math.BigDecimal;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

@Entity
public class Pedido {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private String clienteId;
    private BigDecimal total;
    private String status = "CRIADO";
    private Instant criadoEm = Instant.now();

    @OneToMany(mappedBy = "pedido", cascade = CascadeType.ALL)
    private List<ItemPedido> itens = new ArrayList<>();

    protected Pedido() {
    }

    public Pedido(String clienteId) {
        this.clienteId = clienteId;
        this.total = BigDecimal.ZERO;
    }

    public void adicionarItem(String sku, int quantidade, BigDecimal precoUnitario) {
        itens.add(new ItemPedido(this, sku, quantidade, precoUnitario));
        total = total.add(precoUnitario.multiply(BigDecimal.valueOf(quantidade)));
    }

    public Long getId() { return id; }
    public String getClienteId() { return clienteId; }
    public BigDecimal getTotal() { return total; }
    public String getStatus() { return status; }
    public List<ItemPedido> getItens() { return itens; }
}
