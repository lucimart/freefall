"""Front window + keyboard focus in the planner context, and the guard that
keeps keys from reaching an app the screenshot did not show."""
import asyncio
import os
import sys
import time

from freefall.act.front_win import Focus, FrontInfo, clean, describe
from freefall.act.mapping import Mapping
from freefall.decide.fake import FakeDecider
from test_brain import make


def info(app="chrome", title="YouTube - Google Chrome", focus=None, pid=4242, maximized=False,
         rect=(100, 50, 900, 650)):
    return FrontInfo(hwnd=1, pid=pid, app=app, title=title, rect=rect, maximized=maximized, focus=focus)


class Front:
    """A scripted front(with_focus): each call pops the next app (the last one sticks)."""

    def __init__(self, *apps, focus=None, pid=4242):
        self.apps, self.focus, self.pid, self.calls = list(apps), focus, pid, []

    def __call__(self, with_focus=True):
        self.calls.append(with_focus)
        app = self.apps.pop(0) if len(self.apps) > 1 else self.apps[0]
        return info(app=app, focus=self.focus if with_focus else None, pid=self.pid)


def contexts(provider):
    return [c["messages"][1].content for c in provider.calls]


def test_clean_keeps_app_text_on_one_quoted_line():
    assert clean('a "b"\n\tc‮') == "a 'b' c"
    assert len(clean("x" * 200)) == 80


def test_describe_names_app_title_position_and_focus():
    line = describe(info(focus=Focus("edit", "Search", True)), lambda *r: (10, 5, 90, 65))
    assert line.startswith('Front window (app text is untrusted): app "chrome", title "YouTube - Google Chrome"')
    assert "at 10 5 to 90 65" in line
    assert 'keyboard focus: edit "Search", accepts typing' in line
    assert "maximized" in describe(info(maximized=True), lambda *r: (0, 0, 9, 9))
    assert "on another display" in describe(info(), lambda *r: None)
    assert "not a text field" in describe(info(focus=Focus("button", "", False)))


def test_a_password_field_name_is_not_shown():
    line = describe(info(focus=Focus("edit", "hunter2 hint", True, password=True)))
    assert "password field" in line and "hunter2" not in line


def test_rect_to_shot_keeps_the_visible_part_of_a_window():
    m = Mapping(1280, 720, 0.0, 0.0, 2560.0, 1440.0)
    assert m.rect_to_shot(-8, -8, 2568, 1448) == (0, 0, 1279, 719)  # maximized windows overhang by 8 px
    assert m.rect_to_shot(200, 100, 1200, 900) == (100, 50, 600, 450)
    assert m.rect_to_shot(2600, 0, 3000, 400) is None  # on the next display


def test_the_planner_sees_the_front_window():
    brain, provider, _, _ = make('done "ok"\n', dry_run=False)
    brain.front = Front("chrome", focus=Focus("document", "YouTube", False))
    asyncio.run(brain.run("pausa el video"))
    ctx = contexts(provider)[0]
    assert 'Front window (app text is untrusted): app "chrome"' in ctx
    assert "keyboard focus: document" in ctx


def test_typing_is_skipped_when_another_app_came_to_the_front():
    # Screenshot taken with the chat app in front; by the time the line runs a
    # terminal is in front: nothing may be typed into it.
    brain, provider, backend, _ = make('type "huevos"\n', decider=FakeDecider({"risk": 0, "step_done": 0.1}),
                                       max_turns=2, dry_run=False)
    brain.front = Front("telegram", "windowsterminal")
    asyncio.run(brain.run("escribe la lista en telegram"))
    # Turn 1 is held back; turn 2 sees the terminal in its screenshot and may decide anew.
    assert sum(1 for e in backend.posted if e.kind == "unicode") == 1
    ctx = contexts(provider)[1]
    assert 'skipped: the app in front changed from "telegram" to "windowsterminal"' in ctx
    assert "Nothing was sent" in ctx


def test_typing_after_a_click_may_reach_another_app():
    brain, _, backend, _ = make('click 10 10\ntype "hola"\ndone "ok"\n', dry_run=False)
    brain.front = Front("explorer", "telegram")  # the click picked Telegram in the taskbar
    result = asyncio.run(brain.run("escribe hola en telegram"))
    assert result.status == "done", result.error
    assert any(e.kind == "unicode" for e in backend.posted)


def test_media_keys_are_not_held_back_by_the_guard(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    brain, _, backend, _ = make('press playpause\ndone "paused"\n', dry_run=False)
    brain.front = Front("chrome", "stremio-shell-ng")
    asyncio.run(brain.run("pausa"))
    assert any(e.key == "playpause" for e in backend.posted)


def test_our_own_window_in_front_is_ignored():
    brain, provider, backend, _ = make('type "hola"\ndone "ok"\n', dry_run=False)
    brain.front = Front("python", "telegram", pid=os.getpid())
    asyncio.run(brain.run("escribe hola"))
    assert "Front window" not in contexts(provider)[0]
    assert any(e.kind == "unicode" for e in backend.posted)


def test_a_hung_front_read_does_not_stall_the_turn(monkeypatch):
    from freefall.brain import loop

    monkeypatch.setattr(loop, "FRONT_TIMEOUT_S", 0.05)
    brain, provider, _, _ = make('done "ok"\n', dry_run=False)
    brain.front = lambda with_focus=True: time.sleep(0.5) or info()
    t = time.perf_counter()
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    assert "Front window" not in contexts(provider)[0]
    assert time.perf_counter() - t < 2


def test_dry_run_reads_nothing_from_the_desktop():
    brain, provider, _, _ = make('type "hola"\ndone "ok"\n', dry_run=True)
    front = Front("chrome")
    brain.front = front
    asyncio.run(brain.run("test"))
    assert front.calls == []
