package com.example.store;

import org.springframework.cache.annotation.Cacheable;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

@Component
class ProductCache {
    private final StringRedisTemplate redis;

    ProductCache(StringRedisTemplate redis) {
        this.redis = redis;
    }

    // RES-REDIS-02 (application.yml): spring.cache.type is redis, and nothing gives the entries an expiration
    @Cacheable("products")
    public String describe(long id) {
        return "product " + id;
    }

    // RES-REDIS-01: goes through every key while everybody waits
    void clear() {
        redis.delete(redis.keys("product:*"));
    }

    // RES-REDIS-02 (low): stays in memory forever
    void rememberPrice(long id, String price) {
        redis.opsForValue().set("price:" + id, price);
    }

    // RES-REDIS-03: if the process dies here, nobody refreshes the product again
    boolean startRefresh(long id) {
        return Boolean.TRUE.equals(redis.opsForValue().setIfAbsent("refreshing:" + id, "1"));
    }
}
