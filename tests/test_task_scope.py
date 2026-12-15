"""A run's planner context only carries its own task and notes, and a tray
confirmation gives the foreground back to the window the agent was using."""
import asyncio
import sys
import types

import pytest

from freefall.decide.fake import FakeDecider
from test_brain import make


def test_a_stale_active_task_and_its_notes_do_not_reach_a_new_run():
    brain, provider, _, _ = make('done "ok"\n')
    stale = brain.tasks.add("show me a dry run", activate=True)
    brain.tasks.note("Lista de la compra:\n- Leche\n- Huevos", stale.id)
    asyncio.run(brain.run("huevos, plátanos, brócoli"))
    ctx = provider.calls[0]["messages"][1].content
    assert brain.tasks.active().title == "huevos, plátanos, brócoli"
    assert "Leche" not in ctx
    assert "[active] show me a dry run" not in ctx


def test_a_task_the_caller_already_activated_is_not_duplicated():
    brain, _, _, _ = make('done "ok"\n')
    t = brain.tasks.add("abre la calculadora", activate=True)
    asyncio.run(brain.run("abre la calculadora"))
    assert [x.id for x in brain.tasks.list()] == [t.id]


@pytest.fixture
def tray(monkeypatch):
    from freefall.tray import app as tray_app
    from freefall.tray import dialogs

    calls = []
    fake = types.SimpleNamespace(foreground=lambda: 1234, restore=lambda hwnd: calls.append(hwnd) or True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "freefall.act.focus_win", fake)
    import freefall.act as act_pkg

    monkeypatch.setattr(act_pkg, "focus_win", fake, raising=False)
    monkeypatch.setattr(dialogs, "ask_yes_no", lambda *a, **k: True)
    self = types.SimpleNamespace(overlay=types.SimpleNamespace(confirming=False))
    cmd = types.SimpleNamespace(verb="type", args={"text": "a\nb"})
    verdict = types.SimpleNamespace(reason="multiline")
    return tray_app.TrayApp._confirm, self, cmd, verdict, fake, calls


def test_confirm_gives_the_foreground_back_to_the_target(tray, monkeypatch):
    confirm, self, cmd, verdict, _, calls = tray
    monkeypatch.setattr("freefall.commands.describe_command", lambda c: "type")
    assert asyncio.run(confirm(self, cmd, verdict)) is True
    assert calls == [1234]


def test_confirm_skips_the_action_when_focus_cannot_return(tray, monkeypatch):
    confirm, self, cmd, verdict, fake, _ = tray
    monkeypatch.setattr("freefall.commands.describe_command", lambda c: "type")
    fake.restore = lambda hwnd: False
    assert asyncio.run(confirm(self, cmd, verdict)) is False


def test_typing_the_same_text_twice_tells_the_planner_to_look_instead():
    script = 'click 10 10\ntype "101 dalmatians"\npress return\n'
    brain, provider, _, _ = make(script, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=3)
    asyncio.run(brain.run("busca 101 dalmatas"))
    contexts = [c["messages"][1].content for c in provider.calls]
    assert "type '101 dalmatians'" not in contexts[1].split("Confirmed commands")[0] and "times this run" not in contexts[1]
    assert "You have run type '101 dalmatians' 2 times" in contexts[2]

def test_history_survives_a_restart_but_not_a_long_break(tmp_path):
    from freefall.tray.app import HISTORY_MAX_AGE_S, load_history, save_history

    p = tmp_path / "history.bin"
    entries = [("abre stremio y busca 101 dálmatas", "Listo", "101 dalmatians")]
    save_history(p, entries, now=1000.0)
    assert "dalmatians".encode() not in p.read_bytes()  # encrypted at rest
    assert load_history(p, now=1000.0 + 60) == entries
    assert load_history(p, now=1000.0 + HISTORY_MAX_AGE_S + 1) == []
    assert not p.exists()  # a stale conversation is deleted, not just skipped
    p.write_bytes(b"not sealed")
    assert load_history(p) == [] and not p.exists()


def test_saved_history_masks_secrets(tmp_path):
    from freefall.tray.app import load_history, save_history

    p = tmp_path / "history.bin"
    save_history(p, [("guarda la clave", "ok", "password: hunter2hunter2")], now=1000.0)
    (_, _, typed), = load_history(p, now=1000.0)
    assert "hunter2" not in typed


