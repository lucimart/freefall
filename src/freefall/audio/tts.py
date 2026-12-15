"""Spoken replies, on this machine, no key and no network.

  piper            neural voices (piper-tts), picked by the reply's language from
                   the voices in the voices folder (es_*, en_*, ...)
  piper:<voice>    always this voice, e.g. piper:es_ES-davefx-medium
                   <voice>#<speaker> picks a speaker of a multi-speaker voice
                   (es_ES-sharvard-medium#F); <voice>@<semitones> shifts pitch
                   and timbre together (@-3 is lower and fuller, @+2 higher).
                   FREEFALL_TTS_VOICE_ES / _EN take the same syntax.
  sapi             the Windows voices (System.Speech), no download
  off              silent

Speech runs on its own thread; stop() cuts it off at once (push to talk,
Esc twice). Replies are queued, so lines are never spoken over each other.
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

SPANISH_HINTS = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|las|de|que|y|en|un|una|para|con|por|está|he|ya|no)\b", re.I)
ENGLISH_HINTS = re.compile(r"\b(the|and|is|are|to|of|in|it|you|i|have|done|opened|for|with|this)\b", re.I)


def guess_language(text: str) -> str:
    """'es' or 'en' from a short reply; Spanish wins ties (the tray's user speaks Spanish)."""
    es = len(SPANISH_HINTS.findall(text))
    en = len(ENGLISH_HINTS.findall(text))
    return "en" if en > es else "es"


def voices_dir() -> Path:
    base = os.environ.get("FREEFALL_VOICES_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA") or str(Path.home()), "Freefall", "voices")
    return Path(base)


def parse_voice(spec: str) -> tuple[str, str | None, float]:
    """'es_ES-sharvard-medium#F@-2.5' -> ('es_ES-sharvard-medium', 'F', -2.5)."""
    pitch = 0.0
    if "@" in spec:
        spec, _, p = spec.rpartition("@")
        try:
            pitch = max(-12.0, min(12.0, float(p)))
        except ValueError:
            pitch = 0.0  # a typo in an env var must not silence the speaker
    name, _, speaker = spec.partition("#")
    return name, speaker or None, pitch


def shift_pitch(audio, semitones: float):
    """Resample audio that was rendered `ratio` times faster so its length comes
    back to normal: pitch and formants move together by `semitones`."""
    import numpy as np

    if not semitones:
        return audio
    ratio = 2 ** (semitones / 12)
    n = int(round(len(audio) / ratio))
    x = np.linspace(0, len(audio) - 1, n)
    return np.interp(x, np.arange(len(audio)), audio.astype(np.float32)).astype(np.int16)


def _piper():
    try:
        import piper_tts as piper  # piper-tts >= 1.9 renamed the module
    except ImportError:
        import piper
    return piper


def clean_for_speech(text: str) -> str:
    text = re.sub(r"[`*_#>]+", "", text)
    text = text.replace("×", " por ") if guess_language(text) == "es" else text.replace("×", " times ")
    return re.sub(r"\s+", " ", text).strip()


