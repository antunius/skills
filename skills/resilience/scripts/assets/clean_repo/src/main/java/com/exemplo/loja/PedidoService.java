package com.exemplo.loja;

import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PedidoService {
    private final PedidoRepository pedidos;
    private final ClienteRepository clientes;
    private final EstoqueRepository estoqueRepository;
    private final OutboxRepository outbox;

    public PedidoService(PedidoRepository pedidos, ClienteRepository clientes,
                         EstoqueRepository estoqueRepository, OutboxRepository outbox) {
        this.pedidos = pedidos;
        this.clientes = clientes;
        this.estoqueRepository = estoqueRepository;
        this.outbox = outbox;
    }

    @Transactional
    public Pedido criar(NovoPedido cmd) {
        Pedido pedido = pedidos.save(Pedido.de(cmd));
        outbox.save(OutboxEvent.of("pedido", pedido.getId(), "PedidoCriado", pedido));
        return pedido;
    }

    @Transactional
    public void reservar(long id, int qtd) {
        var e = estoqueRepository.findById(id).orElseThrow();
        if (e.getQuantidade() < qtd) {
            throw new IllegalStateException("estoque insuficiente");
        }
        e.setQuantidade(e.getQuantidade() - qtd);   // @Version detecta a corrida no flush
    }

    @Transactional
    public Cliente registrar(NovoCliente cmd) {
        try {
            return clientes.save(Cliente.de(cmd));   // unique(email) é a trava
        } catch (DataIntegrityViolationException e) {
            throw new IllegalArgumentException("e-mail já cadastrado");
        }
    }
}
