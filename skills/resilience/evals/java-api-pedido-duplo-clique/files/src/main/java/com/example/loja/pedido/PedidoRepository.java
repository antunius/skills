package com.example.loja.pedido;

import org.springframework.data.jpa.repository.JpaRepository;

public interface PedidoRepository extends JpaRepository<Pedido, Long> {

    boolean existsByClienteIdAndCarrinhoId(String clienteId, String carrinhoId);
}
