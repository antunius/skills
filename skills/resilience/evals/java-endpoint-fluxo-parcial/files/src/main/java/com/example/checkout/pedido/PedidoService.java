package com.example.checkout.pedido;

import com.example.checkout.parceiros.EmailClient;
import com.example.checkout.parceiros.EntregaClient;
import com.example.checkout.parceiros.EstoqueClient;
import com.example.checkout.parceiros.PagamentoClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PedidoService {

    private final PedidoRepository pedidos;
    private final EstoqueClient estoque;
    private final PagamentoClient pagamento;
    private final EntregaClient entrega;
    private final EmailClient email;

    public PedidoService(PedidoRepository pedidos, EstoqueClient estoque, PagamentoClient pagamento,
                         EntregaClient entrega, EmailClient email) {
        this.pedidos = pedidos;
        this.estoque = estoque;
        this.pagamento = pagamento;
        this.entrega = entrega;
        this.email = email;
    }

    @Transactional
    public Pedido finalizar(NovoPedido novo) {
        Pedido pedido = pedidos.save(new Pedido(novo.sku(), novo.quantidade(), novo.valor()));

        estoque.reservar(pedido.getId(), novo.sku(), novo.quantidade());
        pagamento.cobrar(pedido.getId(), novo.valor());
        entrega.agendar(pedido.getId(), novo.cep());
        email.confirmar(pedido.getId(), novo.email());

        pedido.setStatus("CONFIRMADO");
        return pedido;
    }
}
