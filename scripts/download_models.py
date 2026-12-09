"""Download the voice models into models/ (about 680 MB). Safe to run again."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import load_settings  # noqa: E402


def main() -> None:
    s = load_settings()
    models = s.paths.models

    import openwakeword.utils as owu
    oww = models / "openwakeword"
    oww.mkdir(parents=True, exist_ok=True)
    owu.download_models(["hey_jarvis"], target_directory=str(oww))
    print("wake word:", oww)

    from huggingface_hub import hf_hub_download
    piper = models / "piper"
    for suffix in ("", ".json"):
        hf_hub_download("rhasspy/piper-voices", s.voice.tts_voice + suffix, local_dir=str(piper))
    print("voice:", piper / s.voice.tts_voice)

    from faster_whisper import WhisperModel
    WhisperModel(s.voice.whisper_model, device="cpu", compute_type="int8", download_root=str(models / "whisper"))
    print("speech recognition:", s.voice.whisper_model)


if __name__ == "__main__":
    main()
