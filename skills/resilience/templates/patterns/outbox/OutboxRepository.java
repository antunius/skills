package com.example.app.outbox; // ADJUST

import org.springframework.data.jpa.repository.JpaRepository;

/** Only for writing to the outbox together with the aggregate. Reading in order to publish lives in OutboxRelay (SQL with skip locked). */
public interface OutboxRepository extends JpaRepository<OutboxEvent, Long> {
}
