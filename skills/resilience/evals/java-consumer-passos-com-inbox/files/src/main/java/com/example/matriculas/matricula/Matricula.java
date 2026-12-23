package com.example.matriculas.matricula;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Matricula {

    @Id
    private String id;

    private String alunoId;
    private String turmaId;
    private String status;

    protected Matricula() {
    }

    public Matricula(String id, String alunoId, String turmaId, String status) {
        this.id = id;
        this.alunoId = alunoId;
        this.turmaId = turmaId;
        this.status = status;
    }

    public String getId() { return id; }
    public String getStatus() { return status; }
}