def test_frames_go_to_one_folder_per_run_and_old_runs_are_pruned(tmp_path, monkeypatch):
    import os
    import time as _time

    from freefall.brain import loop

    monkeypatch.setenv("FREEFALL_DUMP_FRAMES", str(tmp_path))
    monkeypatch.setattr(loop, "DUMP_KEEP_RUNS", 2)
    img = types.SimpleNamespace(jpeg=b"\xff\xd8x")
    for i, s in enumerate(["run-a", "run-b", "run-c"]):
        loop._dump_images(1, [img], s)
        os.utime(tmp_path / s, (_time.time() - 100 + i, _time.time() - 100 + i))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run-b", "run-c"]
    assert (tmp_path / "run-c" / "turn01-0.jpg").read_bytes() == b"\xff\xd8x"
    loop._dump_images(1, [img], "../escape")
    assert not (tmp_path.parent / "escape").exists()

def test_the_plaintext_history_of_an_older_version_is_removed(tmp_path):
    from freefall.tray.app import drop_legacy_history

    (tmp_path / "history.json").write_text('{"entries": [["secreto", "", ""]]}', encoding="utf-8")
    (tmp_path / "history.tmp").write_text("partial", encoding="utf-8")
    (tmp_path / "history.bin").write_bytes(b"sealed")
    drop_legacy_history(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["history.bin"]

def test_media_keys_are_windows_keys_with_their_virtual_codes(monkeypatch):
    import sys

    from freefall.act import keys
    from freefall.act.windows import EXTENDED_VKS, VK_NAMES

    monkeypatch.setattr(sys, "platform", "win32")
    assert keys.parse_combo("playpause") == ["playpause"]
    assert keys.normalize_key("pause") == "playpause"
    assert VK_NAMES["playpause"] == 0xB3 and 0xB3 in EXTENDED_VKS
    monkeypatch.setattr(sys, "platform", "darwin")
    assert keys.normalize_key("playpause") is None  # no Quartz key code for it


def test_open_brings_an_already_running_app_forward(monkeypatch):
    from freefall.act import focus_win, open_win

    monkeypatch.setattr(open_win.sys, "platform", "win32")
    monkeypatch.setattr(open_win, "resolve", lambda n: ("shortcut", "C:/sm/Stremio.lnk"))
    monkeypatch.setattr(open_win.os, "startfile", lambda p: None, raising=False)
    monkeypatch.setattr(open_win, "_foreground", lambda: 1)
    monkeypatch.setattr(open_win, "_wait_new_foreground", lambda before: False)  # nothing new came up
    monkeypatch.setattr(open_win, "find_app_window", lambda name, target="": 4242)
    restored = []
    monkeypatch.setattr(focus_win, "restore", lambda h: restored.append(h) or True)
    assert open_win.open_name("Stremio") is None
    assert restored == [4242]

def test_a_run_can_press_a_media_key_end_to_end(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    brain, _, backend, _ = make('press playpause\ndone "paused"\n')
    result = asyncio.run(brain.run("pausa el video"))
    assert result.status == "done", result.error
    assert [e.describe() for e in backend.posted if e.key == "playpause"] == ["key_down(playpause)", "key_up(playpause)"]

def test_a_repeated_media_key_is_flagged_as_undoing_itself(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    brain, provider, backend, _ = make('press playpause\nopen "Stremio"\n',
                                 decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=3)
    monkeypatch.setattr("freefall.act.executor.open_name", lambda name: None)
    asyncio.run(brain.run("pausa y abre stremio"))
    ctx = provider.calls[2]["messages"][1].content
    assert "press playpause (skipped: already pressed this run, it toggles)" in ctx
    assert sum(1 for e in backend.posted if e.key == "playpause" and e.kind == "key_down") == 1
    assert "open 'Stremio' 2 times" in ctx and "taskbar" in ctx

def test_fit_on_screen_moves_a_window_that_is_mostly_off_screen(monkeypatch):
    import ctypes as c

    from freefall.act import focus_win

    calls = {}

    class U:
        def IsZoomed(self, h): return 0
        def IsIconic(self, h): return 0
        def GetWindowRect(self, h, p):
            r = c.cast(p, c.POINTER(focus_win._Rect)).contents
            r.left, r.top, r.right, r.bottom = 230, 795, 1786, 1728  # seen live, 1080 high screen
            return 1
        def MonitorFromWindow(self, h, f): return 1
        def GetMonitorInfoW(self, m, p):
            mi = c.cast(p, c.POINTER(focus_win._MonitorInfo)).contents
            mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom = 0, 0, 1920, 1032
            return 1
        def SetWindowPos(self, h, after, x, y, w, hh, flags):
            calls["pos"] = (x, y, w, hh)
            return 1

    monkeypatch.setattr(c, "windll", types.SimpleNamespace(user32=U()), raising=False)
    assert focus_win.fit_on_screen(7) is True
    x, y, w, h = calls["pos"]
    assert (w, h) == (1556, 933) and 0 <= y and y + h <= 1032 and 0 <= x and x + w <= 1920