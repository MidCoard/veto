"""Load Windows weights without mmap-backed PyTorch storage slicing."""
import sys


def load_pretrained_model(source, *, token=None, **options):
    from transformers import (
        AutoConfig, AutoModelForCausalLM, GenerationConfig, MODEL_FOR_CAUSAL_LM_MAPPING,
    )

    if sys.platform != "win32":
        return AutoModelForCausalLM.from_pretrained(
            source, token=token, trust_remote_code=False, **options)

    from safetensors.torch import load_file
    from transformers.utils import SAFE_WEIGHTS_INDEX_NAME, SAFE_WEIGHTS_NAME
    from transformers.utils.hub import cached_file, get_checkpoint_shard_files

    config = AutoConfig.from_pretrained(source, token=token, trust_remote_code=False)
    try:
        model_class = MODEL_FOR_CAUSAL_LM_MAPPING[type(config)]
    except KeyError as error:
        raise ValueError("Training requires a built-in causal language model") from error

    generation_file = cached_file(source, "generation_config.json", token=token,
                                  _raise_exceptions_for_missing_entries=False)
    if generation_file is not None and "generation_config" not in options:
        options["generation_config"] = GenerationConfig.from_pretrained(source, token=token)

    index = cached_file(source, SAFE_WEIGHTS_INDEX_NAME, token=token,
                        _raise_exceptions_for_missing_entries=False)
    if index is not None:
        files, _ = get_checkpoint_shard_files(source, index, token=token)
    else:
        weight_file = cached_file(source, SAFE_WEIGHTS_NAME, token=token)
        if weight_file is None:
            raise ValueError("Training requires safetensors model weights")
        files = [weight_file]

    # Owned CPU tensors avoid the mmap storage slice that crashed in torch_cpu.dll.
    # Only model construction owns this temporary state; no second copy is saved.
    state = {}
    try:
        for path in files:
            shard = load_file(path, device="cpu", backend="pread")
            if state.keys() & shard.keys():
                raise ValueError("Duplicate tensor names in model shards")
            state.update(shard)
        model = model_class.from_pretrained(
            None, config=config, state_dict=state, **options)
        model.name_or_path = str(source)
        model.config._name_or_path = str(source)
        return model
    finally:
        state.clear()
