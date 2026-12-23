package com.example.matriculas.matricula;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class InboxRepository {

    private final JdbcTemplate jdbc;

    public InboxRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** 1 = primeira vez; 0 = evento já processado. */
    public int registrar(String eventId) {
        return jdbc.update("insert into processed_messages (event_id) values (?) on conflict do nothing", eventId);
    }
}
