package com.example.app.idempotency; // ADJUST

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
 * Idempotency key with stored response.
 *
 * Flow:
 *  1. insert IN_PROGRESS — the primary key (scope, idem_key) is the lock; no "exists" beforehand.
 *  2. Key already exists: different hash -> 422; DONE -> returns the stored response; IN_PROGRESS -> 409.
 *  3. Runs the effect and writes DONE + response IN THE SAME TRANSACTION as the effect (either both, or neither).
 *  4. Effect failed with an exception -> deletes the reservation so the client can try again.
 *  5. TTL: an expired key can be reused; periodic cleanup.
 *
 * An external effect (gateway call) is not undone by a rollback: in that case pass the same key on to the gateway.
 * Requires @EnableScheduling for the cleanup.
 */
@Service
public class IdempotencyService {

    private static final Logger log = LoggerFactory.getLogger(IdempotencyService.class);

    private static final Duration TTL = Duration.ofHours(24);          // ADJUST: window in which the client may redo the request
    private static final Duration LEASE = Duration.ofSeconds(30);      // older IN_PROGRESS = crash; > transaction timeout

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json;
    private final ObjectMapper canonical;

    public IdempotencyService(JdbcTemplate jdbc, PlatformTransactionManager txManager, ObjectMapper json) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.json = json;
        // canonical JSON for the hash: the same request with fields in another order produces the same hash
        this.canonical = JsonMapper.builder()
                .enable(MapperFeature.SORT_PROPERTIES_ALPHABETICALLY)
                .enable(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS)
                .build();
    }

    /**
     * Runs {@code action} at most once per (scope, key). The response of the first execution is
     * returned, identical, for the repetitions.
     */
    public ResponseEntity<String> execute(String scope, String key, Object request,
                                          Supplier<? extends ResponseEntity<?>> action) {
        String hash = sha256(request);

        if (!reserve(scope, key, hash)) {
            return responseForExistingKey(scope, key, hash);
        }

        try {
            // effect + DONE in the same transaction: crash in the middle = rollback of both, and the lease allows resuming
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
            // the effect was rolled back: releases the key for the client's retry
            tx.executeWithoutResult(status -> jdbc.update(
                    "delete from idempotency_key where scope = ? and idem_key = ? and status = 'IN_PROGRESS'",
                    scope, key));
            throw e;
        }
    }

    /**
     * Insert as a lock. Returns true if this request got the key: new key, expired key
     * or abandoned IN_PROGRESS (expired lease) with the same payload.
     */
    private boolean reserve(String scope, String key, String hash) {
        Integer rows = tx.execute(status -> jdbc.update("""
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
        return rows != null && rows == 1;
    }

    private ResponseEntity<String> responseForExistingKey(String scope, String key, String hash) {
        Optional<KeyRecord> existing = find(scope, key);
        if (existing.isEmpty()) {
            // expired and was cleaned up between the insert and the select: rare; the client tries again
            return error(HttpStatus.CONFLICT, "idempotency_key_in_transition");
        }
        KeyRecord r = existing.get();
        if (!r.requestHash().equals(hash)) {
            return error(HttpStatus.UNPROCESSABLE_ENTITY, "idempotency_key_reused_with_another_payload");
        }
        if ("DONE".equals(r.status())) {
            log.info("idempotency replay scope={} key={}", scope, key);
            return ResponseEntity.status(r.responseStatus())
                    .contentType(MediaType.APPLICATION_JSON)
                    .header("Idempotent-Replayed", "true")
                    .body(r.responseBody());
        }
        // IN_PROGRESS: another request with the same key is still executing
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .header("Retry-After", "1")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"error\":\"idempotency_key_in_progress\"}");
    }

    private Optional<KeyRecord> find(String scope, String key) {
        return jdbc.query("""
                        select request_hash, status, response_status, response_body
                          from idempotency_key where scope = ? and idem_key = ?
                        """,
                (rs, i) -> new KeyRecord(rs.getString("request_hash"), rs.getString("status"),
                        rs.getInt("response_status"), rs.getString("response_body")),
                scope, key).stream().findFirst();
    }

    /** TTL: removes expired keys in batches so as not to hold a lock on the table. */
    @Scheduled(fixedDelayString = "${idempotency.cleanup-interval-ms:600000}")
    public void cleanUpExpired() {
        int removed;
        do {
            removed = jdbc.update("""
                    delete from idempotency_key
                     where ctid in (select ctid from idempotency_key where expires_at < now() limit 1000)
                    """);
        } while (removed == 1000);
    }

    private String sha256(Object request) {
        try {
            byte[] bytes = canonical.writeValueAsString(request).getBytes(StandardCharsets.UTF_8);
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch (JsonProcessingException | NoSuchAlgorithmException e) {
            throw new IllegalStateException("could not compute the request hash", e);
        }
    }

    private String toJson(Object body) {
        try {
            return body == null ? null : json.writeValueAsString(body);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("could not serialize the response", e);
        }
    }

    private static ResponseEntity<String> error(HttpStatus status, String code) {
        return ResponseEntity.status(status)
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"error\":\"" + code + "\"}");
    }

    private record KeyRecord(String requestHash, String status, int responseStatus, String responseBody) {}
}
