---
type: llm
focus: http-dependency
weight: 1
---

O RestTemplate usado pelo FreteClient passa a ter connect timeout e read timeout explícitos e curtos (na casa de centenas de ms a poucos segundos), no lugar de `new RestTemplate()` sem timeout, e a resposta explica que sem isso as threads do Tomcat ficam presas indefinidamente.
