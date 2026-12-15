"""`open "Name"` resolution on Windows: names only, no launch in these tests."""
import os
from pathlib import Path

from freefall.act import open_win


def _fake(monkeypatch, shortcuts=(), apps=(), exes=()):
    monkeypatch.setattr(open_win, "_start_menu_shortcuts", lambda: [(s.lower(), Path(f"C:/sm/{s}.lnk")) for s in shortcuts])
    monkeypatch.setattr(open_win, "_start_apps", lambda: [(a.lower(), f"{a}!App") for a in apps])
    monkeypatch.setattr(open_win.shutil, "which", lambda n, path=None: f"C:/bin/{n}" if n.removesuffix(".exe") in exes else None)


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


def test_an_exe_planted_in_the_working_directory_is_never_picked(monkeypatch, tmp_path):
    monkeypatch.setattr(open_win, "_start_menu_shortcuts", lambda: [])
    monkeypatch.setattr(open_win, "_start_apps", lambda: [])
    (tmp_path / "plantedtool.exe").write_bytes(b"MZ")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(tmp_path)]))
    assert open_win.resolve("plantedtool") is None


def test_open_does_not_run_after_the_kill_switch(monkeypatch):
    import asyncio
    from freefall.act.executor import Executor
    from freefall.clock import SessionClock
    from freefall.commands import Command
    from freefall.safety.killswitch import KillSwitch

    calls = []
    monkeypatch.setattr("freefall.act.executor.open_name", lambda name: calls.append(name))
    monkeypatch.setattr("freefall.act.executor.sys.platform", "win32")
    ks = KillSwitch()
    ks.trigger("test")
    ex = Executor(backend=None, clock=SessionClock(), killswitch=ks, live=True)
    cmd = Command(verb="open", args={"text": "Calculator"}, raw='open "Calculator"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error == "stopped by kill switch" and calls == []


def test_open_waits_for_the_new_window_before_returning(monkeypatch):
    import sys

    if sys.platform != "win32":
        return
    _fake(monkeypatch, apps=["Calculator"])
    launched, waited = [], []
    monkeypatch.setattr(open_win.subprocess, "Popen", lambda argv: launched.append(argv))
    monkeypatch.setattr(open_win, "_foreground", lambda: 111)
    monkeypatch.setattr(open_win, "_wait_new_foreground", lambda before: waited.append(before) or True)
    assert open_win.open_name("Calculator") is None
    assert launched == [["explorer.exe", "shell:AppsFolder\\Calculator!App"]]
    assert waited == [111]
