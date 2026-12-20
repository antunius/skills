package com.exemplo.loja;

import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PedidoService {
    private final PedidoRepository pedidos;
    private final ClienteRepository clientes;
    private final EstoqueRepository estoqueRepository;
    private final KafkaTemplate<String, Object> kafkaTemplate;

    public PedidoService(PedidoRepository pedidos, ClienteRepository clientes,
                         EstoqueRepository estoqueRepository, KafkaTemplate<String, Object> kafkaTemplate) {
        this.pedidos = pedidos;
        this.clientes = clientes;
        this.estoqueRepository = estoqueRepository;
        this.kafkaTemplate = kafkaTemplate;
    }

    @Transactional
    public Pedido criar(NovoPedido cmd) {
        Pedido pedido = pedidos.save(Pedido.de(cmd));
        kafkaTemplate.send("pedidos", pedido.getId().toString(), new PedidoCriado(pedido.getId()));
        return pedido;
    }

    @Transactional
    public void reservar(long id, int qtd) {
        var e = estoqueRepository.findById(id).orElseThrow();
        if (e.getQuantidade() < qtd) {
            throw new IllegalStateException("estoque insuficiente");
        }
        e.setQuantidade(e.getQuantidade() - qtd);
    }

    @Transactional
    public Cliente registrar(NovoCliente cmd) {
        if (clientes.existsByEmail(cmd.email())) {
            throw new IllegalArgumentException("e-mail já cadastrado");
        }
        return clientes.save(Cliente.de(cmd));
    }
}
