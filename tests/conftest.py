import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Local test FFmpeg: SCRIPTCUT_TEST_FFMPEG_DIR, else whatever is on PATH.
_ff = os.environ.get("SCRIPTCUT_TEST_FFMPEG_DIR")
if _ff and Path(_ff).is_dir():
    os.environ["PATH"] = _ff + os.pathsep + os.environ.get("PATH", "")

# Never touch the real Documents / LocalAppData folders from tests.
import tempfile as _tempfile

_TEST_HOME = Path(_tempfile.mkdtemp(prefix="scriptcut-tests-"))
for _name in ("projects", "media", "exports", "temp", "tools", "models", "runtime", "extensions"):
    os.environ.setdefault(f"SCRIPTCUT_{_name.upper()}_DIR", str(_TEST_HOME / _name))
    Path(os.environ[f"SCRIPTCUT_{_name.upper()}_DIR"]).mkdir(parents=True, exist_ok=True)

# Whisper model for transcription tests: SCRIPTCUT_MODEL, else a local Hugging Face cache copy if present.
if not os.environ.get("SCRIPTCUT_MODEL"):
    _hf = Path.home() / ".cache" / "huggingface" / "hub" / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo" / "snapshots"
    for _snap in sorted(_hf.glob("*/model.bin")) if _hf.is_dir() else []:
        os.environ["SCRIPTCUT_MODEL"] = str(_snap.parent)
        break
