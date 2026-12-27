"""Host-side path adapter for the external GPT-SoVITS v2Pro checkout."""
import os
import sys
from pathlib import Path


def load_sovits(models):
    """Load the same modules from any launch directory, without changing cwd."""
    root = Path(models).resolve() / "GPT-SoVITS"
    package = root / "GPT_SoVITS"
    paths = (root, package, package / "eres2net")
    for path in paths:
        if not path.is_dir():
            raise FileNotFoundError(f"Missing GPT-SoVITS directory: {path}")
    for path in paths:
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))

    import sv
    if Path(sv.__file__).resolve() != (package / "sv.py").resolve():
        raise ImportError("Another GPT-SoVITS speaker module is already loaded")
    # Upstream loads the file lazily in SV.__init__ via this module global.
    if not os.path.isabs(sv.sv_path):
        sv.sv_path = str(root / sv.sv_path)
    if not Path(sv.sv_path).is_file():
        raise FileNotFoundError(f"Missing GPT-SoVITS speaker weights: {sv.sv_path}")
    from TTS_infer_pack.TTS import TTS_Config, TTS
    return TTS_Config, TTS


def configure_pronunciation(models, bert_path):
    """Resolve the defaults passed by the lazily imported text.chinese2."""
    import text.g2pw as g2pw

    if getattr(g2pw.G2PWPinyin, "_kurisu_paths", False):
        return
    root = Path(models).resolve() / "GPT-SoVITS"
    default_dir = Path("GPT_SoVITS/text/G2PWModel")
    default_bert = Path("GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large")

    class LocalPinyin(g2pw.G2PWPinyin):
        _kurisu_paths = True

        def __init__(self, model_dir="G2PWModel/", model_source=None, *args, **kwargs):
            if Path(model_dir) == default_dir:
                model_dir = str(root / default_dir)
                if not Path(model_dir).is_dir():
                    raise FileNotFoundError(f"Missing G2PW directory: {model_dir}")
            if model_source and Path(model_source) == default_bert:
                model_source = str(bert_path)
            super().__init__(model_dir, model_source, *args, **kwargs)

    g2pw.G2PWPinyin = LocalPinyin
