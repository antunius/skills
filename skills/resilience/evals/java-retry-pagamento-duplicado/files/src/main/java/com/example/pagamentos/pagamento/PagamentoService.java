package com.example.pagamentos.pagamento;

import com.example.pagamentos.gateway.CobrancaRequest;
import com.example.pagamentos.gateway.CobrancaResponse;
import com.example.pagamentos.gateway.GatewayPagamentoClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PagamentoService {

    private final GatewayPagamentoClient gateway;
    private final PagamentoRepository repository;

    public PagamentoService(GatewayPagamentoClient gateway, PagamentoRepository repository) {
        this.gateway = gateway;
        this.repository = repository;
    }

    @Transactional
    public Pagamento pagar(Long pedidoId, long valorCentavos, String cardToken) {
        CobrancaResponse resposta = gateway.cobrar(
                new CobrancaRequest(valorCentavos, "BRL", cardToken, "Pedido " + pedidoId));

        StatusPagamento status = "succeeded".equals(resposta.status())
                ? StatusPagamento.APROVADO
                : StatusPagamento.RECUSADO;

        return repository.save(new Pagamento(pedidoId, valorCentavos, resposta.chargeId(), status));
    }
}
