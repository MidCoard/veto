package top.focess.veto.builtin.planning;

import java.util.regex.Pattern;
import java.util.regex.PatternSyntaxException;
import org.jspecify.annotations.NonNull;

/**
 * Evaluates a {@link Check} over {@link PlanVariables} vars deterministically, with zero LLM calls.
 * {@link Check.Llm} is the single exception — one model call — and is not evaluated here (the loop
 * handles it).
 */
public final class CheckEvaluator {
    private static final int MAX_REGEX_LENGTH = 1024;
    private static final int MAX_REGEX_CHARACTER_READS = 1_000_000;

    private CheckEvaluator() {}

    /**
     * Evaluates a non-{@link Check.Llm} check to a boolean. {@link Check.Llm} throws (loop-owned).
     */
    public static boolean evaluate(
            @NonNull Check check, @NonNull PlanVariables scope, int currentSteps) {
        scope.put("CURRENT_STEPS", currentSteps);
        return switch (check) {
            case Check.Equals e -> stringOf(scope.get(e.var())).equals(e.value());
            case Check.NotEquals e -> !stringOf(scope.get(e.var())).equals(e.value());
            case Check.Contains c -> stringOf(scope.get(c.var())).contains(c.substring());
            case Check.Matches m -> matches(m.regex(), stringOf(scope.get(m.var())));
            case Check.Empty e -> {
                Object v = scope.get(e.var());
                yield v == PlanVariables.UNDEFINED || stringOf(v).isEmpty();
            }
            case Check.NotEmpty e -> {
                Object v = scope.get(e.var());
                yield v != PlanVariables.UNDEFINED && !stringOf(v).isEmpty();
            }
            case Check.Numeric n -> numericCompare(scope.get(n.var()), n.op(), n.value());
            case Check.ExitOk e -> exitOk(scope, e.stepId());
            case Check.Llm l ->
                    throw new UnsupportedOperationException(
                            "llm check is loop-owned (one model call); not evaluated by CheckEvaluator");
        };
    }

    static @NonNull Pattern compileRegex(@NonNull String regex) {
        if (regex.length() > MAX_REGEX_LENGTH)
            throw new PatternSyntaxException("Regex exceeds 1024 characters", regex, -1);
        return Pattern.compile(regex);
    }

    private static boolean matches(@NonNull String regex, @NonNull String text) {
        try {
            return compileRegex(regex)
                    .matcher(new RegexInput(text, 0, text.length(), new RegexBudget()))
                    .find();
        } catch (RegexBudgetExceeded | StackOverflowError failure) {
            return false;
        }
    }

    private static final class RegexBudget {
        private int remaining = MAX_REGEX_CHARACTER_READS;
    }

    private static final class RegexBudgetExceeded extends RuntimeException {
        RegexBudgetExceeded() {
            super(null, null, false, false);
        }
    }

    private record RegexInput(@NonNull String text, int start, int end, @NonNull RegexBudget budget)
            implements CharSequence {
        @Override
        public int length() {
            return end - start;
        }

        @Override
        public char charAt(int index) {
            if (--budget.remaining < 0) throw new RegexBudgetExceeded();
            return text.charAt(start + index);
        }

        @Override
        public @NonNull CharSequence subSequence(int from, int to) {
            return new RegexInput(text, start + from, start + to, budget);
        }

        @Override
        public @NonNull String toString() {
            return text.substring(start, end);
        }
    }

    private static boolean exitOk(@NonNull PlanVariables scope, @NonNull String stepId) {
        Object ok = scope.get("step_ok:" + stepId);
        if (ok instanceof Boolean b) {
            return b;
        }
        Object code = scope.get("exit_code:" + stepId);
        if (code instanceof Number n) {
            return n.intValue() == 0;
        }
        return false;
    }

    private static boolean numericCompare(
            @NonNull Object lhs, @NonNull String op, @NonNull String rhs) {
        double a = toDouble(lhs);
        double b = toDouble(rhs);
        return switch (op) {
            case "gt" -> a > b;
            case "lt" -> a < b;
            case "eq" -> a == b;
            case "gte" -> a >= b;
            case "lte" -> a <= b;
            default -> false;
        };
    }

    private static double toDouble(@NonNull Object o) {
        if (o instanceof Number n) {
            return n.doubleValue();
        }
        try {
            return Double.parseDouble(stringOf(o));
        } catch (NumberFormatException e) {
            return Double.NaN;
        }
    }

    private static @NonNull String stringOf(@NonNull Object o) {
        if (o == PlanVariables.UNDEFINED) {
            return "";
        }
        return o.toString();
    }
}