class _Worker:
    """Queue + thread shared by the backends: one reply at a time, stoppable."""

    def __init__(self):
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._pending = 0
        self._lock = threading.Lock()
        self._generation = 0
        self._thread = threading.Thread(target=self._loop, name="freefall-tts", daemon=True)
        self._thread.start()

    def say(self, text: str) -> None:
        text = clean_for_speech(text)
        if text:
            with self._lock:
                self._pending += 1
                self._idle.clear()
            self._q.put((self._generation, text))

    def drain(self, timeout: float = 30.0) -> bool:
        """Wait until everything queued has been spoken (or stopped)."""
        return self._idle.wait(timeout)

    def stop(self) -> None:
        self._generation += 1  # queued lines from before the stop are dropped
        self._stop.set()

    def close(self) -> None:
        self.stop()
        self._q.put(None)

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            generation, text = item
            try:
                if generation == self._generation:
                    self._stop.clear()
                    self._speak(text, self._stop)
            except Exception as exc:  # speech must never take the agent down
                print(f"tts: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            finally:
                with self._lock:
                    self._pending -= 1
                    if self._pending <= 0:
                        self._pending = 0
                        self._idle.set()

    def _speak(self, text: str, stop: threading.Event) -> None:
        raise NotImplementedError


class PiperSpeaker(_Worker):
    def __init__(self, voice: str | None = None, folder: Path | None = None):
        _piper()  # fail early when the extra is missing

        self.folder = folder or voices_dir()
        self.fixed = voice
        self._voices: dict[str, object] = {}
        available = sorted(p.stem for p in self.folder.glob("*.onnx"))
        if voice and parse_voice(voice)[0] not in available:
            raise RuntimeError(f"piper voice {voice} not found in {self.folder}")
        if not available:
            raise RuntimeError(f"no piper voices in {self.folder} (python -m piper.download_voices es_ES-davefx-medium)")
        self.available = available
        self.name = f"piper:{voice or 'auto'}"
        super().__init__()

    def voice_for(self, text: str) -> str:
        if self.fixed:
            return self.fixed
        lang = guess_language(text)
        preferred = os.environ.get(f"FREEFALL_TTS_VOICE_{lang.upper()}")
        if preferred and parse_voice(preferred)[0] in self.available:
            return preferred
        for name in self.available:
            if name.startswith(lang + "_"):
                return name
        return self.available[0]

    def _load(self, spec: str):
        name = parse_voice(spec)[0]
        if name not in self._voices:
            self._voices[name] = _piper().PiperVoice.load(str(self.folder / f"{name}.onnx"))
        return self._voices[name]

    def warm_up(self) -> None:
        for lang in ("es", "en"):
            self._load(self.voice_for("hola que tal" if lang == "es" else "hello there it is done"))

    def render(self, text: str, spec: str | None = None):
        """(sample_rate, int16 chunks) for `text`, one chunk per sentence, lazily."""
        import numpy as np

        spec = spec or self.voice_for(text)
        voice = self._load(spec)
        _, speaker, pitch = parse_voice(spec)
        speaker_id = None
        if speaker is not None:
            ids = getattr(voice.config, "speaker_id_map", None) or {}
            speaker_id = ids.get(speaker, int(speaker) if speaker.isdigit() else None)
        # Render `ratio` times faster, then stretch back (shift_pitch): same pace, new pitch.
        ratio = 2 ** (pitch / 12)
        base = getattr(voice.config, "length_scale", None) or 1.0
        syn = _piper().SynthesisConfig(speaker_id=speaker_id, length_scale=base * ratio if pitch else None)
        for chunk in voice.synthesize(text, syn_config=syn):
            yield chunk.sample_rate, shift_pitch(np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16), pitch)

    def _speak(self, text: str, stop: threading.Event) -> None:
        import sounddevice as sd

        stream = None
        try:
            for rate, audio in self.render(text):  # the first sentence plays while the rest render
                if stop.is_set():
                    return
                if stream is None:
                    stream = sd.OutputStream(samplerate=rate, channels=1, dtype="int16")
                    stream.start()
                block = rate // 20  # 50 ms blocks so stop() is heard at once
                for i in range(0, len(audio), block):
                    if stop.is_set():
                        return
                    stream.write(audio[i:i + block])
        finally:
            if stream is not None:
                if stop.is_set():
                    stream.abort()
                else:
                    stream.stop()
                stream.close()


class SapiSpeaker(_Worker):
    """Windows voices through PowerShell's System.Speech, one process per reply."""

    name = "sapi"

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        super().__init__()

    def stop(self) -> None:
        super().stop()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def _speak(self, text: str, stop: threading.Event) -> None:
        culture = "es-ES" if guess_language(text) == "es" else "en-US"
        script = (
            "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -eq '{culture}' }} | "
            "Select-Object -First 1; if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
            "$s.Speak([Console]::In.ReadToEnd())"
        )
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._proc.communicate(text.encode("utf-8"))  # the text goes over stdin, never into the command line


class SilentSpeaker:
    name = "off"

    def say(self, text: str) -> None:
        pass

    def drain(self, timeout: float = 30.0) -> bool:
        return True

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


def make_speaker(spec: str | None):
    """Build a speaker; falls back to SAPI, then silence, and never raises."""
    spec = (spec or "piper").strip()
    vendor, _, voice = spec.partition(":")
    if vendor == "off":
        return SilentSpeaker()
    if vendor == "piper":
        try:
            return PiperSpeaker(voice or None)
        except Exception as exc:
            print(f"tts: piper unavailable ({exc}); using the Windows voices", file=sys.stderr, flush=True)
            vendor = "sapi"
    if vendor == "sapi" and sys.platform == "win32":
        return SapiSpeaker()
    return SilentSpeaker()
