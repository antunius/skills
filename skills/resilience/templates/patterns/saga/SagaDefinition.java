package com.example.app.saga; // ADJUST

import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Steps of a saga, in order: COMPENSABLE* → POINT_OF_NO_RETURN? → RETRIABLE*.
 *
 * - COMPENSABLE: can be undone (reservation). Comes before the point of no return.
 * - POINT_OF_NO_RETURN: once completed, the saga only moves forward (charge). It also needs a compensation, for
 *   the case in which the result was left unknown (timeout) and the attempts ran out.
 * - RETRIABLE: must finish; keeps trying until it succeeds. If the destination can refuse for good, the step is
 *   not retriable: put it (or a pre-reservation of it) before the point of no return.
 *
 * The step's name is stored in the database: do not rename or remove a step with sagas in progress. Did the flow
 * change? Create another type (e.g. "order-v2") and keep the old one until it drains.
 */
public record SagaDefinition(String type, Duration deadline, List<Step> steps) {

    public enum Type { COMPENSABLE, POINT_OF_NO_RETURN, RETRIABLE }

    public interface Step {
        String name();

        Type type();

        /**
         * May run more than once (crash, timeout): send ctx.key() as the Idempotency-Key.
         * Returns an optional result for the next steps. Exceptions: {@link PermanentRejection} = the
         * business said no (4xx), repeating is useless; any other = transient or unknown, retry.
         */
        String execute(Context ctx);

        /**
         * Undoes by the original ctx.key(), not by an id that may never have arrived. Must accept:
         * running twice; a step that never happened (the destination answers ok AND from then on refuses that key,
         * otherwise the delayed original request arrives after the cancellation and applies the effect).
         */
        void compensate(Context ctx);
    }

    /** @param results result of the steps already completed, by name */
    public record Context(UUID sagaId, String businessKey, String payload, String step,
                          Map<String, String> results) {

        /** Stable across attempts and restarts: the same key in every repetition of this step. */
        public String key() {
            return sagaId + ":" + step;
        }

        /** Idempotency-Key of the compensation itself (two refunds with the same key = one refund). */
        public String compensationKey() {
            return key() + ":compensation";
        }
    }

    /** The destination refused because of a business rule: no balance, no stock, invalid data. */
    public static class PermanentRejection extends RuntimeException {
        public PermanentRejection(String reason) {
            super(reason);
        }

        public PermanentRejection(String reason, Throwable cause) {
            super(reason, cause);
        }
    }

    public SagaDefinition {
        steps = List.copyOf(steps);
        var names = new HashSet<String>();
        Type previous = Type.COMPENSABLE;
        for (Step p : steps) {
            if (!names.add(p.name())) {
                throw new IllegalArgumentException("duplicate step: " + p.name());
            }
            boolean outOfOrder = p.type().compareTo(previous) < 0;
            boolean twoPointsOfNoReturn = p.type() == Type.POINT_OF_NO_RETURN && previous == Type.POINT_OF_NO_RETURN;
            if (outOfOrder || twoPointsOfNoReturn) {
                throw new IllegalArgumentException("invalid order at '" + p.name()
                        + "': use COMPENSABLE* → POINT_OF_NO_RETURN? → RETRIABLE*");
            }
            previous = p.type();
        }
    }
}
