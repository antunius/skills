---
type: llm
focus: messaging
weight: 1
---

É configurado um DefaultErrorHandler com DeadLetterPublishingRecoverer (tópico .DLT) e backoff limitado, e o deserializer passa a ser envolvido por ErrorHandlingDeserializer, para que mensagem envenenada não trave a partição nem seja reprocessada para sempre.
