package com.example.fulfillment;

import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.common.TopicPartition;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.kafka.listener.DeadLetterPublishingRecoverer;
import org.springframework.kafka.listener.DefaultErrorHandler;
import org.springframework.util.backoff.FixedBackOff;

@Configuration
public class KafkaConfig {

    @Bean
    NewTopic ordersPlaced() {
        return new NewTopic("orders.placed", 1, (short) 1);
    }

    @Bean
    NewTopic ordersPlacedDlt() {
        return new NewTopic("orders.placed.dlt", 1, (short) 1);
    }

    @Bean
    DefaultErrorHandler errorHandler(KafkaTemplate<Object, Object> template) {
        var recoverer = new DeadLetterPublishingRecoverer(template, (message, error) -> new TopicPartition(message.topic() + ".dlt", 0));
        return new DefaultErrorHandler(recoverer, new FixedBackOff(1000, 2));
    }
}
