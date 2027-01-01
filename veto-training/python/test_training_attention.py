"""CPU numerical contracts; GPU kernel evidence is a separate approved diagnostic."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import torch

from training_attention import ATTENTION_NAME, configure_training_attention, efficient_attention


class TrainingAttentionTest(unittest.TestCase):
    def test_cuda_kernel_failure_propagates_without_math_retry(self):
        query = SimpleNamespace(shape=(1, 2, 8, 4), is_cuda=True)
        key = SimpleNamespace(shape=(1, 2, 8, 4))
        with patch("training_attention.sdpa_kernel") as backend, patch(
                "training_attention.torch.nn.functional.scaled_dot_product_attention",
                side_effect=RuntimeError("injected efficient kernel unavailable")) as attention:
            with self.assertRaisesRegex(RuntimeError, "efficient kernel unavailable"):
                efficient_attention(None, query, key, key, None)
        from torch.nn.attention import SDPBackend
        backend.assert_called_once_with(SDPBackend.EFFICIENT_ATTENTION)
        attention.assert_called_once()

    def test_grouped_attention_outputs_and_gradients_match_native_gqa(self):
        torch.manual_seed(42)
        for length, masked in ((7, False), (7, True), (1, False)):
            with self.subTest(length=length, masked=masked):
                inputs = [torch.randn(2, heads, length, 8, requires_grad=True)
                          for heads in (4, 2, 2)]
                mask = torch.ones(length, length, dtype=torch.bool).tril() if masked else None
                if mask is not None:
                    mask[:, -1] = False
                expected = torch.nn.functional.scaled_dot_product_attention(
                    *inputs, attn_mask=mask, is_causal=not masked and length > 1,
                    enable_gqa=True, scale=0.2)
                gradients = torch.autograd.grad(expected.square().sum(), inputs)
                actual, weights = efficient_attention(None, *inputs, mask, scaling=0.2)
                self.assertIsNone(weights)
                torch.testing.assert_close(actual.transpose(1, 2), expected)
                for actual_grad, expected_grad in zip(
                        torch.autograd.grad(actual.square().sum(), inputs), gradients):
                    torch.testing.assert_close(actual_grad, expected_grad)

    def test_qwen_loss_and_parameter_gradients_preserve_padding_masks(self):
        from transformers import Qwen2Config, Qwen2ForCausalLM

        torch.manual_seed(7)
        model = Qwen2ForCausalLM(Qwen2Config(
            vocab_size=32, hidden_size=16, intermediate_size=24, num_hidden_layers=1,
            num_attention_heads=4, num_key_value_heads=2, attention_dropout=0,
            use_cache=False, pad_token_id=0))
        batch = dict(input_ids=torch.tensor([[1, 2, 3, 4], [5, 6, 0, 0]]),
                     attention_mask=torch.tensor([[1, 1, 1, 1], [1, 1, 0, 0]]),
                     labels=torch.tensor([[-100, 2, 3, 4], [-100, 6, -100, -100]]))
        expected = model(**batch)
        expected.loss.backward()
        gradients = {name: parameter.grad.clone() for name, parameter in model.named_parameters()
                     if parameter.grad is not None}
        model.zero_grad(set_to_none=True)
        with patch("training_attention.sys.platform", "win32"), patch(
                "training_attention.torch.cuda.is_available", return_value=True), patch(
                "training_attention.torch.backends.cuda.is_flash_attention_available", return_value=False):
            self.assertTrue(configure_training_attention(model))
        self.assertEqual(ATTENTION_NAME, model.config._attn_implementation)
        actual = model(**batch)
        torch.testing.assert_close(actual.loss, expected.loss)
        torch.testing.assert_close(actual.logits, expected.logits)
        actual.loss.backward()
        for name, parameter in model.named_parameters():
            if name in gradients:
                torch.testing.assert_close(parameter.grad, gradients[name], atol=1e-6, rtol=1e-5)

    def test_other_platforms_models_and_flash_builds_keep_standard_attention(self):
        for platform, model_type, cuda, flash in (
                ("linux", "qwen2", True, False), ("win32", "other", True, False),
                ("win32", "qwen2", False, False), ("win32", "qwen2", True, True)):
            model = SimpleNamespace(config=SimpleNamespace(model_type=model_type),
                                    set_attn_implementation=Mock())
            with patch("training_attention.sys.platform", platform), patch(
                    "training_attention.torch.cuda.is_available", return_value=cuda), patch(
                    "training_attention.torch.backends.cuda.is_flash_attention_available", return_value=flash):
                self.assertFalse(configure_training_attention(model))
            model.set_attn_implementation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
