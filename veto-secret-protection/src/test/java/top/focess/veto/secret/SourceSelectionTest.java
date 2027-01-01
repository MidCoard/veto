package top.focess.veto.secret;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import org.junit.jupiter.api.Test;

class SourceSelectionTest {
    @Test
    void multipleFieldsReceiveOnlyLineNumbers() {
        var value = "AkzY9pAbL4qx";
        var token = "HaLFj0uAS901";
        var source = "x: " + value + "; y=" + token + "; digest: abcdef123456\r\nz: " + token;
        assertEquals("1 | " + source.replace("\r\n", "\r\n2 | "), SecretAgent.sourceInput(source));
        assertEquals(value, SourceSelection.resolve(source, 1, 1, value, value));
    }

    @Test
    void preservesOriginalLineSeparatorsAndCutsExplicitEdges() {
        var source = "key=\"BEGIN\r\nBODY\r\nEND\"";
        assertEquals("BEGIN\r\nBODY\r\nEND", SourceSelection.resolve(source, 1, 3, "BEGIN", "END"));
        assertEquals("1 | key=\"BEGIN\r\n2 | BODY\r\n3 | END\"", SourceSelection.numbered(source));
    }

    @Test
    void rejectsUncoveredCharactersAndPartialOverlaps() {
        assertThrows(
                IllegalArgumentException.class,
                () -> SourceSelection.resolve("start\nextra end", 1, 2, null, "end"));
        assertThrows(
                IllegalArgumentException.class,
                () -> SourceSelection.resolve("abc abc", 1, 1, "absent", "absent"));
        assertThrows(
                IllegalArgumentException.class,
                () -> SourceSelection.resolve("aaa", 1, 1, "aa", "aa"));
        assertEquals("abc", SourceSelection.resolve("abc abc", 1, 1, "abc", "abc"));
        assertEquals("abc", SourceSelection.resolve("abcabc", 1, 1, "abc", "abc"));
        assertThrows(
                IllegalArgumentException.class,
                () -> SourceSelection.resolve("abc", 1, 1, "abc", null));
        assertEquals("abc", SourceSelection.resolve("abc abc\nlabel: abc", 2, 2, "abc", "abc"));
    }
}
