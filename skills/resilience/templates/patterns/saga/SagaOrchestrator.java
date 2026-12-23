package com.exemplo.app.saga; // AJUSTE

import com.exemplo.app.saga.SagaDefinition.Contexto; // AJUSTE
import com.exemplo.app.saga.SagaDefinition.Passo;
import com.exemplo.app.saga.SagaDefinition.RecusaDefinitiva;
import com.exemplo.app.saga.SagaDefinition.Tipo;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import java.util.function.Function;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Executa sagas a partir do estado no banco (Postgres). Requer @EnableScheduling.
 *
 * - Nenhuma chamada remota dentro de transação: grava INICIADO, chama, grava CONCLUIDO.
 * - Crash em qualquer ponto: a lease vence, outra instância assume e repete o passo com a MESMA chave.
 * - Duas instâncias: "skip locked" + lease. Quem perdeu a lease não consegue gravar (confere o token), mas a
 *   chamada remota dele pode sair: por isso os passos precisam ser idempotentes no destino.
 * - Falhou de vez depois do ponto sem volta, ou a compensação não passa: INTERVENCAO, com alerta.
 *
 * Uma instância executa uma saga por vez. Para mais vazão, suba instâncias ou chame executarPendentes()
 * de mais threads. Fluxo com dezenas de passos, espera humana ou de dias: use um motor (Temporal, Camunda).
 */
@Component
public class SagaOrchestrator {

    private static final Logger log = LoggerFactory.getLogger(SagaOrchestrator.class);

    // AJUSTE: por passo. Com este backoff, 20 tentativas cobrem uns 45 min de parceiro fora (8 cobririam só 2 min).
    // Antes do ponto sem volta, o prazo da SagaDefinition pode encerrar a espera primeiro.
    private static final int MAX_TENTATIVAS = 20;
    private static final Duration BACKOFF_INICIAL = Duration.ofSeconds(1);
    private static final Duration BACKOFF_MAXIMO = Duration.ofMinutes(5);
    private static final Duration LEASE = Duration.ofSeconds(60);       // AJUSTE: > timeout total de UM passo
    private static final int MAX_SAGAS_POR_CICLO = 100;

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final Map<String, SagaDefinition> definicoes;

