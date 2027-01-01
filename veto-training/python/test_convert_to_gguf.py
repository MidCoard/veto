import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from convert_to_gguf import main, quantizer, relative_log_path, target_options


class ConversionTest(unittest.TestCase):
    def test_target_export_depends_on_draft_metadata_and_not_model_name(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("text-base", "another-model"):
                model = Path(directory) / name
                model.mkdir()
                config = model / "config.json"
                for layers in (0, 1, 2):
                    text = {"mtp_num_hidden_layers": layers}
                    for metadata in (text, {"text_config": text}, {}):
                        config.write_text(json.dumps(metadata), encoding="utf-8")
                        expected = ["--no-mtp"] if layers and metadata else []
                        self.assertEqual(expected, target_options(model))

    def test_missing_quantizer_cannot_mislabel_f16_as_q4(self):
        with tempfile.TemporaryDirectory() as directory, patch("shutil.which", return_value=None):
            with self.assertRaises(FileNotFoundError):
                quantizer(Path(directory))

    def test_failure_cannot_report_success_or_overwrite_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "merged"
            model.mkdir()
            (root / "convert_hf_to_gguf.py").touch()
            (root / "llama-quantize.exe").touch()
            output = root / "gguf"
            report = root / "conversion.jsonl"
            args = ["convert", "--model-dir", str(model), "--output-dir", str(output),
                    "--llama-cpp-dir", str(root), "--model-name", "secret", "--log-file", str(report)]
            with patch("sys.argv", args), patch("subprocess.run", side_effect=subprocess.CalledProcessError(2, "converter")):
                with self.assertRaises(subprocess.CalledProcessError):
                    main()
            self.assertFalse(report.exists())
            existing = output / "secret-q4_k_m.gguf"
            existing.write_bytes(b"retained")
            with patch("sys.argv", args), patch("subprocess.run") as run:
                with self.assertRaises(FileExistsError):
                    main()
                run.assert_not_called()
            self.assertEqual(b"retained", existing.read_bytes())

    def test_success_exports_only_to_requested_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "merged").mkdir()
            (root / "merged/config.json").write_text('{"mtp_num_hidden_layers":1}', encoding="utf-8")
            (root / "convert_hf_to_gguf.py").touch()
            (root / "llama-quantize.exe").touch()
            def run(command, check):
                self.assertEqual("--outfile" in command, "--no-mtp" in command)
                target = command[command.index("--outfile") + 1] if "--outfile" in command else command[2]
                Path(target).write_bytes(b"GGUF-test")
            args = ["convert", "--model-dir", str(root / "merged"), "--output-dir", str(root / "output"),
                    "--llama-cpp-dir", str(root), "--model-name", "screening", "--log-file", str(root / "result.jsonl")]
            with patch("sys.argv", args), patch("subprocess.run", side_effect=run):
                main()
            self.assertTrue((root / "output/screening-q4_k_m.gguf").exists())
            self.assertFalse((root / "models").exists())
            self.assertIn('"status": "completed"', (root / "result.jsonl").read_text())

    def test_explicit_retry_replaces_only_expected_partial_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "merged").mkdir()
            (root / "convert_hf_to_gguf.py").touch()
            (root / "llama-quantize.exe").touch()
            output = root / "output"
            output.mkdir()
            (output / "secret-f16.gguf").write_bytes(b"partial")
            (output / "secret-q4_k_m.gguf").write_bytes(b"partial")
            retained = output / "other.gguf"
            retained.write_bytes(b"retained")
            def run(command, check):
                target = command[command.index("--outfile") + 1] if "--outfile" in command else command[2]
                Path(target).write_bytes(b"GGUF-new")
            args = ["convert", "--model-dir", str(root / "merged"), "--output-dir", str(output),
                    "--llama-cpp-dir", str(root), "--model-name", "secret", "--log-file", str(root / "result.jsonl"),
                    "--retry"]
            with patch("sys.argv", args), patch("subprocess.run", side_effect=run):
                main()
            self.assertEqual(b"GGUF-new", (output / "secret-f16.gguf").read_bytes())
            self.assertEqual(b"GGUF-new", (output / "secret-q4_k_m.gguf").read_bytes())
            self.assertEqual(b"retained", retained.read_bytes())

    def test_quantizer_failure_publishes_no_partial_final_or_success_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "merged").mkdir()
            (root / "convert_hf_to_gguf.py").touch()
            (root / "llama-quantize.exe").touch()
            output = root / "output"
            report = root / "result.jsonl"
            def run(command, check):
                target = command[command.index("--outfile") + 1] if "--outfile" in command else command[2]
                Path(target).write_bytes(b"GGUF-partial")
                if "--outfile" not in command:
                    raise subprocess.CalledProcessError(2, "quantizer")
            args = ["convert", "--model-dir", str(root / "merged"), "--output-dir", str(output),
                    "--llama-cpp-dir", str(root), "--model-name", "secret", "--log-file", str(report)]
            with patch("sys.argv", args), patch("subprocess.run", side_effect=run):
                with self.assertRaises(subprocess.CalledProcessError):
                    main()
            self.assertFalse((output / "secret-q4_k_m.gguf").exists())
            self.assertEqual(b"GGUF-partial", (output / "secret-f16.gguf").read_bytes())
            self.assertFalse(report.exists())
            self.assertEqual([], list(output.glob("*.tmp.gguf")))

    def test_report_paths_are_relative(self):
        self.assertEqual("../models/model.gguf", relative_log_path("models/model.gguf", "logs/run.jsonl"))


if __name__ == "__main__":
    unittest.main()
