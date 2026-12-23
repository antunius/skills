---
type: llm
focus: trace
weight: 1
---

A DefaultErrorHandler is configured with DeadLetterPublishingRecoverer (.DLT topic) and limited backoff, and the deserializer is now wrapped by ErrorHandlingDeserializer, so that a poison message neither blocks the partition nor is reprocessed forever.
