package com.exemplo.app.pagamento; // AJUSTE

import com.exemplo.app.idempotency.IdempotencyService; // AJUSTE
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import java.math.BigDecimal;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/**
 * Exemplo de uso do IdempotencyService num POST de efeito.
 *
 * - Idempotency-Key obrigatório (400 se ausente, pela validação do header).
 * - O efeito (cobrar) roda DENTRO da transação do IdempotencyService: o @Transactional do service
 *   (propagação REQUIRED) participa dela, então efeito e resposta guardada commitam juntos.
 * - Unique(pedido_id) em cobranca continua existindo: protege o domínio mesmo com chaves diferentes.
 */
@Validated
@RestController
public class PagamentoControllerExemplo {

    private final IdempotencyService idempotency;
    private final PagamentoService pagamentos; // AJUSTE: o service real do projeto

    public PagamentoControllerExemplo(IdempotencyService idempotency, PagamentoService pagamentos) {
        this.idempotency = idempotency;
        this.pagamentos = pagamentos;
    }

    @PostMapping("/pagamentos")
    public ResponseEntity<String> cobrar(
            @RequestHeader("Idempotency-Key") @NotBlank @Size(max = 200) String idempotencyKey,
            @Valid @RequestBody CobrancaRequest req) {
        return idempotency.execute("POST /pagamentos", idempotencyKey, req,
                () -> ResponseEntity.status(HttpStatus.CREATED).body(pagamentos.cobrar(req)));
    }

    public record CobrancaRequest(@NotBlank String pedidoId, @NotNull @Positive BigDecimal valor) {}

    public record CobrancaResponse(String cobrancaId, String pedidoId, String status) {}

    /** AJUSTE: contrato mínimo esperado do service de pagamento (anotado com @Transactional). */
    public interface PagamentoService {
        CobrancaResponse cobrar(CobrancaRequest req);
    }
}
