"""`open "Name"` resolution on Windows: names only, no launch in these tests."""
from pathlib import Path

from freefall.act import open_win


def _fake(monkeypatch, shortcuts=(), apps=(), exes=()):
    monkeypatch.setattr(open_win, "_start_menu_shortcuts", lambda: [(s.lower(), Path(f"C:/sm/{s}.lnk")) for s in shortcuts])
    monkeypatch.setattr(open_win, "_start_apps", lambda: [(a.lower(), f"{a}!App") for a in apps])
    monkeypatch.setattr(open_win.shutil, "which", lambda n: f"C:/bin/{n}" if n.removesuffix(".exe") in exes else None)


def test_known_folders_in_english_and_spanish(monkeypatch):
    _fake(monkeypatch)
    assert open_win.resolve("Downloads") == ("folder", str(Path.home() / "Downloads"))
    assert open_win.resolve("the Descargas folder") == ("folder", str(Path.home() / "Downloads"))


def test_shortcut_then_start_app_then_path(monkeypatch):
    _fake(monkeypatch, shortcuts=["Google Chrome"], apps=["Calculator", "Google Chrome"], exes=["mspaint"])
    assert open_win.resolve("Chrome")[0] == "shortcut"
    assert open_win.resolve("calculator") == ("appid", "Calculator!App")
    assert open_win.resolve("mspaint")[0] == "exe"


def test_ambiguous_or_unknown_names_are_refused(monkeypatch):
    _fake(monkeypatch, apps=["Visual Studio Code", "Visual Studio Installer"])
    assert open_win.resolve("visual") is None
    assert open_win.resolve("nothing like this") is None


def test_paths_urls_and_arguments_are_refused(monkeypatch):
    _fake(monkeypatch, exes=["cmd"])
    for name in ["C:\\Windows\\system32\\cmd.exe", "..\\cmd", "https://example.com", "cmd /c del", "%COMSPEC%", ""]:
        assert open_win.resolve(name) is None, name
