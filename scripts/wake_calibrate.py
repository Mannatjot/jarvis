"""Wake word check: for 60 seconds, shows for everything you say whether it would wake JARVIS, with both
wake engines side by side.

    .venv\\Scripts\\python.exe scripts\\wake_calibrate.py [seconds]

Say "Jarvis.", "Jarvis, open notepad", "Hey Jarvis" a few times each, and some normal sentences that are
NOT for JARVIS. Then send the summary at the end to Claude. Quit the floating JARVIS first (tray > Quit):
both would use the microphone.

  whisper        (the default, wake_engine = "whisper"): wakes when Whisper hears a sentence START with "Jarvis"
  openwakeword   the hey_jarvis model's peak score (wakes at wake_threshold; Whisper double-checks from wake_confirm)
"""

import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import load_settings  # noqa: E402
from voice.voice_loop import _JARVIS  # noqa: E402
from voice.wake_whisper import starts_with_jarvis  # noqa: E402

RATE, CHUNK = 16000, 1280            # 80 ms, what the wake models take
SPEECH = 0.5                         # Silero probability that counts as talking
QUIET_CHUNKS = 8                     # 0.64 s of quiet ends a phrase
PRE_ROLL = 4


def oww_verdict(peak: float, cfg, stt, audio: np.ndarray) -> str:
    if peak >= cfg.wake_threshold:
        return "wakes"
    if cfg.wake_confirm and peak >= cfg.wake_confirm:
        return "wakes (Whisper)" if _JARVIS.search(stt.transcribe(audio).text.lower()) else "ignored (Whisper)"
    return "ignored"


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
    gate = SpeechToText(vs.wake_whisper_model, models / "whisper", language=vs.whisper_language,
                        threads=vs.wake_whisper_threads, beam_size=1, quiet=True)
    stt = SpeechToText(vs.whisper_model, models / "whisper", language=vs.whisper_language,
                       threads=vs.whisper_threads, beam_size=vs.whisper_beam_size)
    gate.load()
    stt.load()
    window = int(vs.wake_window / 0.08) + PRE_ROLL
    print(f"Settings now: wake_engine={vs.wake_engine}, wake_window={vs.wake_window} s, "
          f"microphone={vs.input_device or 'Windows default'}")
    print(f'\nListening for {seconds:.0f} s. Say "Jarvis.", "Jarvis, open notepad", "Hey Jarvis", '
          "and some normal sentences.\n", flush=True)

    rows: list[tuple[str, float, str, str, float]] = []
    phrase: list[np.ndarray] = []
    pre: list[np.ndarray] = []
    peak, quiet = 0.0, 0
    end = time.monotonic() + seconds
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=CHUNK, device=vs.input_device) as mic:
        while time.monotonic() < end:
            chunk = mic.read(CHUNK)[0][:, 0].copy()
            score = wake.score(chunk)
            talking = vad.prob(chunk) >= SPEECH
            if talking and not phrase:
                phrase = pre[-PRE_ROLL:]
            if talking or phrase:
                phrase.append(chunk)
                peak = max(peak, score)
                quiet = 0 if talking else quiet + 1
            else:
                pre = (pre + [chunk])[-PRE_ROLL:]
            if phrase and quiet >= QUIET_CHUNKS:
                audio = np.concatenate(phrase)
                opening = gate.transcribe(np.concatenate(phrase[:window])).text.strip()
                said = stt.transcribe(audio).text.strip()
                ww = "WAKES" if starts_with_jarvis(opening) else "ignored"
                level = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
                rows.append((ww, peak, oww_verdict(peak, vs, stt, audio), said, level))
                print(f"  whisper: {ww:7s} | openwakeword: {peak:4.2f} {rows[-1][2]:17s} | level {level:5.0f} | "
                      f"'{said}'", flush=True)
                phrase, pre, peak, quiet = [], [], 0.0, 0
                wake.reset()
                vad.reset()
            left = end - time.monotonic()
            if left > 1 and int(left) % 15 == 0 and 0.0 < left - int(left) < 0.08:
                print(f"    ({int(left)} s left)", flush=True)

    print("\nSummary (copy this to Claude):")
    print(f"  engine={vs.wake_engine} window={vs.wake_window} threshold={vs.wake_threshold} confirm={vs.wake_confirm}")
    for ww, peak, ow, said, level in rows:
        print(f"  whisper {ww:7s} | oww {peak:4.2f} {ow:17s} | level {level:5.0f} | {said[:60]}")
    if not rows:
        print("  nothing was heard: check the microphone (Windows sound settings, or the tray's Microphone menu)")


if __name__ == "__main__":
    main()
