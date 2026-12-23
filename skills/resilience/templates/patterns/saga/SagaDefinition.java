package com.exemplo.app.saga; // AJUSTE

import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Passos de uma saga, em ordem: COMPENSAVEL* → PONTO_SEM_VOLTA? → REPETIVEL*.
 *
 * - COMPENSAVEL: dá para desfazer (reserva). Fica antes do ponto sem volta.
 * - PONTO_SEM_VOLTA: concluiu, a saga só anda para frente (cobrança). Também precisa de compensação, para
 *   o caso em que o resultado ficou desconhecido (timeout) e as tentativas acabaram.
 * - REPETIVEL: tem que terminar; insiste até conseguir. Se o destino pode recusar de vez, o passo não é
 *   repetível: ponha-o (ou uma pré-reserva dele) antes do ponto sem volta.
 *
 * O nome do passo é gravado no banco: não renomeie nem remova passo com saga em andamento. Mudou o fluxo?
 * Crie outro tipo (ex.: "pedido-v2") e mantenha o antigo até esvaziar.
 */
public record SagaDefinition(String tipo, Duration prazo, List<Passo> passos) {

    public enum Tipo { COMPENSAVEL, PONTO_SEM_VOLTA, REPETIVEL }

    public interface Passo {
        String nome();

        Tipo tipo();

        /**
         * Pode rodar mais de uma vez (crash, timeout): envie ctx.chave() como Idempotency-Key.
         * Devolve um resultado opcional para os passos seguintes. Exceções: {@link RecusaDefinitiva} = o
         * negócio disse não (4xx), não adianta repetir; qualquer outra = transitória ou desconhecida, repete.
         */
        String executar(Contexto ctx);

        /**
         * Desfaz pelo ctx.chave() original, não por um id que talvez nunca tenha chegado. Precisa aceitar:
         * rodar duas vezes; passo que nunca aconteceu (o destino responde ok E passa a recusar essa chave,
         * senão a requisição original atrasada chega depois do cancelamento e aplica o efeito).
         */
        void compensar(Contexto ctx);
    }

    /** @param resultados resultado dos passos já concluídos, por nome */
    public record Contexto(UUID sagaId, String chaveNegocio, String payload, String passo,
                           Map<String, String> resultados) {

        /** Estável entre tentativas e reinícios: a mesma chave em toda repetição deste passo. */
        public String chave() {
            return sagaId + ":" + passo;
        }

        /** Idempotency-Key da própria compensação (dois estornos com a mesma chave = um estorno). */
        public String chaveCompensacao() {
            return chave() + ":compensacao";
        }
    }

    /** O destino recusou por regra de negócio: sem saldo, sem estoque, dado inválido. */
    public static class RecusaDefinitiva extends RuntimeException {
        public RecusaDefinitiva(String motivo) {
            super(motivo);
        }

        public RecusaDefinitiva(String motivo, Throwable causa) {
            super(motivo, causa);
        }
    }

    public SagaDefinition {
        passos = List.copyOf(passos);
        var nomes = new HashSet<String>();
        Tipo anterior = Tipo.COMPENSAVEL;
        for (Passo p : passos) {
            if (!nomes.add(p.nome())) {
                throw new IllegalArgumentException("passo repetido: " + p.nome());
            }
            boolean foraDeOrdem = p.tipo().compareTo(anterior) < 0;
            boolean doisPontosSemVolta = p.tipo() == Tipo.PONTO_SEM_VOLTA && anterior == Tipo.PONTO_SEM_VOLTA;
            if (foraDeOrdem || doisPontosSemVolta) {
                throw new IllegalArgumentException("ordem inválida em '" + p.nome()
                        + "': use COMPENSAVEL* → PONTO_SEM_VOLTA? → REPETIVEL*");
            }
            anterior = p.tipo();
        }
    }
}
