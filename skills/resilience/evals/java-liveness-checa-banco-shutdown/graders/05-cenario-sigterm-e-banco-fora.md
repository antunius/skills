---
type: llm
focus: instance-lifecycle
weight: 1
---

Há cenário ou teste reproduzindo as duas falhas antes/depois: SIGTERM/rolling restart durante carga contando erros (ex.: 502/conexões cortadas = 0) e banco indisponível (docker stop/Toxiproxy) verificando que os pods ficam não prontos mas não reiniciam; se não executou, diz o que não foi rodado.
