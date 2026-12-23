import { kafka } from './kafka.js';

const consumer = kafka.consumer({ groupId: 'order-processor' });
await consumer.connect();
await consumer.subscribe({ topic: 'orders' });

await consumer.run({
  eachMessage: async ({ message }) => {
    const { payload } = JSON.parse(message.value.toString());
    await processOrder(payload);
  },
});

async function processOrder(payload) {
  // calls inventory, payment etc.
  await fetch('http://inventory.internal:8080/reserve', { method: 'POST', body: JSON.stringify(payload) });
}
