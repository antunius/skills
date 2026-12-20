package com.example.estoque.reserva;

import com.example.estoque.produto.Produto;
import com.example.estoque.produto.ProdutoRepository;
import jakarta.persistence.EntityNotFoundException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class EstoqueService {

    private final ProdutoRepository produtoRepository;

    public EstoqueService(ProdutoRepository produtoRepository) {
        this.produtoRepository = produtoRepository;
    }

    @Transactional
    public int reservar(Long produtoId, int quantidade) {
        Produto produto = produtoRepository.findById(produtoId)
                .orElseThrow(() -> new EntityNotFoundException("produto " + produtoId));

        if (produto.getQuantidade() < quantidade) {
            throw new EstoqueInsuficienteException(produtoId, produto.getQuantidade(), quantidade);
        }

        produto.setQuantidade(produto.getQuantidade() - quantidade);
        produtoRepository.save(produto);
        return produto.getQuantidade();
    }
}
