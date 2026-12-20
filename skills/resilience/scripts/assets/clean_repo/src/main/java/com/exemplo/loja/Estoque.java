package com.exemplo.loja;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Version;

@Entity
public class Estoque {
    @Id
    private Long id;
    private int quantidade;
    @Version
    private long version;

    public int getQuantidade() { return quantidade; }
    public void setQuantidade(int quantidade) { this.quantidade = quantidade; }
}
