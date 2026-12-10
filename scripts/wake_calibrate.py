"""Wake word calibration: for 60 seconds, prints the highest wake score of everything you say, and what
JARVIS would do with it under the current settings.

    .venv\\Scripts\\python.exe scripts\\wake_calibrate.py [seconds]

Say "Jarvis.", "Jarvis, open notepad", "Hey Jarvis" a few times each, and some normal sentences that are
NOT for JARVIS. Then send the summary at the end to Claude (or tune wake_threshold / wake_confirm in
config/local_settings.toml yourself). Close the floating JARVIS first: both would use the microphone.
"""

import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import load_settings  # noqa: E402
from voice.voice_loop import _JARVIS  # noqa: E402

RATE, CHUNK = 16000, 1280            # 80 ms, what the wake model takes
SPEECH = 0.5                         # Silero probability that counts as talking
QUIET_CHUNKS = 8                     # 0.64 s of quiet ends a phrase


def verdict(peak: float, cfg, stt, audio: np.ndarray) -> tuple[str, str]:
    if peak >= cfg.wake_threshold:
        return "WAKES", ""
    if cfg.wake_confirm and peak >= cfg.wake_confirm:
        text = stt.transcribe(audio).text
        return ("WAKES (Whisper heard Jarvis)" if _JARVIS.search(text.lower()) else "ignored (Whisper)"), text
    return "ignored", ""


def main() -> None:
    import sounddevice as sd
    from voice.speech_to_text import SpeechToText
    from voice.wake_word import VoiceActivity, WakeWord

    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    s = load_settings()
    vs, models = s.voice, s.paths.models
    print("Loading the models...", flush=True)
    wake = WakeWord(models / "openwakeword", vs.wake_model)
    vad = VoiceActivity(models / "openwakeword")
    stt = SpeechToText(vs.whisper_model, models / "whisper", language=vs.whisper_language,
                       threads=vs.whisper_threads, beam_size=vs.whisper_beam_size)
    stt.load()
    print(f"Settings now: wake_threshold={vs.wake_threshold}, wake_confirm={vs.wake_confirm}, "
          f"microphone={vs.input_device or 'Windows default'}")
    print(f'\nListening for {seconds:.0f} s. Say "Jarvis.", "Jarvis, open notepad", "Hey Jarvis", '
          "and some normal sentences.\n", flush=True)

    rows: list[tuple[float, str, str]] = []
    phrase: list[np.ndarray] = []
    peak, quiet = 0.0, 0
    end = time.monotonic() + seconds
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=CHUNK, device=vs.input_device) as mic:
        while time.monotonic() < end:
            chunk = mic.read(CHUNK)[0][:, 0].copy()
            score = wake.score(chunk)
            talking = vad.prob(chunk) >= SPEECH
            if talking or phrase:
                phrase.append(chunk)
                peak = max(peak, score)
                quiet = 0 if talking else quiet + 1
            if phrase and quiet >= QUIET_CHUNKS:
                audio = np.concatenate(phrase)
                what, heard = verdict(peak, vs, stt, audio)
                said = heard or stt.transcribe(audio).text
                rows.append((peak, what, said))
                print(f"  peak {peak:4.2f}  {what:30s} '{said.strip()}'", flush=True)
                phrase, peak, quiet = [], 0.0, 0
                wake.reset()
                vad.reset()
            left = end - time.monotonic()
            if left > 1 and int(left) % 15 == 0 and 0.0 < left - int(left) < 0.08:
                print(f"    ({int(left)} s left)", flush=True)

    print("\nSummary (copy this to Claude):")
    print(f"  threshold={vs.wake_threshold} confirm={vs.wake_confirm}")
    for peak, what, said in rows:
        print(f"  {peak:4.2f} | {what} | {said.strip()[:60]}")
    if not rows:
        print("  nothing was heard: check the microphone (Windows sound settings, or the tray's Microphone menu)")


if __name__ == "__main__":
    main()
