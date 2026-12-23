package com.example.enrollments.enrollment;

import com.example.enrollments.partners.AccessClient;
import com.example.enrollments.partners.ChargeClient;
import com.example.enrollments.partners.SeatClient;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
public class EnrollmentListener {

    private final InboxRepository inbox;
    private final EnrollmentRepository enrollments;
    private final SeatClient seats;
    private final ChargeClient charge;
    private final AccessClient access;

    public EnrollmentListener(InboxRepository inbox, EnrollmentRepository enrollments, SeatClient seats,
                             ChargeClient charge, AccessClient access) {
        this.inbox = inbox;
        this.enrollments = enrollments;
        this.seats = seats;
        this.charge = charge;
        this.access = access;
    }

    @KafkaListener(topics = "enrollments.requested")
    @Transactional
    public void onRequested(EnrollmentRequested event) {
        if (inbox.register(event.eventId()) == 0) {
            return;
        }
        seats.reserve(event.enrollmentId(), event.classId());
        charge.chargeFee(event.enrollmentId(), event.fee());
        access.grant(event.enrollmentId(), event.studentId());
        enrollments.save(new Enrollment(event.enrollmentId(), event.studentId(), event.classId(), "ACTIVE"));
    }
}
