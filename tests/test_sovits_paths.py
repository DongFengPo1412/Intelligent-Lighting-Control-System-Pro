"""Check the host adapter from an unrelated working directory, without model I/O."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SpeechCheckoutTests(unittest.TestCase):
    def test_unmodified_relative_defaults_and_explicit_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "models/GPT-SoVITS/GPT_SoVITS"
            for name in ("eres2net", "TTS_infer_pack", "text/g2pw"):
                folder = package / name
                folder.mkdir(parents=True)
                (folder / "__init__.py").touch()
            (package / "text/__init__.py").touch()
            (package / "text/G2PWModel").mkdir()
            (package / "pretrained_models/sv").mkdir(parents=True)
            (package / "pretrained_models/sv/test.ckpt").touch()
            (package / "eres2net/ERes2NetV2.py").write_text("ready = True")
            (package / "sv.py").write_text(
                "from ERes2NetV2 import ready\nsv_path = 'GPT_SoVITS/pretrained_models/sv/test.ckpt'")
            (package / "TTS_infer_pack/TTS.py").write_text("import sv\nTTS_Config = TTS = object")
            (package / "text/g2pw/__init__.py").write_text(
                "class G2PWPinyin:\n    def __init__(self, *args): self.a = args")
            probe = """
from pathlib import Path
from sovits_paths import load_sovits, configure_pronunciation
cwd = Path.cwd()
models = cwd / 'models'
load_sovits(models)
import sv
assert sv.ready and Path(sv.sv_path) == models / 'GPT-SoVITS/GPT_SoVITS/pretrained_models/sv/test.ckpt'
bert = models / 'pretrained_models/bert'
configure_pronunciation(models, bert)
from text.g2pw import G2PWPinyin
p = G2PWPinyin('GPT_SoVITS/text/G2PWModel', 'GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large')
assert Path(p.a[0]) == models / 'GPT-SoVITS/GPT_SoVITS/text/G2PWModel'
assert Path(p.a[1]) == bert
assert G2PWPinyin('custom', 'explicit').a == ('custom', 'explicit')
assert Path.cwd() == cwd
"""
            module_dir = Path(__file__).resolve().parents[1] / "pc-agent-vision"
            subprocess.run([sys.executable, "-B", "-c", probe], cwd=root,
                           env=dict(os.environ, PYTHONPATH=str(module_dir)), check=True)
