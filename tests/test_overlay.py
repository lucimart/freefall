"""Companion overlay: motion, rendering and the executor wrapper. Offline, any OS."""
import asyncio

import pytest

from freefall.commands import Command
from freefall.overlay import NullOverlay, OverlayExecutor, overlay_confirm
from freefall.overlay.model import CURSOR_OFFSET, HOLD_AFTER_ACT_S, Companion, Flight, flight_duration
from freefall.overlay.render import render
from freefall.types import DisplayGeometry, Frame


def test_idle_follows_the_cursor_with_an_offset():
    c = Companion(0.0)
    pose = c.step(0.0, (100, 100))
    assert (pose.x, pose.y) == (100 + CURSOR_OFFSET[0], 100 + CURSOR_OFFSET[1])
    for i in range(1, 60):
        pose = c.step(i / 60, (500, 300))
    assert abs(pose.x - (500 + CURSOR_OFFSET[0])) < 1 and abs(pose.y - (300 + CURSOR_OFFSET[1])) < 1


def test_flight_lands_on_the_target_and_stays_while_working():
    c = Companion(0.0)
    c.step(0.0, (0, 0))
    duration = c.fly_to(800, 600, 0.0, label="click")
    mid = c.step(duration / 2, (0, 0))
    assert mid.state == "working" and mid.trail and 0 < mid.x < 800
    landed = c.step(duration + 0.01, (0, 0))
    assert (landed.x, landed.y) == (800, 600) and landed.target == (800, 600)
    later = c.step(duration + 3, (5, 5))
    assert (later.x, later.y) == (800, 600)  # anchored, not back at the cursor


def test_thinking_holds_the_target_briefly_then_follows_the_cursor():
    c = Companion(0.0)
    c.step(0.0, (0, 0))
    d = c.fly_to(400, 400, 0.0)
    c.step(d + 0.01, (0, 0))
    c.set_state("thinking", d + 0.02)
    assert (c.step(d + 0.1, (0, 0)).x, c.pos[1]) == (400, 400)
    t = d + HOLD_AFTER_ACT_S + 0.5
    for i in range(30):
        pose = c.step(t + i / 60, (0, 0))
    assert pose.x < 100


def test_flights_are_short_and_live_ones_faster():
    assert 0.2 <= flight_duration(10) <= flight_duration(3000) <= 0.5
    assert flight_duration(1000, fast=True) < flight_duration(1000)
    f = Flight.make((0, 0), (100, 0), 0.0)
    assert f.at(0.0)[0] == (0.0, 0.0) and f.at(f.duration) == ((100.0, 0.0), True)


def test_done_shows_a_bubble_then_returns_to_idle():
    c = Companion(0.0)
    c.step(0.0, (0, 0))
    c.set_state("done", 0.0, "Found Jev")
    assert c.step(0.1, (0, 0)).bubble.style == "done"
    assert c.step(2.5, (0, 0)).state == "idle"


def test_pill_outlives_bubbles_until_cleared():
    c = Companion(0.0)
    c.step(0.0, (0, 0))
    c.show_pill("Press Send")
    assert c.step(60.0, (0, 0)).bubble.style == "confirm"
    c.clear_pill()
    assert c.step(60.1, (0, 0)).bubble is None


def test_unknown_state_is_refused():
    with pytest.raises(ValueError):
        Companion().set_state("dancing", 0.0)


@pytest.mark.parametrize("state", ["idle", "listening", "thinking", "working", "paused", "error", "done", "stopped"])
def test_every_state_renders_with_a_bubble_kept_on_screen(state):
    c = Companion(0.0)
    c.step(0.0, (1890, 1060))
    c.set_state(state, 0.0, "a fairly long message that has to wrap onto more than one line in the bubble")
    image, left, top = render(c.step(0.3, (1890, 1060)), 1.5, (0, 0, 1920, 1080))
    assert image.mode == "RGBA" and image.getbbox() is not None
    assert left + image.width <= 1920 + 80  # bubble flipped left of the companion near the right edge


class FakeOverlay(NullOverlay):
    def __init__(self):
        self.calls = []

    def state(self, state, text=None):
        self.calls.append(("state", state, text))

    def fly_to(self, x, y, label=None, fast=False):
        self.calls.append(("fly", x, y, label))
        return 0.0

    def say(self, text):
        self.calls.append(("say", text))

    def show_pill(self, text):
        self.calls.append(("pill", text))

    def clear_pill(self):
        self.calls.append(("clear",))


class FakeExecutor:
    held = "held-state"

    def __init__(self, error=None):
        self.error = error

    async def execute(self, cmd, frame):
        return type("R", (), {"error": self.error})()


def _frame():
    return Frame(seq=1, t=0.0, width=1280, height=720, jpeg=b"",
                 display=DisplayGeometry(0, 1920.0, 0.0, 2560.0, 1440.0, 1.0))


def test_wrapper_flies_to_the_global_target_then_runs(monkeypatch):
    monkeypatch.setattr("freefall.overlay.sink.DRY_RUN_DWELL_S", 0.0)
    ov = FakeOverlay()
    ex = OverlayExecutor(FakeExecutor(), ov, dry_run=True)
    cmd = Command("click", {"x": 640, "y": 360, "button": "left", "count": 1}, "click 640 360")
    asyncio.run(ex.execute(cmd, _frame()))
    assert ov.calls[0] == ("fly", 1920 + 1281.0, 721.0, "click")  # second display, scaled 2x
    assert ov.calls[-1] == ("state", "thinking", None)
    assert ex.held == "held-state"  # everything else passes through


def test_wrapper_shows_say_done_and_errors():
    ov = FakeOverlay()
    asyncio.run(OverlayExecutor(FakeExecutor(), ov, dry_run=False).execute(Command("say", {"text": "hi"}, 'say "hi"'), None))
    asyncio.run(OverlayExecutor(FakeExecutor(), ov, dry_run=False).execute(Command("done", {"text": "ok"}, 'done "ok"'), None))
    asyncio.run(OverlayExecutor(FakeExecutor("boom"), ov, dry_run=False).execute(
        Command("press", {"keys": ["ctrl", "t"]}, "press ctrl+t"), None))
    assert ("say", "hi") in ov.calls and ("state", "done", "ok") in ov.calls
    assert ("state", "error", "boom") in ov.calls


def test_confirmation_pins_the_question_and_always_clears_it():
    ov = FakeOverlay()

    async def deny(cmd, verdict):
        return False

    wrapped = overlay_confirm(deny, ov, lambda: None)
    verdict = type("V", (), {"reason": "sends a message"})()
    assert asyncio.run(wrapped(Command("press", {"keys": ["return"]}, "press return"), verdict)) is False
    assert ("pill", "press return (sends a message)") in ov.calls and ov.calls[-2] == ("clear",)