    public SagaOrchestrator(JdbcTemplate jdbc, PlatformTransactionManager txManager, List<SagaDefinition> definicoes) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.definicoes = definicoes.stream().collect(Collectors.toMap(SagaDefinition::tipo, Function.identity()));
    }

    /**
     * Abre a saga na transação de quem chama (pedido + saga, ou inbox + saga: tudo ou nada).
     * Devolve false se já existe saga para essa chave: request ou evento repetido.
     */
    @Transactional(propagation = Propagation.MANDATORY)
    public boolean iniciar(String tipo, String chaveNegocio, String payloadJson) {
        SagaDefinition def = definicao(tipo);
        return jdbc.update("""
                insert into saga (id, tipo, chave_negocio, payload, prazo_em)
                values (?, ?, ?, ?::jsonb, now() + ? * interval '1 second')
                on conflict (tipo, chave_negocio) do nothing
                """, UUID.randomUUID(), tipo, chaveNegocio, payloadJson, def.prazo().toSeconds()) == 1;
    }

    /**
     * Pede o cancelamento. É só um pedido: quem decide é o worker, entre um passo e outro. Se o ponto sem
     * volta já passou, a saga conclui (e o cancelamento vira outro processo: devolução, estorno).
     */
    @Transactional
    public boolean solicitarCancelamento(String tipo, String chaveNegocio) {
        return jdbc.update("""
                update saga set cancelar = true, proxima_em = now(), atualizado_em = now()
                 where tipo = ? and chave_negocio = ? and status = 'EXECUTANDO'
                """, tipo, chaveNegocio) == 1;
    }

    /** Operação: depois de resolver a causa de uma INTERVENCAO, continua de onde parou. */
    @Transactional
    public boolean retomar(UUID sagaId) {
        return jdbc.update("""
                update saga set status = status_anterior, status_anterior = null, tentativas = 0,
                       proxima_em = now(), atualizado_em = now()
                 where id = ? and status = 'INTERVENCAO'
                """, sagaId) == 1;
    }

    @Scheduled(fixedDelayString = "${saga.worker.interval-ms:500}")
    public void executarPendentes() {
        for (int i = 0; i < MAX_SAGAS_POR_CICLO; i++) {
            Execucao saga = tx.execute(s -> assumirProxima());
            if (saga == null) {
                return;
            }
            try {
                if (saga.compensando()) {
                    compensar(saga);
                } else {
                    avancar(saga);
                }
            } catch (LeasePerdida e) {
                log.warn("saga {} assumida por outra instância; abandonando", saga.id());
            }
        }
    }

    // ------------------------------------------------------------------ execução

    private void avancar(Execucao saga) {
        SagaDefinition def = definicao(saga.tipo());
        Map<String, PassoSalvo> salvos = passosSalvos(saga.id());
        boolean semVolta = def.passos().stream().anyMatch(p -> p.tipo() == Tipo.PONTO_SEM_VOLTA
                && salvos.containsKey(p.nome()) && salvos.get(p.nome()).concluido());
        int tentativa = saga.tentativa();

        for (Passo passo : def.passos()) {
            PassoSalvo salvo = salvos.get(passo.nome());
            if (salvo != null && salvo.concluido()) {
                continue;
            }
            // sem ponto sem volta no fluxo, um passo REPETIVEL iniciado cumpre esse papel
            boolean podeDesistir = !semVolta && passo.tipo() != Tipo.REPETIVEL;
            if (podeDesistir) {
                String motivo = motivoParaDesistir(saga.id());
                if (motivo != null) {
                    iniciarCompensacao(saga, motivo);
                    return;
                }
            }
            marcarIniciado(saga, passo.nome());
            String resultado;
            try {
                conferirLimite(tentativa);
                resultado = passo.executar(contexto(saga, passo.nome(), salvos));
            } catch (RecusaDefinitiva e) {
                if (podeDesistir) {
                    iniciarCompensacao(saga, passo.nome() + ": " + e.getMessage());
                } else {
                    pedirIntervencao(saga, "EXECUTANDO", passo.nome() + " recusado após o ponto sem volta: " + e.getMessage());
                }
                return;
            } catch (RuntimeException e) {
                // timeout, 5xx, conexão: o passo PODE ter acontecido. Repete com a mesma chave.
                if (tentativa < MAX_TENTATIVAS) {
                    reagendar(saga, tentativa, passo.nome() + ": " + e);
                } else if (podeDesistir) {
                    iniciarCompensacao(saga, passo.nome() + " esgotou tentativas: " + e);
                } else {
                    pedirIntervencao(saga, "EXECUTANDO", passo.nome() + " esgotou tentativas: " + e);
                }
                return;
            }
            marcarConcluido(saga, passo.nome(), resultado);
            salvos.put(passo.nome(), new PassoSalvo("CONCLUIDO", resultado));
            semVolta |= passo.tipo() == Tipo.PONTO_SEM_VOLTA;
            tentativa = 1;
        }
        encerrar(saga, "CONCLUIDA");
    }

    /** Desfaz, na ordem inversa, todo passo iniciado — inclusive o que não se sabe se aconteceu. */
    private void compensar(Execucao saga) {
        SagaDefinition def = definicao(saga.tipo());
        Map<String, PassoSalvo> salvos = passosSalvos(saga.id());
        int tentativa = saga.tentativa();

        for (int i = def.passos().size() - 1; i >= 0; i--) {
            Passo passo = def.passos().get(i);
            PassoSalvo salvo = salvos.get(passo.nome());
            if (salvo == null || "COMPENSADO".equals(salvo.status())) {
                continue;
            }
            renovarLease(saga);
            try {
                conferirLimite(tentativa);
                passo.compensar(contexto(saga, passo.nome(), salvos));
            } catch (RuntimeException e) {
                if (tentativa < MAX_TENTATIVAS) {
                    reagendar(saga, tentativa, "compensar " + passo.nome() + ": " + e);
                } else {
                    pedirIntervencao(saga, "COMPENSANDO", "compensação de " + passo.nome() + " não passa: " + e);
                }
                return;
            }
            comLease(saga, "tentativas = 0", () -> jdbc.update(
                    "update saga_passo set status = 'COMPENSADO', atualizado_em = now() where saga_id = ? and passo = ?",
                    saga.id(), passo.nome()));
            tentativa = 1;
        }
        encerrar(saga, "COMPENSADA");
    }

    /** A tentativa é contada ao assumir a saga: um passo que derruba a JVM também esgota o limite. */
    private static void conferirLimite(int tentativa) {
        if (tentativa > MAX_TENTATIVAS) {
            throw new IllegalStateException("tentativas anteriores não terminaram (crash?)");
        }
    }

    // ------------------------------------------------------------------ estado

    private Execucao assumirProxima() {
        UUID token = UUID.randomUUID();
        // só tipos que esta versão conhece: num deploy gradual, a instância antiga não pega saga nova
        String tipos = definicoes.keySet().stream().map(t -> "?").collect(Collectors.joining(","));
        var args = new ArrayList<Object>(List.of(token, LEASE.toSeconds()));
        args.addAll(definicoes.keySet());
        return jdbc.query("""
                update saga set lease_token = ?, lease_ate = now() + ? * interval '1 second',
                       tentativas = tentativas + 1
                 where id = (select id from saga
                              where status in ('EXECUTANDO', 'COMPENSANDO')
                                and proxima_em <= now()
                                and (lease_ate is null or lease_ate < now())
                                and tipo in (%s)
                              order by proxima_em
                              limit 1
                                for update skip locked)
                returning id, tipo, chave_negocio, payload::text as payload, status, tentativas
                """.formatted(tipos),
                (rs, n) -> new Execucao(rs.getObject("id", UUID.class), rs.getString("tipo"),
                        rs.getString("chave_negocio"), rs.getString("payload"),
                        "COMPENSANDO".equals(rs.getString("status")), rs.getInt("tentativas"), token),
                args.toArray()).stream().findFirst().orElse(null);
    }

    private void marcarIniciado(Execucao saga, String passo) {
        comLease(saga, null, () -> jdbc.update("""
                insert into saga_passo (saga_id, passo, status) values (?, ?, 'INICIADO')
                on conflict (saga_id, passo) do nothing
                """, saga.id(), passo));
    }

    private void marcarConcluido(Execucao saga, String passo, String resultado) {
        comLease(saga, "tentativas = 0, ultimo_erro = null", () -> jdbc.update("""
                update saga_passo set status = 'CONCLUIDO', resultado = ?, atualizado_em = now()
                 where saga_id = ? and passo = ?
                """, resultado, saga.id(), passo));
    }

    private void renovarLease(Execucao saga) {
        comLease(saga, null, () -> { });
    }

    /** Grava o avanço e renova a lease na mesma transação, só se esta instância ainda é a dona. */
    private void comLease(Execucao saga, String extra, Runnable gravacao) {
        tx.executeWithoutResult(s -> {
            int linhas = jdbc.update("update saga set lease_ate = now() + ? * interval '1 second', atualizado_em = now()"
                    + (extra == null ? "" : ", " + extra) + " where id = ? and lease_token = ?",
                    LEASE.toSeconds(), saga.id(), saga.token());
            if (linhas == 0) {
                throw new LeasePerdida();
            }
            gravacao.run();
        });
    }

    private void iniciarCompensacao(Execucao saga, String motivo) {
        log.warn("saga {} ({} {}) vai compensar: {}", saga.id(), saga.tipo(), saga.chaveNegocio(), motivo);
        soltar(saga, "status = 'COMPENSANDO', tentativas = 0, proxima_em = now(), ultimo_erro = ?", cortar(motivo));
    }

    private void reagendar(Execucao saga, int tentativa, String erro) {
        long teto = Math.min(BACKOFF_MAXIMO.toMillis(), BACKOFF_INICIAL.toMillis() << Math.min(tentativa - 1, 20));
        long espera = teto / 2 + ThreadLocalRandom.current().nextLong(teto / 2 + 1);  // jitter
        log.info("saga {} tentativa {} falhou, repete em {} ms: {}", saga.id(), tentativa, espera, erro);
        soltar(saga, "tentativas = ?, proxima_em = now() + ? * interval '1 millisecond', ultimo_erro = ?",
                tentativa, espera, cortar(erro));
    }

    private void pedirIntervencao(Execucao saga, String statusAnterior, String motivo) {
        log.error("saga {} ({} {}) precisa de INTERVENCAO: {}", saga.id(), saga.tipo(), saga.chaveNegocio(), motivo);
        soltar(saga, "status = 'INTERVENCAO', status_anterior = ?, ultimo_erro = ?", statusAnterior, cortar(motivo));
    }

    private void encerrar(Execucao saga, String status) {
        soltar(saga, "status = ?", status);
    }

    private void soltar(Execucao saga, String set, Object... valores) {
        var args = new ArrayList<Object>(List.of(valores));
        args.add(saga.id());
        args.add(saga.token());
        int linhas = jdbc.update("update saga set " + set + ", lease_token = null, lease_ate = null, atualizado_em = now()"
                + " where id = ? and lease_token = ?", args.toArray());
        if (linhas == 0) {
            throw new LeasePerdida();
        }
    }

    private String motivoParaDesistir(UUID sagaId) {
        return jdbc.queryForObject("""
                select case when cancelar then 'cancelamento solicitado'
                            when prazo_em < now() then 'prazo da saga vencido' end
                  from saga where id = ?
                """, String.class, sagaId);
    }

    private Map<String, PassoSalvo> passosSalvos(UUID sagaId) {
        var passos = new HashMap<String, PassoSalvo>();
        jdbc.query("select passo, status, resultado from saga_passo where saga_id = ?", rs -> {
            passos.put(rs.getString("passo"), new PassoSalvo(rs.getString("status"), rs.getString("resultado")));
        }, sagaId);
        return passos;
    }

    private static Contexto contexto(Execucao saga, String passo, Map<String, PassoSalvo> salvos) {
        var resultados = new HashMap<String, String>();
        salvos.forEach((nome, p) -> resultados.put(nome, p.resultado()));
        return new Contexto(saga.id(), saga.chaveNegocio(), saga.payload(), passo, resultados);
    }

    private SagaDefinition definicao(String tipo) {
        SagaDefinition def = definicoes.get(tipo);
        if (def == null) {
            throw new IllegalArgumentException("saga sem definição: " + tipo);
        }
        return def;
    }

    private static String cortar(String s) {
        return s.length() <= 1000 ? s : s.substring(0, 1000);
    }

    private record Execucao(UUID id, String tipo, String chaveNegocio, String payload, boolean compensando,
                            int tentativa, UUID token) {}

    private record PassoSalvo(String status, String resultado) {
        boolean concluido() {
            return "CONCLUIDO".equals(status);
        }
    }

    private static class LeasePerdida extends RuntimeException {}
}
