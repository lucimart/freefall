"""Windows element tables read by the brain (UI Automation), and element
commands run as a click at the element's centre."""
import asyncio

import pytest

from freefall.act.elements_win import WinElementSource, build_table
from freefall.act.events import HeldState
from freefall.act.executor import element_events
from freefall.act.front_win import FrontInfo
from freefall.act.mapping import Mapping
from freefall.commands import Command
from freefall.types import DisplayGeometry, Frame
from test_brain import make

# 2560x1440 display shown as a 1280x720 screenshot: global = 2 x screenshot px.
M = Mapping(1280, 720, 0.0, 0.0, 2560.0, 1440.0)


def raw(role, name, rect, value="", enabled=True, password=False):
    return {"role": role, "name": name, "value": value, "enabled": enabled, "password": password, "rect": rect}


def test_table_is_in_screenshot_pixels_and_keeps_what_the_model_can_see():
    t = build_table([
        raw("edit", "", (400, 80, 1800, 140), value="101 dalmatas"),
        raw("button", "Buscar", (1820, 80, 1900, 140)),
        raw("button", "", (10, 10, 50, 50)),  # no name: nothing to tell the model
        raw("link", "Fuera", (3000, 100, 3100, 140)),  # on another display
        raw("button", "Buscar", (1820, 80, 1900, 140)),  # duplicate
        raw("document", "YouTube", (0, 0, 2560, 1400)),  # the whole page
        raw("edit", "Contraseña", (400, 300, 1000, 360), value="hunter2", password=True),
        raw("button", "Enviar", (100, 600, 300, 660), enabled=False),
    ], M, frame_seq=7)
    assert t.frame_seq == 7 and (t.width, t.height) == (1280, 720)
    assert t.get(1) == {"role": "edit", "x": 200, "y": 40, "w": 700, "h": 30, "value": "101 dalmatas"}
    assert t.get(2)["title"] == "Buscar"
    assert t.get(3)["title"] == "Contraseña" and "value" not in t.get(3)
    assert t.get(4)["enabled"] is False
    assert len(t) == 4
    assert t.lines()[0] == '#1 edit = "101 dalmatas" @550,55'
    assert "hunter2" not in "\n".join(t.lines())


def test_elements_outside_the_front_window_are_dropped():
    t = build_table([raw("button", "A", (100, 100, 200, 140)), raw("button", "B", (1500, 100, 1600, 140))],
                    M, 1, window=(0, 0, 1280, 1440))
    assert [el["title"] for el in t.elements.values()] == ["A"]


def test_press_clicks_the_centre_and_type_clicks_then_types():
    el = {"role": "edit", "x": 200, "y": 40, "w": 700, "h": 30}
    press = element_events(Command("el_press", {"el": 1, "element": el}, "press #1"), M, HeldState())
    assert [(e.kind, e.x, e.y) for e in press][:2] == [("mouse_move", 1101.0, 111.0), ("mouse_down", 1101.0, 111.0)]
    typed = element_events(Command("el_type", {"el": 1, "element": el, "text": "hola"}, 'type #1 "hola"'), M,
                           HeldState())
    assert [e.kind for e in typed] == ["mouse_move", "mouse_down", "mouse_up", "sleep", "unicode"]
    assert typed[-1].text == "hola"


def test_focus_on_a_button_is_refused_instead_of_pressing_it():
    el = {"role": "button", "x": 0, "y": 0, "w": 10, "h": 10, "title": "Borrar"}
    with pytest.raises(ValueError, match="use press #3"):
        element_events(Command("el_focus", {"el": 3, "element": el}, "focus #3"), M, HeldState())


DISPLAY = DisplayGeometry(0, 0.0, 0.0, 2560.0, 1440.0, 1.0)


def frame(seq=1):
    f = Frame(b"\xff\xd8", 1280, 720, 0.0, display=DISPLAY)
    f.seq = seq
    return f


def front(pid=4242):
    return lambda with_focus=False: FrontInfo(hwnd=99, pid=pid, app="stremio-shell-ng", title="Stremio",
                                              rect=(0, 0, 2560, 1440))


