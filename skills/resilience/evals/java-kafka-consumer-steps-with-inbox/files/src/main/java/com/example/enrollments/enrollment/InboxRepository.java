package com.example.enrollments.enrollment;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class InboxRepository {

    private final JdbcTemplate jdbc;

    public InboxRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** 1 = first time; 0 = event already processed. */
    public int register(String eventId) {
        return jdbc.update("insert into processed_messages (event_id) values (?) on conflict do nothing", eventId);
    }
}
