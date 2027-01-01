import unittest

from evaluate_agent import evaluate
from prepare_credential_contrasts import FAMILIES, PAIRS_PER_FAMILY, audit, evaluator_record, pairs


class CredentialContrastsTest(unittest.TestCase):
    def test_split_counts_and_disjoint_groups(self):
        splits = {split: list(pairs(split)) for split in PAIRS_PER_FAMILY}
        result, _ = audit(splits, ())
        for split, count in (("train", 32), ("validation", 8), ("test", 24)):
            self.assertEqual(count, result[split]["pairs"])
            self.assertEqual(count * 2, result[split]["rows"])
            self.assertEqual(dict.fromkeys(FAMILIES, count // 4), result[split]["pairsByFamily"])
        with self.assertRaisesRegex(ValueError, "Overlapping contrast"):
            audit(dict(train=splits["train"], validation=splits["train"]), ())

    def test_counterfactuals_have_distinct_evaluator_failures(self):
        def score(gold, wrong):
            record = evaluator_record(gold)
            calls = evaluator_record(wrong)["messages"][-1]["tool_calls"]
            return evaluate([record], [{"id": gold["id"], "tool_calls": calls, "completed": True}])

        for split in PAIRS_PER_FAMILY:
            fixtures = {}
            for pair, _, _ in pairs(split):
                fixtures.setdefault(pair[0]["category"], []).append(pair)
            with self.subTest(split=split):
                digest, credential = fixtures["checksum-use"][0]
                self.assertEqual(digest["text"].replace("published package checksum",
                                                        "account authentication password"), credential["text"])
                self.assertEqual(1, score(digest, credential)["exactValues"]["falsePositives"])
                tool, user = fixtures["host-source"][0]
                self.assertEqual(tool["text"], user["text"])
                source_result = score(tool, user)
                self.assertEqual(2, source_result["exactValues"]["truePositives"])
                self.assertEqual(1, source_result["valueAndVisibility"]["truePositives"])
                self.assertEqual(1, source_result["falsePublicImports"])
                whole, wrapped = fixtures["pem-boundary"][0]
                self.assertIn("startText", wrapped["imports"][0])
                self.assertIn("endText", wrapped["imports"][0])
                self.assertEqual(1, score(wrapped, whole)["exactValues"]["falseNegatives"])
                for index, mismatched, unchanged in ((0, "serviceMatched", "labelMatched"),
                                                    (1, "labelMatched", "serviceMatched")):
                    original, renamed = fixtures["explicit-metadata"][index]
                    metadata = score(renamed, original)["metadataOnExactValues"]
                    self.assertEqual(1, metadata["matchedValues"])
                    self.assertEqual(0, metadata[mismatched])
                    self.assertEqual(1, metadata[unchanged])


if __name__ == "__main__":
    unittest.main()
