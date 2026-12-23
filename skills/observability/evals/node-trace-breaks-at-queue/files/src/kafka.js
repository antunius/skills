import { Kafka } from 'kafkajs';

export const kafka = new Kafka({ clientId: 'checkout', brokers: [process.env.KAFKA_BROKER ?? 'localhost:9092'] });

// Internal wrapper: serializes the message in our own envelope
export async function publish(producer, topic, payload) {
  await producer.send({
    topic,
    messages: [{ key: String(payload.orderId), value: JSON.stringify({ type: topic, payload, sentAt: Date.now() }) }],
  });
}
