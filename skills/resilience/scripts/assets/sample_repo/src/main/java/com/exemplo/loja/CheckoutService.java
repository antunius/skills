package com.exemplo.loja;

import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** Fluxo parcial: várias escritas remotas em sequência, em transação, em laço e com erro engolido. */
@Service
public class CheckoutService {
    private static final Logger log = LoggerFactory.getLogger(CheckoutService.class);

    private final ReservaClient reservaClient;
    private final PagamentoGateway pagamentoGateway;
    private final EntregaClient entregaClient;
    private final NotificacaoClient notificacaoClient;

    public CheckoutService(ReservaClient reservaClient, PagamentoGateway pagamentoGateway,
                           EntregaClient entregaClient, NotificacaoClient notificacaoClient) {
        this.reservaClient = reservaClient;
        this.pagamentoGateway = pagamentoGateway;
        this.entregaClient = entregaClient;
        this.notificacaoClient = notificacaoClient;
    }

    public void fechar(Pedido pedido) {
        reservaClient.reservar(pedido.getId());
        pagamentoGateway.cobrar(Cobranca.de(pedido));
        entregaClient.agendar(pedido.getId());
        notificacaoClient.enviar(pedido.getId());
    }

    @Transactional
    public void cancelar(Pedido pedido) {
        pedido.setStatus("CANCELADO");
        reservaClient.liberar(pedido.getId());
    }

    public void agendarLote(List<Pedido> pedidos) {
        for (Pedido p : pedidos) {
            entregaClient.agendar(p.getId());
        }
    }

    public void pagar(Pedido pedido) {
        try {
            pagamentoGateway.cobrar(Cobranca.de(pedido));
        } catch (Exception e) {
            log.error("falha ao cobrar", e);
        }
    }
}
