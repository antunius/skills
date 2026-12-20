package com.example.estoque.produto;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Produto {

    @Id
    private Long id;

    @Column(unique = true, nullable = false)
    private String sku;

    private String nome;

    private int quantidade;

    protected Produto() {
    }

    public Produto(Long id, String sku, String nome, int quantidade) {
        this.id = id;
        this.sku = sku;
        this.nome = nome;
        this.quantidade = quantidade;
    }

    public Long getId() { return id; }
    public String getSku() { return sku; }
    public String getNome() { return nome; }
    public int getQuantidade() { return quantidade; }
    public void setQuantidade(int quantidade) { this.quantidade = quantidade; }
}
