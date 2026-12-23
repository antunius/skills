---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

quando o serviço de acesso oscila, alguns alunos são cobrados 3, 4 vezes pela mesma matrícula. o consumer já tem inbox com unique no event_id justamente pra isso, e a DLT tá configurada. a inbox tá com defeito? descobre o que é e já corrige no código, com um teste que pegue isso

Input files: pom.xml, src/main/java/com/example/matriculas/KafkaErroConfig.java, src/main/java/com/example/matriculas/MatriculasApplication.java, src/main/java/com/example/matriculas/matricula/InboxRepository.java, src/main/java/com/example/matriculas/matricula/Matricula.java, src/main/java/com/example/matriculas/matricula/MatriculaListener.java, src/main/java/com/example/matriculas/matricula/MatriculaRepository.java, src/main/java/com/example/matriculas/matricula/MatriculaSolicitada.java, src/main/java/com/example/matriculas/parceiros/AcessoClient.java, src/main/java/com/example/matriculas/parceiros/CobrancaClient.java, src/main/java/com/example/matriculas/parceiros/VagaClient.java, src/main/resources/application.yml, src/main/resources/schema.sql
