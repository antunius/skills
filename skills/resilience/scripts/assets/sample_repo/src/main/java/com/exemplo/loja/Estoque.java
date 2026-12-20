package com.exemplo.loja;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Estoque {
    @Id
    private Long id;
    private int quantidade;

    public int getQuantidade() { return quantidade; }
    public void setQuantidade(int quantidade) { this.quantidade = quantidade; }
}
