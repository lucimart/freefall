"""Hotwords for local speech recognition: running apps by their Start menu
names, plus the user's own list."""
import types

from freefall.audio import vocab
from freefall.audio.stt import WhisperLocal

APPS = ["google chrome", "stremio", "telegram desktop", "visual studio code", "python 3.12 (64-bit)",
        "windows powershell", "a very long application name that nobody says"]


def test_running_executables_map_to_the_names_people_say():
    names = vocab.app_names_for({"chrome", "stremio-shell-ng", "telegram", "code", "explorer", "python"}, APPS)
    assert names == ["Google Chrome", "Visual Studio Code", "Stremio", "Telegram Desktop"]


def test_the_users_list_comes_first_without_duplicates_or_odd_text():
    text = vocab.build("Vikunja, stremio , , ignore\nthis", ["Stremio", "Google Chrome"])
    assert text == "Vikunja, stremio, Google Chrome"


def test_the_list_stays_short():
    text = vocab.build("", [f"App{i:02d} Name" for i in range(60)])
    assert len(text) <= vocab.MAX_CHARS and text.count(",") < vocab.MAX_TERMS


def test_whisper_gets_the_hotwords_only_when_there_are_some(monkeypatch):
    seen = []

    class Model:
        def transcribe(self, audio, **kw):
            seen.append(kw)
            return [types.SimpleNamespace(text=" abre Stremio")], None

    stt = WhisperLocal("tiny")
    stt._model = Model()
    assert stt._transcribe(b"\x00\x00" * 1600, 16000) == "abre Stremio"
    assert "hotwords" not in seen[-1]
    stt.hotwords = "Stremio, Telegram Desktop"
    stt._transcribe(b"\x00\x00" * 1600, 16000)
    assert seen[-1]["hotwords"] == "Stremio, Telegram Desktop"


def test_the_tray_refreshes_hotwords_for_whisper(monkeypatch):
    from freefall.tray.app import TrayApp

    monkeypatch.setattr(vocab, "current", lambda: "Stremio")
    app = TrayApp("fake:demo", "local", "fake:x")
    app.stt = WhisperLocal("tiny")
    app._refresh_hotwords()
    assert app.stt.hotwords == "Stremio"
