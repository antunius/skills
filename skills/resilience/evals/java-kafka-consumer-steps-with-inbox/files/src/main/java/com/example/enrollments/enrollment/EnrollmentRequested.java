package com.example.enrollments.enrollment;

import java.math.BigDecimal;

/** Published by the portal to the enrollments.requested topic (key = enrollmentId). */
public record EnrollmentRequested(String eventId, String enrollmentId, String studentId, String classId, BigDecimal fee) {
}
