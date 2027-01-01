package top.focess.veto.builtin.planning;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

class CheckEvaluatorTest {
    @Test
    void javaRegexRetainsFindAndBackreferenceSemantics() {
        var scope = new PlanVariables(new ObjectMapper());
        scope.put("report", "prefix aa suffix");
        assertTrue(CheckEvaluator.evaluate(new Check.Matches("report", "(a)\\1"), scope, 0));
    }

    @Test
    void catastrophicBacktrackingFailsTheCheck() {
        var scope = new PlanVariables(new ObjectMapper());
        scope.put("report", "a".repeat(20000));
        assertFalse(CheckEvaluator.evaluate(new Check.Matches("report", "^(a+)+b$"), scope, 0));
    }
}
