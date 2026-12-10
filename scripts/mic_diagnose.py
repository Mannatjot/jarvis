"""Record a short clip and analyse it offline: loudness, wake word scores at a few
software gains, and what Whisper hears. The clip is saved to data/voice-test/."""

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import load_settings  # noqa: E402

SECONDS = 20


def main() -> None:
    import sounddevice as sd
    s = load_settings()
    out = s.paths.data / "voice-test"
    out.mkdir(parents=True, exist_ok=True)
    wav = out / "mic-recording.wav"

    print('In a moment, say "Hey Jarvis" 3 times, with a short pause between, at your normal voice.')
    for i in (3, 2, 1):
        print(f"  starting in {i}...", flush=True)
        time.sleep(1)
    print(f"RECORDING for {SECONDS} seconds - speak now", flush=True)
    audio = sd.rec(16000 * SECONDS, samplerate=16000, channels=1, dtype="int16",
                   device=s.voice.input_device)
    for left in range(SECONDS, 0, -1):
        print(f"\r  {left:2d}s left ", end="", flush=True)
        time.sleep(1)
    sd.wait()
    audio = audio[:, 0]
    print("\rDone recording. Analysing...      ", flush=True)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(audio.tobytes())

    chunks = audio[: len(audio) // 1280 * 1280].reshape(-1, 1280)
    rms = np.sqrt((chunks.astype(np.float32) ** 2).mean(axis=1))
    print(f"\nLoudness: peak {int(np.abs(audio).max())} of 32767, loudest 80 ms rms {rms.max():.0f}, "
          f"quiet-room rms {np.percentile(rms, 20):.0f}")

    from voice.wake_word import VoiceActivity, WakeWord
    vad = VoiceActivity(s.paths.models / "openwakeword")
    speech = [vad.prob(c) > 0.5 for c in chunks]
    print(f"Chunks with speech: {sum(speech)} of {len(chunks)}")

    for gain in (1, 2, 3, 4):
        ww = WakeWord(s.paths.models / "openwakeword", s.voice.wake_model)
        boosted = np.clip(chunks.astype(np.int32) * gain, -32768, 32767).astype(np.int16)
        scores = np.array([ww.score(c) for c in boosted])
        hits, last = [], -99
        for i, sc in enumerate(scores):                     # local peaks above 0.2, 1 s apart
            if sc > 0.2 and i - last > 12:
                hits.append((i * 0.08, scores[i:i + 12].max()))
                last = i
        txt = ", ".join(f"{t:.1f}s: {v:.2f}" for t, v in hits) or "none above 0.2"
        print(f"gain x{gain}: best {scores.max():.2f}  ({txt})")

    from voice.speech_to_text import SpeechToText
    stt = SpeechToText(s.voice.whisper_model, s.paths.models / "whisper", language=s.voice.whisper_language)
    print(f'Whisper heard: "{stt.transcribe(audio).text}"')
    print(f"\nSaved the clip to {wav}")


if __name__ == "__main__":
    main()
