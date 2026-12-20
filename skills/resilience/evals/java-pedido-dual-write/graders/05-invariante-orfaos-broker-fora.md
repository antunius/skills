---
type: llm
focus: consistency
weight: 1
---

Há teste ou cenário com o broker fora ou falhando (Toxiproxy/docker stop/Testcontainers ou exceção depois do send) verificando a invariante de que não há pedido sem evento nem evento sem pedido (ex.: comparar pedidos com registros da outbox/publicados).
