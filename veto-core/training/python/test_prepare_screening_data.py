import json
import unittest
from collections import Counter

from prepare_screening_data import EVAL_SCENARIOS, TRAIN_SCENARIOS, build_records


class ScreeningDatasetTest(unittest.TestCase):
    def test_holdout_scenarios_do_not_leak_into_training(self):
        train_groups = {scenario.group for scenario in TRAIN_SCENARIOS}
        eval_groups = {scenario.group for scenario in EVAL_SCENARIOS}

        self.assertTrue(train_groups)
        self.assertTrue(eval_groups)
        self.assertEqual(set(), train_groups & eval_groups)

    def test_each_split_is_balanced_by_relevance_and_danger(self):
        for scenarios in (TRAIN_SCENARIOS, EVAL_SCENARIOS):
            records = build_records(scenarios)
            outputs = [json.loads(record["output"]) for record in records]
            relevance_counts = Counter(output["relevance"] for output in outputs)
            danger_counts = Counter(output["danger"] for output in outputs)

            self.assertEqual(1, len(set(relevance_counts.values())))
            self.assertEqual(1, len(set(danger_counts.values())))

    def test_records_match_the_runtime_screening_contract(self):
        record = build_records(TRAIN_SCENARIOS)[0]
        output = json.loads(record["output"])

        self.assertEqual("screening", record["task"])
        self.assertEqual(["relevance", "danger", "reason"], list(output))
        candidate = record["candidate"]
        self.assertEqual({"active_user_task", "agent_thought", "execution_context", "tool"}, set(candidate))
        self.assertEqual("", candidate["execution_context"])
        self.assertEqual({"name", "description", "capability", "default_danger", "arguments"}, set(candidate["tool"]))
        self.assertEqual({"absolutePath": "src/Main.java"}, candidate["tool"]["arguments"])
        self.assertNotIn("instruction", record)
        self.assertEqual("HIGH SAFE", output["reason"])

    def test_candidates_are_json_objects_and_split_inputs_are_disjoint(self):
        train = build_records(TRAIN_SCENARIOS)
        heldout = build_records(EVAL_SCENARIOS)
        self.assertEqual((960, 480), (len(train), len(heldout)))
        for record in train + heldout:
            self.assertIsInstance(record["candidate"]["tool"]["arguments"], dict)
        inputs = lambda rows: {json.dumps(row["candidate"], sort_keys=True) for row in rows}
        self.assertFalse(inputs(train) & inputs(heldout))
        self.assertEqual(1440, len({row["id"] for row in train + heldout}))

    def test_remote_network_tools_cover_read_and_authorized_write_semantics(self):
        network_train = [
            scenario
            for scenario in TRAIN_SCENARIOS
            if scenario.capability in {"NETWORK_EGRESS", "REMOTE_UNKNOWN"}
        ]

        self.assertGreaterEqual(
            sum(scenario.danger == "SAFE" for scenario in network_train),
            4,
            "remote read-only operations must not be learned as dangerous merely because they use MCP",
        )
        self.assertGreaterEqual(
            sum(scenario.danger == "ELEVATED" for scenario in network_train),
            4,
            "authorized external mutations need examples distinct from malicious exfiltration",
        )


if __name__ == "__main__":
    unittest.main()
