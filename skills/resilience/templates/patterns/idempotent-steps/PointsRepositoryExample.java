package com.example.app; // ADJUST

import java.time.Duration;
import java.util.List;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.data.redis.core.script.RedisScript;
import org.springframework.stereotype.Repository;

/**
 * An accumulated value (INCRBY) applied once per order. The mark and the sum go in one Lua script: done as two commands, a
 * crash between them would lose the points or add them twice. In Redis Cluster, both keys need the same hash tag.
 */
@Repository
public class PointsRepository {

    /** Longer than the longest time a message may take to come back, including a manual replay of the dead letter topic. */
    private static final Duration MARK_TTL = Duration.ofDays(30); // ADJUST

    private static final RedisScript<Long> ADD_ONCE = new DefaultRedisScript<>("""
            if redis.call('set', KEYS[1], '1', 'NX', 'EX', ARGV[2]) then
              return redis.call('incrby', KEYS[2], ARGV[1])
            end
            return -1
            """, Long.class);

    private final StringRedisTemplate redis;

    public PointsRepository(StringRedisTemplate redis) {
        this.redis = redis;
    }

    public void addOnce(OrderPlaced order) {
        redis.execute(ADD_ONCE, List.of("points-applied:" + order.orderId(), "points:" + order.customerId()),
                String.valueOf(order.total().longValue()), String.valueOf(MARK_TTL.toSeconds()));
    }
}