def test_source_reads_the_front_window_for_the_frame():
    seen = []
    src = WinElementSource(front(), read=lambda hwnd: seen.append(hwnd) or [raw("button", "Buscar", (100, 100, 300, 160))])
    t = asyncio.run(src.wait_for(5, 1280, 720, frame=frame(5)))
    assert seen == [99] and t.frame_seq == 5 and t.get(1)["title"] == "Buscar"
    assert src.for_frame(1280, 720) is t and src.for_frame(640, 360) is None


def test_source_skips_our_own_window_and_slow_reads():
    src = WinElementSource(front(pid=1), read=lambda h: [raw("button", "x", (0, 0, 9, 9))], own_pid=1)
    assert asyncio.run(src.wait_for(1, 1280, 720, frame=frame())) is None
    import time

    slow = WinElementSource(front(), read=lambda h: time.sleep(0.3) or [], timeout_s=0.05)
    assert asyncio.run(slow.wait_for(1, 1280, 720, frame=frame())) is None


def _brain(script, **cfg):
    brain, provider, backend, _ = make(script, dry_run=False, **cfg)
    brain.executor.local_elements = True
    brain.ring.latest(1)[-1].display = DISPLAY
    brain.ring.latest(1)[-1].width, brain.ring.latest(1)[-1].height = 1280, 720
    brain.elements = WinElementSource(front(), read=lambda h: [raw("edit", "Buscar", (400, 80, 1800, 140))])
    return brain, provider, backend


def test_the_planner_gets_the_table_and_press_clicks_the_element():
    brain, provider, backend = _brain('type #1 "101 dalmatas"\ndone "ok"\n')
    result = asyncio.run(brain.run("busca 101 dalmatas"))
    assert result.status == "done", result.error
    ctx = provider.calls[0]["messages"][1].content
    assert '#1 edit "Buscar" @550,55' in ctx
    assert "type #N" in provider.calls[0]["messages"][0].content  # element commands in the system prompt
    downs = [e for e in backend.posted if e.kind == "mouse_down"]
    assert [(e.x, e.y) for e in downs] == [(1101.0, 111.0)]
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["101 dalmatas"]


def test_a_dry_run_reads_no_elements():
    brain, provider, _, _ = make('done "ok"\n')
    brain.elements = WinElementSource(front(), read=lambda h: pytest.fail("read the desktop in a dry run"))
    asyncio.run(brain.run("test"))
    assert "Elements (" not in provider.calls[0]["messages"][1].content


def test_focus_on_a_local_table_is_risk_checked_like_a_click():
    from freefall.safety.gate import SafetyGate

    gate = SafetyGate()
    el = {"role": "edit", "x": 0, "y": 0, "w": 10, "h": 10}
    local = Command("el_focus", {"el": 1, "element": el, "table": "win-uia-3"}, "focus #1")
    client = Command("el_focus", {"el": 1, "element": el, "table": "mac-7"}, "focus #1")
    assert gate.needs_risk_check(local) and not gate.needs_risk_check(client)


def test_focus_on_a_disabled_field_is_refused():
    el = {"role": "edit", "x": 0, "y": 0, "w": 10, "h": 10, "enabled": False}
    with pytest.raises(ValueError):
        element_events(Command("el_focus", {"el": 2, "element": el}, "focus #2"), M, HeldState())


def test_without_a_decider_a_local_element_name_cannot_lower_the_risk(monkeypatch):
    from freefall.safety.gate import SafetyGate

    gate = SafetyGate()
    seen = []

    async def decide(questions, *, text, images=()):
        seen.append(text)
        return await type(gate.fallback).decide(gate.fallback, questions, text=text, images=images)

    monkeypatch.setattr(gate.fallback, "decide", decide)
    el = {"role": "button", "x": 0, "y": 0, "w": 10, "h": 10, "title": "Cancelar"}
    cmd = Command("el_press", {"el": 1, "element": el, "table": "win-uia-1"}, "press #1")
    asyncio.run(gate.risk(cmd, None, "Task: borra mi cuenta"))
    assert "borra mi cuenta" in seen[-1]  # the task is read, not only the page's own name for the button
