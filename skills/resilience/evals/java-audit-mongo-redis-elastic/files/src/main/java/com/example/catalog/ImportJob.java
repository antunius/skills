package com.example.catalog;

import java.io.IOException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
public class ImportJob {

    private static final Logger log = LoggerFactory.getLogger(ImportJob.class);
    private static final String LOCK = "catalog:import:lock";

    private final StringRedisTemplate redis;
    private final FeedImporter importer;

    public ImportJob(StringRedisTemplate redis, FeedImporter importer) {
        this.redis = redis;
        this.importer = importer;
    }

    @Scheduled(cron = "0 */15 * * * *")
    public void importFeed() throws IOException {
        if (!Boolean.TRUE.equals(redis.opsForValue().setIfAbsent(LOCK, "running"))) {
            log.info("import already running in another pod");
            return;
        }
        try {
            log.info("{} products imported", importer.run());
        } finally {
            redis.delete(LOCK);
        }
    }
}
