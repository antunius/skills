import express from 'express';
import { kafka, publish } from './kafka.js';

const app = express();
app.use(express.json());
const producer = kafka.producer();
await producer.connect();

app.post('/checkout', async (req, res) => {
  const orderId = Math.floor(Math.random() * 1e9);
  await publish(producer, 'orders', { orderId, items: req.body.items });
  res.status(202).json({ orderId });
});

app.listen(3000);
