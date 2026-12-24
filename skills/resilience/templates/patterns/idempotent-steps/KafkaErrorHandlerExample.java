package com.example.app; // ADJUST

import com.fasterxml.jackson.core.JsonProcessingException;
import java.time.Duration;
import org.apache.kafka.common.TopicPartition;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.kafka.listener.DeadLetterPublishingRecoverer;
import org.springframework.kafka.listener.DefaultErrorHandler;
import org.springframework.util.backoff.ExponentialBackOff;
import org.springframework.web.client.HttpClientErrorException;

/**
 * An outage waits; what will never work goes straight to the dead letter topic.
 *
 * Only safe with idempotent steps: more attempts of a flow that repeats effects make it worse.
 * While a message waits, its partition waits too. It keeps the order of the messages; if that is not needed and the lag hurts,
 * use @RetryableTopic. Alert on lag and on anything in the dead letter topic.
 */
@Configuration
public class KafkaErrorHandlerConfig {

    @Bean
    DefaultErrorHandler errorHandler(KafkaTemplate<Object, Object> template) {
        var deadLetter = new DeadLetterPublishingRecoverer(template,
                (message, error) -> new TopicPartition(message.topic() + ".dlt", 0));             // ADJUST

        var backOff = new ExponentialBackOff(1_000, 2);
        backOff.setMaxInterval(Duration.ofSeconds(30).toMillis());       // well below max.poll.interval.ms
        backOff.setMaxElapsedTime(Duration.ofMinutes(15).toMillis());    // ADJUST: longer than a common outage

        var handler = new DefaultErrorHandler(deadLetter, backOff);
        handler.addNotRetryableExceptions(JsonProcessingException.class, HttpClientErrorException.class);
        handler.addRetryableExceptions(HttpClientErrorException.TooManyRequests.class);
        return handler;
    }
}
