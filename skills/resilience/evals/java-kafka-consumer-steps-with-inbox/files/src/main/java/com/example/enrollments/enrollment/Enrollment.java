package com.example.enrollments.enrollment;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Enrollment {

    @Id
    private String id;

    private String studentId;
    private String classId;
    private String status;

    protected Enrollment() {
    }

    public Enrollment(String id, String studentId, String classId, String status) {
        this.id = id;
        this.studentId = studentId;
        this.classId = classId;
        this.status = status;
    }

    public String getId() { return id; }
    public String getStatus() { return status; }
}
