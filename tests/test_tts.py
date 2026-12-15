"""Spoken replies: language pick, queueing and stop. No audio device needed."""
import threading
import time

from freefall.audio import tts
from freefall.audio.tts import (
    SilentSpeaker,
    _Worker,
    clean_for_speech,
    guess_language,
    make_speaker,
    parse_voice,
    shift_pitch,
)


def test_parse_voice():
    assert parse_voice("es_AR-daniela-high") == ("es_AR-daniela-high", None, 0.0)
    assert parse_voice("es_AR-daniela-high@-3") == ("es_AR-daniela-high", None, -3.0)
    assert parse_voice("es_ES-sharvard-medium#F@+2.5") == ("es_ES-sharvard-medium", "F", 2.5)
    assert parse_voice("x@oops") == ("x", None, 0.0)
    assert parse_voice("x@-40") == ("x", None, -12.0)


def test_shift_pitch_restores_length():
    import numpy as np

    audio = (np.sin(np.arange(8000) / 5) * 10000).astype(np.int16)
    assert shift_pitch(audio, 0) is audio
    lower = shift_pitch(audio, -3)  # rendered faster by 2**(-3/12), stretched back
    assert lower.dtype == np.int16
    assert len(lower) == round(len(audio) / 2 ** (-3 / 12))


def test_language_is_guessed_from_the_reply():
    assert guess_language("He abierto la calculadora: 12 × 7 = 84") == "es"
    assert guess_language("I opened the calculator and it is done") == "en"
    assert guess_language("OK") == "es"  # ties go to Spanish


def test_markdown_and_symbols_are_cleaned_for_speech():
    assert clean_for_speech("**Hecho**: 12 × 7 son 84") == "Hecho: 12 por 7 son 84"
    assert clean_for_speech("`done` with the 3 × 4 grid") == "done with the 3 times 4 grid"


class FakeWorker(_Worker):
    def __init__(self):
        self.spoken, self.started = [], threading.Event()
        super().__init__()

    def _speak(self, text, stop):
        self.started.set()
        for _ in range(50):  # a long reply, checking stop like the real backends
            if stop.is_set():
                self.spoken.append(f"{text} (cut)")
                return
            time.sleep(0.01)
        self.spoken.append(text)


def test_replies_queue_in_order_and_drain_waits_for_them():
    w = FakeWorker()
    w.say("uno")
    w.say("dos")
    assert w.drain(5)
    assert w.spoken == ["uno", "dos"]
    w.close()


def test_stop_cuts_the_current_reply_and_drops_the_queue():
    w = FakeWorker()
    w.say("primera")
    w.say("segunda")
    assert w.started.wait(2)
    w.stop()
    assert w.drain(5)
    assert w.spoken == ["primera (cut)"]
    w.say("tercera")  # speaking again after a stop works
    assert w.drain(5) and w.spoken[-1] == "tercera"
    w.close()


def test_off_and_missing_voices_never_raise(monkeypatch, tmp_path):
    assert isinstance(make_speaker("off"), SilentSpeaker)
    monkeypatch.setenv("FREEFALL_VOICES_DIR", str(tmp_path))  # no voices here
    monkeypatch.setattr(tts.sys, "platform", "linux")  # and no SAPI fallback
    assert isinstance(make_speaker("piper"), SilentSpeaker)


def test_piper_picks_a_voice_by_language(monkeypatch, tmp_path):
    for name in ("en_US-amy-medium", "es_ES-davefx-medium", "es_ES-sharvard-medium"):
        (tmp_path / f"{name}.onnx").write_bytes(b"")
    monkeypatch.delenv("FREEFALL_TTS_VOICE_ES", raising=False)
    sp = tts.PiperSpeaker(folder=tmp_path)
    try:
        assert sp.voice_for("Hola, ya está") == "es_ES-davefx-medium"
        assert sp.voice_for("The file is open") == "en_US-amy-medium"
        monkeypatch.setenv("FREEFALL_TTS_VOICE_ES", "es_ES-sharvard-medium")
        assert sp.voice_for("Hola, ya está") == "es_ES-sharvard-medium"
    finally:
        sp.close()
