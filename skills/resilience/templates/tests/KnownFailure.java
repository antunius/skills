package com.example.app.resilience; // ADJUST: src/test/java/<project's package>/resilience/

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;
import java.lang.reflect.Method;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.api.extension.ExtensionContext;
import org.junit.jupiter.api.extension.InvocationInterceptor;
import org.junit.jupiter.api.extension.ReflectiveInvocationContext;
import org.opentest4j.TestAbortedException;

/**
 * Documents a weakness that was proven and is not fixed yet. The test describes the RIGHT behavior:
 *
 * <ul>
 *   <li>the assertion fails: the weakness is still there. The test is reported as skipped, with the reason (in the
 *       console and in the XML report), and the build stays green;</li>
 *   <li>the test passes: it was fixed. The test FAILS until this annotation is removed, and from then on it is a regression
 *       test;</li>
 *   <li>any other error (container down, failure that was not injected): the test FAILS. A broken environment is not a
 *       known failure.</li>
 * </ul>
 *
 * Do not use it to silence a flaky test or a new bug.
 */
@Target(ElementType.METHOD)
@Retention(RetentionPolicy.RUNTIME)
@ExtendWith(KnownFailure.Extension.class)
public @interface KnownFailure {

    /** Finding in resilience/audit.md. */
    String id();

    /** What goes wrong, for whoever reads the build report. */
    String description();

    /** Scenario that proved it in Docker (resilience/test.sh); empty if there is none. */
    String scenario() default "";

    class Extension implements InvocationInterceptor {

        @Override
        public void interceptTestMethod(Invocation<Void> invocation, ReflectiveInvocationContext<Method> method,
                                        ExtensionContext context) throws Throwable {
            expectFailure(invocation, method);
        }

        @Override
        public void interceptTestTemplateMethod(Invocation<Void> invocation, ReflectiveInvocationContext<Method> method,
                                                ExtensionContext context) throws Throwable {
            expectFailure(invocation, method);
        }

        private static void expectFailure(Invocation<Void> invocation, ReflectiveInvocationContext<Method> method) throws Throwable {
            KnownFailure known = method.getExecutable().getAnnotation(KnownFailure.class);
            String name = known.id() + (known.scenario().isEmpty() ? "" : " (" + known.scenario() + ")");
            try {
                invocation.proceed();
            } catch (Throwable error) {
                AssertionError assertion = assertionOf(error);
                if (assertion == null) {
                    throw error;
                }
                String reason = "KNOWN FAILURE " + name + ": " + known.description();
                System.out.println(reason);       // Maven's console shows only how many were skipped
                throw new TestAbortedException(reason + " | " + assertion.getMessage(), error);
            }
            throw new AssertionError(name + " no longer happens. Remove @KnownFailure from " + method.getExecutable().getName()
                    + " to keep it as a regression test, and update resilience/audit.md");
        }

        /** Awaitility reports an assertion that never became true as its own exception, with the assertion as the cause. */
        private static AssertionError assertionOf(Throwable error) {
            if (error instanceof AssertionError assertion) {
                return assertion;
            }
            boolean awaitility = error.getClass().getName().equals("org.awaitility.core.ConditionTimeoutException");
            return awaitility && error.getCause() instanceof AssertionError assertion ? assertion : null;
        }
    }
}
