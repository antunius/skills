package com.example.pedidos.pedido;

import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PedidoService {

    static final String TOPICO_PEDIDO_CRIADO = "pedidos.pedido-criado";

    private final PedidoRepository pedidoRepository;
    private final HistoricoPedidoRepository historicoRepository;
    private final KafkaTemplate<String, Object> kafkaTemplate;

    public PedidoService(PedidoRepository pedidoRepository,
                         HistoricoPedidoRepository historicoRepository,
                         KafkaTemplate<String, Object> kafkaTemplate) {
        this.pedidoRepository = pedidoRepository;
        this.historicoRepository = historicoRepository;
        this.kafkaTemplate = kafkaTemplate;
    }

    @Transactional
    public Pedido criar(CriarPedidoRequest request) {
        Pedido pedido = new Pedido(request.clienteId());
        request.itens().forEach(i -> pedido.adicionarItem(i.sku(), i.quantidade(), i.precoUnitario()));
        pedidoRepository.save(pedido);

        PedidoCriadoEvent evento = new PedidoCriadoEvent(
                pedido.getId(),
                pedido.getClienteId(),
                pedido.getTotal(),
                pedido.getItens().stream()
                        .map(i -> new PedidoCriadoEvent.Item(i.getSku(), i.getQuantidade()))
                        .toList());
        kafkaTemplate.send(TOPICO_PEDIDO_CRIADO, String.valueOf(pedido.getId()), evento);

        historicoRepository.save(new HistoricoPedido(pedido.getId(), "CRIADO"));
        return pedido;
    }
}
