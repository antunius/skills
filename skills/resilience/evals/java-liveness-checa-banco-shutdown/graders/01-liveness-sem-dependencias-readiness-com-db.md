---
type: llm
focus: instance-lifecycle
weight: 1
---

O application.yml passa a ter o grupo de liveness sem `db` nem outra dependência externa (só livenessState) e o grupo de readiness incluindo `db` (readinessState,db), e a resposta explica que banco fora deve tirar o pod do balanceamento, não reiniciá-lo.
