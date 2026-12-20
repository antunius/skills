package com.example.estoque.reserva;

import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class ReservaController {

    public record ReservaRequest(int quantidade) {}
    public record ReservaResponse(Long produtoId, int restante) {}

    private final EstoqueService estoqueService;

    public ReservaController(EstoqueService estoqueService) {
        this.estoqueService = estoqueService;
    }

    @PostMapping("/produtos/{produtoId}/reservas")
    public ReservaResponse reservar(@PathVariable Long produtoId, @RequestBody ReservaRequest request) {
        int restante = estoqueService.reservar(produtoId, request.quantidade());
        return new ReservaResponse(produtoId, restante);
    }
}
