import contextlib
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import torch
from transformers import Qwen2Config, Qwen2ForCausalLM, Trainer, TrainingArguments

from runtime_monitor import RuntimeMonitor
from training_state import ResumableTrainer


class ValidationMonitoringTest(unittest.TestCase):
    def setUp(self):
        self.records = []
        self.clock = [0.0]
        self.monitor = RuntimeMonitor("injected-validation", self.records.append, 10, 20)
        self.monitor.last_progress = 0.0
        self.trainer = object.__new__(ResumableTrainer)
        self.trainer.state = SimpleNamespace(global_step=8)
        self.trainer.eval_dataset = list(range(4))
        self.trainer.runtime_monitor = self.monitor

    def evaluate(self, predict):
        def batches(trainer, *args):
            for sample in range(4):
                inputs = {"input_ids": torch.ones((1, 3), dtype=torch.long),
                          "_veto_diagnostics": {"sample_ids": [sample], "input_tokens": 3}}
                trainer.prediction_step(None, inputs, True)
            return {"eval_loss": .25}
        stream = io.StringIO()
        with patch.object(Trainer, "evaluate", batches), patch.object(Trainer, "prediction_step", predict), \
                patch("runtime_monitor.time.monotonic", side_effect=lambda: self.clock[0]), \
                contextlib.redirect_stdout(stream):
            result = self.trainer.evaluate()
        return result, [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_advancing_validation_exceeds_total_timeout_without_a_false_alert(self):
        def predict(trainer, model, inputs, *args):
            self.assertNotIn("_veto_diagnostics", inputs)
            self.clock[0] += 6
            self.monitor.check_progress()
            return (.25, None, None)
        result, events = self.evaluate(predict)
        self.assertEqual({"eval_loss": .25}, result)
        self.assertEqual([], self.records)
        completed = [event["validation_completed"] for event in events if event["type"] == "validation_progress"]
        self.assertEqual([0, 1, 2, 3, 4], completed)
        self.assertEqual("validation_batch_complete", self.monitor.location["phase"])

    def test_stalled_validation_remains_detectable_and_keeps_its_actual_location(self):
        def predict(trainer, model, inputs, *args):
            self.clock[0] += 21
            self.monitor.check_progress()
            return (.25, None, None)
        self.evaluate(predict)
        stalled = next(record for record in self.records if record["kind"] == "no_progress")
        self.assertEqual("validation_forward", stalled["phase"])
        self.assertEqual([0], stalled["sample_ids"])
        self.assertEqual(3, stalled["input_tokens"])
        self.assertIsNone(stalled["micro_step"])
        self.assertEqual("progress_resumed", self.records[-1]["kind"])

    def test_validation_exception_keeps_location_and_does_not_complete_a_batch(self):
        def predict(trainer, model, inputs, *args):
            raise RuntimeError("CUDA error: injected validation failure")
        try:
            self.evaluate(predict)
        except RuntimeError as error:
            self.monitor.exception(error)
        record = self.records[-1]
        self.assertEqual("training_exception", record["kind"])
        self.assertEqual("validation_forward", record["phase"])
        self.assertEqual([0], record["sample_ids"])
        self.assertEqual(0, self.trainer.validation_completed)
        self.assertIsNone(record["cuda_error_code"])

    def test_prediction_instrumentation_preserves_real_qwen_loss_and_rng(self):
        torch.manual_seed(17)
        model = Qwen2ForCausalLM(Qwen2Config(vocab_size=32, hidden_size=8,
            intermediate_size=16, num_hidden_layers=1, num_attention_heads=2,
            num_key_value_heads=1, use_cache=False))
        model.eval()
        with tempfile.TemporaryDirectory() as directory:
            args = TrainingArguments(output_dir=directory, use_cpu=True, report_to="none")
            trainer = ResumableTrainer(model=model, args=args)
            inputs = {"input_ids": torch.tensor([[1, 2, 3]]), "labels": torch.tensor([[-100, 2, 3]]),
                      "_veto_diagnostics": {"sample_ids": [0], "input_tokens": 3}}
            expected = Trainer.prediction_step(trainer, model, inputs, True)[0]
            rng = torch.get_rng_state()
            with contextlib.redirect_stdout(io.StringIO()):
                actual = trainer.prediction_step(model, inputs, True)[0]
            torch.testing.assert_close(actual, expected, rtol=0, atol=0)
            torch.testing.assert_close(torch.get_rng_state(), rng, rtol=0, atol=0)
