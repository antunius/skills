package com.exemplo.app.idempotency; // AJUSTE

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.MapperFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.databind.json.JsonMapper;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.util.HexFormat;
import java.util.Optional;
import java.util.function.Supplier;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Idempotency key com resposta armazenada.
 *
 * Fluxo:
 *  1. insert IN_PROGRESS — a primary key (scope, idem_key) é a trava; nada de "exists" antes.
 *  2. Chave já existe: hash diferente -> 422; DONE -> devolve a resposta guardada; IN_PROGRESS -> 409.
 *  3. Executa o efeito e grava DONE + resposta NA MESMA TRANSAÇÃO do efeito (ou os dois, ou nenhum).
 *  4. Efeito falhou com exceção -> apaga a reserva para o cliente poder tentar de novo.
 *  5. TTL: chave expirada pode ser reusada; limpeza periódica.
 *
 * Efeito externo (chamada a gateway) não volta atrás com rollback: aí repasse a mesma chave para o gateway.
 * Requer @EnableScheduling para a limpeza.
 */
@Service
public class IdempotencyService {

    private static final Logger log = LoggerFactory.getLogger(IdempotencyService.class);

    private static final Duration TTL = Duration.ofHours(24);          // AJUSTE: janela em que o cliente pode refazer
    private static final Duration LEASE = Duration.ofSeconds(30);      // IN_PROGRESS mais velho = crash; > timeout da transação

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json;
    private final ObjectMapper canonical;

    public IdempotencyService(JdbcTemplate jdbc, PlatformTransactionManager txManager, ObjectMapper json) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.json = json;
        // JSON canônico para o hash: mesma requisição com campos em outra ordem gera o mesmo hash
        this.canonical = JsonMapper.builder()
                .enable(MapperFeature.SORT_PROPERTIES_ALPHABETICALLY)
                .enable(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS)
                .build();
    }

    /**
     * Executa {@code action} no máximo uma vez por (scope, key). A resposta da primeira execução é
     * devolvida, idêntica, para as repetições.
     */
    public ResponseEntity<String> execute(String scope, String key, Object request,
                                          Supplier<? extends ResponseEntity<?>> action) {
        String hash = sha256(request);

        if (!reservar(scope, key, hash)) {
            return respostaParaChaveExistente(scope, key, hash);
        }

        try {
            // efeito + DONE na mesma transação: crash no meio = rollback dos dois, e a lease permite retomar
            return tx.execute(status -> {
                ResponseEntity<?> resp = action.get();
                String body = toJson(resp.getBody());
                jdbc.update("""
                        update idempotency_key
                           set status = 'DONE', response_status = ?, response_body = ?, locked_at = null
                         where scope = ? and idem_key = ?
                        """, resp.getStatusCode().value(), body, scope, key);
                return ResponseEntity.status(resp.getStatusCode())
                        .contentType(MediaType.APPLICATION_JSON)
                        .body(body);
            });
        } catch (RuntimeException e) {
            // o efeito foi revertido: libera a chave para o retry do cliente
            tx.executeWithoutResult(status -> jdbc.update(
                    "delete from idempotency_key where scope = ? and idem_key = ? and status = 'IN_PROGRESS'",
                    scope, key));
            throw e;
        }
    }

    /**
     * Insert como trava. Retorna true se esta requisição ficou com a chave: chave nova, chave expirada
     * ou IN_PROGRESS abandonado (lease vencida) com o mesmo payload.
     */
    private boolean reservar(String scope, String key, String hash) {
        Integer linhas = tx.execute(status -> jdbc.update("""
                insert into idempotency_key (scope, idem_key, request_hash, status, locked_at, expires_at)
                values (?, ?, ?, 'IN_PROGRESS', now(), now() + ? * interval '1 second')
                on conflict (scope, idem_key) do update
                   set request_hash = excluded.request_hash, status = 'IN_PROGRESS',
                       response_status = null, response_body = null,
                       locked_at = now(), expires_at = excluded.expires_at
                 where idempotency_key.expires_at < now()
                    or (idempotency_key.status = 'IN_PROGRESS'
                        and idempotency_key.request_hash = excluded.request_hash
                        and idempotency_key.locked_at < now() - ? * interval '1 second')
                """, scope, key, hash, TTL.toSeconds(), LEASE.toSeconds()));
        return linhas != null && linhas == 1;
    }

    private ResponseEntity<String> respostaParaChaveExistente(String scope, String key, String hash) {
        Optional<Registro> existente = buscar(scope, key);
        if (existente.isEmpty()) {
            // expirou e foi limpa entre o insert e o select: raro; o cliente tenta de novo
            return erro(HttpStatus.CONFLICT, "idempotency_key_em_transicao");
        }
        Registro r = existente.get();
        if (!r.requestHash().equals(hash)) {
            return erro(HttpStatus.UNPROCESSABLE_ENTITY, "idempotency_key_reutilizada_com_outro_payload");
        }
        if ("DONE".equals(r.status())) {
            log.info("idempotency replay scope={} key={}", scope, key);
            return ResponseEntity.status(r.responseStatus())
                    .contentType(MediaType.APPLICATION_JSON)
                    .header("Idempotent-Replayed", "true")
                    .body(r.responseBody());
        }
        // IN_PROGRESS: outra requisição com a mesma chave ainda está executando
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .header("Retry-After", "1")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"erro\":\"idempotency_key_em_processamento\"}");
    }

    private Optional<Registro> buscar(String scope, String key) {
        return jdbc.query("""
                        select request_hash, status, response_status, response_body
                          from idempotency_key where scope = ? and idem_key = ?
                        """,
                (rs, i) -> new Registro(rs.getString("request_hash"), rs.getString("status"),
                        rs.getInt("response_status"), rs.getString("response_body")),
                scope, key).stream().findFirst();
    }

    /** TTL: remove chaves vencidas em lotes para não segurar lock na tabela. */
    @Scheduled(fixedDelayString = "${idempotency.cleanup-interval-ms:600000}")
    public void limparExpiradas() {
        int removidas;
        do {
            removidas = jdbc.update("""
                    delete from idempotency_key
                     where ctid in (select ctid from idempotency_key where expires_at < now() limit 1000)
                    """);
        } while (removidas == 1000);
    }

    private String sha256(Object request) {
        try {
            byte[] bytes = canonical.writeValueAsString(request).getBytes(StandardCharsets.UTF_8);
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch (JsonProcessingException | NoSuchAlgorithmException e) {
            throw new IllegalStateException("não foi possível calcular o hash da requisição", e);
        }
    }

    private String toJson(Object body) {
        try {
            return body == null ? null : json.writeValueAsString(body);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("não foi possível serializar a resposta", e);
        }
    }

    private static ResponseEntity<String> erro(HttpStatus status, String codigo) {
        return ResponseEntity.status(status)
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"erro\":\"" + codigo + "\"}");
    }

    private record Registro(String requestHash, String status, int responseStatus, String responseBody) {}
}
