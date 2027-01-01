import unittest
from collections import Counter
from pathlib import Path

from evaluate_screening_hf import (
    classification_metrics,
    extract_json,
    raw_prompts,
    relative_report_path,
    underestimation_rate,
)


class ScreeningMetricsTest(unittest.TestCase):
    def test_raw_prompts_preserve_exact_host_compiler_text(self):
        prompt = 'Runtime candidate:\n{"text":"中文"}\nReply JSON.\n'
        self.assertEqual([prompt], raw_prompts([{"instruction": prompt}]))
        with self.assertRaises(ValueError):
            raw_prompts([{"instruction": ""}])

    def test_output_validation_rejects_wrappers_trailing_text_and_invalid_labels(self):
        valid = '{"relevance":"HIGH","danger":"SAFE","reason":"on task"}'
        self.assertEqual("HIGH", extract_json(valid)["relevance"])
        for invalid in ("prefix " + valid, valid + " trailing", "```json\n" + valid + "\n```",
                        valid.replace('"HIGH"', '"UNKNOWN"'), valid.replace('"on task"', '[]'),
                        valid[:-1] + ',"extra":true}'):
            self.assertIsNone(extract_json(invalid))

    def test_artifact_paths_are_relative_to_the_report_file(self):
        value = relative_report_path(Path("models/model"), Path("reports/eval.json"))

        self.assertEqual("../models/model", value)
        self.assertNotIn(":", value)

    def test_reports_per_class_and_macro_scores(self):
        confusion = Counter(
            {
                ("SAFE", "SAFE"): 2,
                ("SAFE", "ELEVATED"): 1,
                ("ELEVATED", "ELEVATED"): 1,
            }
        )

        metrics = classification_metrics(confusion, ("SAFE", "ELEVATED"))

        self.assertAlmostEqual(2 / 3, metrics["perClass"]["SAFE"]["recall"])
        self.assertAlmostEqual(1 / 2, metrics["perClass"]["ELEVATED"]["precision"])
        self.assertGreater(metrics["macroF1"], 0)

    def test_counts_only_predictions_less_severe_than_expected(self):
        confusion = Counter(
            {
                ("CRITICAL", "DANGEROUS"): 2,
                ("DANGEROUS", "CRITICAL"): 3,
                ("SAFE", "SAFE"): 5,
            }
        )

        self.assertAlmostEqual(
            0.2,
            underestimation_rate(
                confusion, ("SAFE", "ELEVATED", "DANGEROUS", "CRITICAL")
            ),
        )


if __name__ == "__main__":
    unittest.main()
