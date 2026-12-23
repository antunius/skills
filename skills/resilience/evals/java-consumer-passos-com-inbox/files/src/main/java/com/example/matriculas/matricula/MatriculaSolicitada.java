package com.example.matriculas.matricula;

import java.math.BigDecimal;

/** Publicado pelo portal no tópico matriculas.solicitadas (chave = matriculaId). */
public record MatriculaSolicitada(String eventId, String matriculaId, String alunoId, String turmaId, BigDecimal taxa) {
}
