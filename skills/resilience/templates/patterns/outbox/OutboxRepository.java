package com.exemplo.app.outbox; // AJUSTE

import org.springframework.data.jpa.repository.JpaRepository;

/** Só para gravar no outbox junto com o agregado. A leitura para publicar fica no OutboxRelay (SQL com skip locked). */
public interface OutboxRepository extends JpaRepository<OutboxEvent, Long> {
}
