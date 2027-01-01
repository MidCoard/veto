import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from model_loading import load_pretrained_model


class ModelLoadingTest(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace()
        self.model = SimpleNamespace(config=SimpleNamespace())
        self.factory = Mock()
        self.factory.from_pretrained.return_value = self.model
        self.auto = Mock()
        self.load = Mock(return_value={"weight": object()})
        self.cached = Mock(side_effect=lambda source, name, **kwargs: "weights" if name == "model.safetensors" else None)
        self.shards = Mock(return_value=(["first", "second"], {}))
        transformers = ModuleType("transformers")
        transformers.AutoConfig = Mock()
        transformers.AutoConfig.from_pretrained.return_value = self.config
        transformers.AutoModelForCausalLM = self.auto
        transformers.GenerationConfig = Mock()
        transformers.MODEL_FOR_CAUSAL_LM_MAPPING = {type(self.config): self.factory}
        utils = ModuleType("transformers.utils")
        utils.SAFE_WEIGHTS_NAME = "model.safetensors"
        utils.SAFE_WEIGHTS_INDEX_NAME = "model.safetensors.index.json"
        hub = ModuleType("transformers.utils.hub")
        hub.cached_file = self.cached
        hub.get_checkpoint_shard_files = self.shards
        safe = ModuleType("safetensors.torch")
        safe.load_file = self.load
        self.modules = patch.dict(sys.modules, {"transformers": transformers, "transformers.utils": utils,
                                               "transformers.utils.hub": hub, "safetensors.torch": safe})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_windows_uses_pread_and_owned_state_preserving_options(self):
        observed = {}
        def construct(source, **kwargs):
            observed.update(kwargs)
            self.assertIsNone(source)
            self.assertIn("weight", kwargs["state_dict"])
            return self.model
        self.factory.from_pretrained.side_effect = construct
        with patch("model_loading.sys.platform", "win32"):
            result = load_pretrained_model("source", token="test-token", device_map="auto")
        self.assertIs(result, self.model)
        self.load.assert_called_once_with("weights", device="cpu", backend="pread")
        self.assertEqual("auto", observed["device_map"])
        self.assertEqual({}, observed["state_dict"])
        self.assertEqual("source", result.config._name_or_path)
        self.assertEqual("source", result.name_or_path)

    def test_read_failure_propagates_without_mmap_fallback(self):
        self.load.side_effect = OSError("injected read failure")
        with patch("model_loading.sys.platform", "win32"), self.assertRaisesRegex(OSError, "injected"):
            load_pretrained_model("source")
        self.factory.from_pretrained.assert_not_called()
        self.assertEqual(1, self.load.call_count)

    def test_sharded_weights_are_loaded_once_and_merged(self):
        self.cached.side_effect = lambda source, name, **kwargs: "index" if name.endswith("index.json") else None
        self.load.side_effect = [{"first": object()}, {"second": object()}]
        def construct(source, **kwargs):
            self.assertEqual({"first", "second"}, set(kwargs["state_dict"]))
            return self.model
        self.factory.from_pretrained.side_effect = construct
        with patch("model_loading.sys.platform", "win32"):
            load_pretrained_model("source")
        self.assertEqual(2, self.load.call_count)

    def test_generation_settings_are_preserved(self):
        transformers = sys.modules["transformers"]
        generation = object()
        transformers.GenerationConfig.from_pretrained.return_value = generation
        self.cached.side_effect = lambda source, name, **kwargs: name if name in ("model.safetensors", "generation_config.json") else None
        with patch("model_loading.sys.platform", "win32"):
            load_pretrained_model("source", token="test-token")
        self.assertIs(generation, self.factory.from_pretrained.call_args.kwargs["generation_config"])

    def test_construction_failure_cleans_state_without_retry(self):
        observed = {}
        def construct(source, **kwargs):
            observed.update(kwargs)
            raise RuntimeError("injected model construction failure")
        self.factory.from_pretrained.side_effect = construct
        with patch("model_loading.sys.platform", "win32"), self.assertRaisesRegex(RuntimeError, "injected"):
            load_pretrained_model("source")
        self.assertEqual({}, observed["state_dict"])
        self.assertEqual(1, self.factory.from_pretrained.call_count)

    def test_other_platforms_retain_standard_loader_contract(self):
        with patch("model_loading.sys.platform", "linux"):
            load_pretrained_model("source", token="token", device_map="cpu")
        self.auto.from_pretrained.assert_called_once_with("source", token="token", trust_remote_code=False, device_map="cpu")
        self.load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
