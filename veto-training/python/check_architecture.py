"""Check local causal-LM support in the training interpreter without loading weights."""
import json
import re
import sys
from pathlib import Path


def check(model):
    from transformers import AutoConfig, MODEL_FOR_CAUSAL_LM_MAPPING, __version__

    # Emit only identifiers, never exception text, local paths or model content.
    with (model / "config.json").open(encoding="utf-8") as stream:
        kind = json.load(stream).get("model_type")
    if isinstance(kind, str) and re.fullmatch(r"[\w.-]{1,80}", kind):
        print(f"architecture {kind} {__version__}", flush=True)
    try:
        config = AutoConfig.from_pretrained(model, local_files_only=True, trust_remote_code=False)
    except (ValueError, KeyError):
        return 3
    return 0 if type(config) in MODEL_FOR_CAUSAL_LM_MAPPING else 3


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1])))
