package com.example.matriculas.matricula;

import com.example.matriculas.parceiros.AcessoClient;
import com.example.matriculas.parceiros.CobrancaClient;
import com.example.matriculas.parceiros.VagaClient;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
public class MatriculaListener {

    private final InboxRepository inbox;
    private final MatriculaRepository matriculas;
    private final VagaClient vagas;
    private final CobrancaClient cobranca;
    private final AcessoClient acesso;

    public MatriculaListener(InboxRepository inbox, MatriculaRepository matriculas, VagaClient vagas,
                             CobrancaClient cobranca, AcessoClient acesso) {
        this.inbox = inbox;
        this.matriculas = matriculas;
        this.vagas = vagas;
        this.cobranca = cobranca;
        this.acesso = acesso;
    }

    @KafkaListener(topics = "matriculas.solicitadas")
    @Transactional
    public void onSolicitada(MatriculaSolicitada evento) {
        if (inbox.registrar(evento.eventId()) == 0) {
            return;
        }
        vagas.reservar(evento.matriculaId(), evento.turmaId());
        cobranca.cobrarTaxa(evento.matriculaId(), evento.taxa());
        acesso.liberar(evento.matriculaId(), evento.alunoId());
        matriculas.save(new Matricula(evento.matriculaId(), evento.alunoId(), evento.turmaId(), "ATIVA"));
    }
}
