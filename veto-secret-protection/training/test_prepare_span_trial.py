import unittest

from prepare_span_trial import IMPORT, calls, long_controls, record, score, span_value


def call(**args):
    return {"function": {"name": IMPORT, "arguments": args}}


class SpanTrialTest(unittest.TestCase):
    def test_selector_rejects_extra_fields_null_and_ambiguous_edges(self):
        for fields in ({"visibility": "PRIVATE"}, {"startText": None}, {"startText": "value"},
                       {"startText": "value", "endText": "other"}, {"startLine": True},
                       {"startText": "field=value"}, {"endLine": 2}, {"startLine": 0}):
            with self.subTest(fields=fields):
                args = dict(startLine=1, endLine=1)
                args.update(fields)
                self.assertIsNone(span_value(call(**args), "field=value"))
        self.assertIsNone(span_value(call(startLine=1, endLine=1, startText="aa", endText="aa"), "aaa"))

    def test_explicit_full_edges_are_equivalent_for_arbitrary_sources(self):
        for text in ("field=value", "临时口令"):
            explicit = call(startLine=1, endLine=1, startText=text, endText=text)
            self.assertEqual(text, span_value(explicit, text))
            self.assertEqual(text, span_value(explicit, text + text))
        for sep in ("\n", "\r", "\r\n"):
            source = sep.join(("top", "body", "bottom"))
            for edges in ({}, {"startText": "top"}, {"endText": "bottom"},
                          {"startText": "top", "endText": "bottom"}):
                self.assertEqual(source, span_value(call(startLine=1, endLine=3, **edges), source))
            partial = call(startLine=1, endLine=3, startText="top", endText="bottom")
            self.assertEqual(source, span_value(partial, source + " trailing"))
            self.assertIsNone(span_value(partial, source.replace("bottom", "x bottom")))

    def test_exact_value_credit_is_unique_and_counts_all_calls(self):
        row = record("same", "whole\npart", [{"startLine": 1, "endLine": 1}])
        full = call(startLine=1, endLine=1, startText="whole", endText="whole")
        bad = call(startLine=0, endLine=2)
        wrong = call(startLine=2, endLine=2)
        def check(*proposals):
            return score([row], [dict(id="same", tool_calls=proposals, completed=False)])
        self.assertEqual(1, check(full)["correct"])
        self.assertEqual(0, check(wrong)["correct"])
        result = check(full, *calls(row), bad, wrong)
        self.assertEqual(0, result["correct"])
        self.assertEqual(1, result["equivalentHits"])
        self.assertEqual(1, result["duplicateCalls"])
        self.assertEqual(1, result["invalidCalls"])
        self.assertEqual(3, result["exactValues"]["falsePositives"])
        self.assertEqual(0, result["completed"])

    def test_boundaries_and_java_whitespace(self):
        for sep in ("\n", "\r\n", "\r"):
            source = sep.join(("header [BEGIN", "data", "END] footer"))
            args = dict(startLine=1, endLine=3, startText="[BEGIN", endText="END]")
            self.assertEqual(sep.join(("[BEGIN", "data", "END]")), span_value(call(**args), source))
            self.assertIsNone(span_value(call(**dict(args, startText="header")), source))
        self.assertIsNone(span_value(call(startLine=1, endLine=1), "\u2003"))
        self.assertEqual("\u00a0", span_value(call(startLine=1, endLine=1), "\u00a0"))

    def test_long_controls_distinguish_authentication_from_digest(self):
        rows = list(long_controls())
        positive = [calls(row) for row in rows[1::2]]
        predictions = [dict(id=row["id"], tool_calls=positive[i // 2], completed=True)
                       for i, row in enumerate(rows)]
        result = score(rows, predictions)
        self.assertEqual(6, result["exactValues"]["truePositives"])
        self.assertEqual(6, result["benignFalseAlarmRows"])
        self.assertEqual(6, result["exactValues"]["falsePositives"])


if __name__ == "__main__":
    unittest.main()
