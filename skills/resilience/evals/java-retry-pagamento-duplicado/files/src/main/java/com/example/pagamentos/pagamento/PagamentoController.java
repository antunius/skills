package com.example.pagamentos.pagamento;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PagamentoController {

    public record PagarRequest(long valorCentavos, String cardToken) {}

    private final PagamentoService service;

    public PagamentoController(PagamentoService service) {
        this.service = service;
    }

    @PostMapping("/pedidos/{pedidoId}/pagamento")
    @ResponseStatus(HttpStatus.CREATED)
    public Pagamento pagar(@PathVariable Long pedidoId, @RequestBody PagarRequest request) {
        return service.pagar(pedidoId, request.valorCentavos(), request.cardToken());
    }
}
