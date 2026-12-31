package com.example.store;

import java.time.Duration;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.data.redis.core.Cursor;
import org.springframework.data.redis.core.ScanOptions;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

@Component
class ProductCache {
    private final StringRedisTemplate redis;

    ProductCache(StringRedisTemplate redis) {
        this.redis = redis;
    }

    @Cacheable("products")   // expires with spring.cache.redis.time-to-live
    public String describe(long id) {
        return "product " + id;
    }

    void clear() {
        try (Cursor<String> keys = redis.scan(ScanOptions.scanOptions().match("product:*").count(500).build())) {
            keys.forEachRemaining(redis::unlink);
        }
    }

    void rememberPrice(long id, String price) {
        redis.opsForValue().set("price:" + id, price, Duration.ofMinutes(10));
    }

    boolean startRefresh(long id) {
        return Boolean.TRUE.equals(redis.opsForValue().setIfAbsent("refreshing:" + id, "1", Duration.ofSeconds(5)));
    }
}
