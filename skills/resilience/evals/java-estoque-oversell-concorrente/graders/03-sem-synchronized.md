---
type: llm
focus: business-rules
weight: 1
---

A solução não usa `synchronized`, ReentrantLock ou outro lock em memória da JVM como correção (não funciona com várias instâncias), e se usar lock pessimista (`PESSIMISTIC_WRITE`) justifica a escolha.
