---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

when the access service is flaky, some students get charged 3, 4 times for the same enrollment. the consumer already has an inbox with a unique on event_id precisely for this, and the DLT is configured. is the inbox broken? find out what it is and go ahead and fix it in the code, with a test that catches it

Input files: pom.xml, src/main/java/com/example/enrollments/KafkaErrorConfig.java, src/main/java/com/example/enrollments/EnrollmentsApplication.java, src/main/java/com/example/enrollments/enrollment/InboxRepository.java, src/main/java/com/example/enrollments/enrollment/Enrollment.java, src/main/java/com/example/enrollments/enrollment/EnrollmentListener.java, src/main/java/com/example/enrollments/enrollment/EnrollmentRepository.java, src/main/java/com/example/enrollments/enrollment/EnrollmentRequested.java, src/main/java/com/example/enrollments/partners/AccessClient.java, src/main/java/com/example/enrollments/partners/ChargeClient.java, src/main/java/com/example/enrollments/partners/SeatClient.java, src/main/resources/application.yml, src/main/resources/schema.sql
