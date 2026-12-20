package com.example.loja.pedido;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PedidoService {

    private final PedidoRepository pedidoRepository;

    public PedidoService(PedidoRepository pedidoRepository) {
        this.pedidoRepository = pedidoRepository;
    }

    @Transactional
    public Pedido criar(CriarPedidoRequest request) {
        if (pedidoRepository.existsByClienteIdAndCarrinhoId(request.clienteId(), request.carrinhoId())) {
            throw new PedidoDuplicadoException(request.carrinhoId());
        }
        return pedidoRepository.save(new Pedido(request.clienteId(), request.carrinhoId(), request.total()));
    }
}
