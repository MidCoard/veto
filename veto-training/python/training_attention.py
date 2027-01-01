"""Bound Qwen attention memory on Windows builds without Flash Attention."""
from contextlib import nullcontext
import sys

import torch
from torch.nn.attention import SDPBackend, sdpa_kernel


ATTENTION_NAME = "veto_efficient_sdpa"


def efficient_attention(module, query, key, value, attention_mask, dropout=0.0,
                        scaling=None, is_causal=None, **kwargs):
    # Native GQA selects math on builds without Flash. Explicit KV heads let the
    # efficient kernel avoid materializing the quadratic FP32 attention matrix.
    groups = query.shape[1] // key.shape[1]
    if groups > 1:
        key = key.repeat_interleave(groups, dim=1)
        value = value.repeat_interleave(groups, dim=1)
    if attention_mask is not None:
        attention_mask = attention_mask[..., :key.shape[-2]]
    if is_causal is None:
        is_causal = query.shape[2] > 1 and attention_mask is None
    # Fail visibly if CUDA cannot use the verified kernel; never silently return
    # to the high-memory math path. CPU execution is used for equivalence tests.
    backend = sdpa_kernel(SDPBackend.EFFICIENT_ATTENTION) if query.is_cuda else nullcontext()
    with backend:
        output = torch.nn.functional.scaled_dot_product_attention(
            query, key, value, attn_mask=attention_mask, dropout_p=dropout,
            scale=scaling, is_causal=is_causal)
    return output.transpose(1, 2).contiguous(), None


def configure_training_attention(model):
    if (sys.platform != "win32" or model.config.model_type != "qwen2"
            or not torch.cuda.is_available()
            or torch.backends.cuda.is_flash_attention_available()):
        return False
    from transformers import AttentionInterface
    from transformers.masking_utils import AttentionMaskInterface, sdpa_mask

    AttentionInterface.register(ATTENTION_NAME, efficient_attention)
    AttentionMaskInterface.register(ATTENTION_NAME, sdpa_mask)
    model.set_attn_implementation(ATTENTION_NAME)
    return True
