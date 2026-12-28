# Resilience audit — store

> Date: 2026-12-20

## Prioritized findings

| ID | Entry point | Finding | Severity |
|---|---|---|---|
| `R1` | `OrderController.create` | the same order sent twice is created twice | critical |
| `R2` | `PaymentListener.on` | no dedupe: the same payment event is applied twice | critical |
| `R3` | `ShipmentListener.on` | MongoDB down after the stock was saved | high |

## Experiment results

| Finding | Scenario | Result on 2026-12-20 |
|---|---|---|
| `R1` | `duplicate-request` | REFUTED: 2 orders, expected 1 |
| `R2` | `payment-duplicate-message` | REFUTED: 2 payments, expected 1 |
| `R3` | `shipment-mongo-down` | HELD |
