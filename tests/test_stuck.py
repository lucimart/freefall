"""Stuck detector: actions that leave the screen unchanged get feedback, and a
run whose actions keep changing nothing stops instead of looping."""
import asyncio

from PIL import Image, ImageDraw

from freefall.capture.gate import changed_pixels, encode_jpeg
from freefall.decide.fake import FakeDecider
from freefall.types import Frame
from test_brain import make

W, H = 1280, 720


def screen(text="", bottom=""):
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((200, 30, 900, 70), outline="gray")  # a search box
    if text:
        d.text((210, 42), text, fill="black")
    if bottom:
        d.text((1200, H - 20), bottom, fill="black")  # taskbar clock
    return img


def test_a_few_typed_letters_count_but_the_clock_does_not():
    assert changed_pixels(screen(), screen()) == 0
    assert changed_pixels(screen(), screen("101 dalmatians")) >= 40
    assert changed_pixels(screen(bottom="21:04"), screen(bottom="21:05")) == 0


def _turn(brain, before, after, t0=1.0):
    """State as after a turn that acted on `before`; `after` is kept later."""
    f0 = Frame(encode_jpeg(before), W, H, t0, changed=False)
    brain.ring.push(f0)
    brain._turn_frame, brain._turn_effects, brain._last_dispatch_t = f0, 1, t0 + 0.1
    brain.ring.push(Frame(encode_jpeg(after), W, H, t0 + 0.6, changed=False))


def test_unchanged_screen_gives_feedback_then_stops():
    brain, _, _, _ = make("", dry_run=False)
    _turn(brain, screen(), screen())
    assert asyncio.run(brain._stuck_check()) is False
    assert brain._stuck == 1 and "changed nothing on screen" in brain.feedback[-1]
    _turn(brain, screen(), screen(), t0=2.0)
    assert asyncio.run(brain._stuck_check()) is True


def test_typed_text_on_screen_resets_the_count():
    brain, _, _, _ = make("", dry_run=False)
    brain._stuck = 1
    _turn(brain, screen(), screen("101 dalmatians"))
    assert asyncio.run(brain._stuck_check()) is False and brain._stuck == 0


def test_turns_without_actions_and_dry_runs_are_not_judged():
    brain, _, _, _ = make("")
    _turn(brain, screen(), screen())
    assert asyncio.run(brain._stuck_check()) is False and brain._stuck == 0  # dry run
    brain, _, _, _ = make("", dry_run=False)
    _turn(brain, screen(), screen())
    brain._turn_effects = 0
    assert asyncio.run(brain._stuck_check()) is False and brain._stuck == 0


def test_a_run_whose_clicks_change_nothing_stops_as_stuck():
    brain, provider, _, _ = make('click 500 50\n', decider=FakeDecider({"risk": 0, "step_done": 0.1}),
                                 max_turns=5, dry_run=False)
    same = encode_jpeg(screen())
    brain.ring.push(Frame(same, W, H, brain.clock.now(), changed=False))
    execute = brain.executor.execute

    async def execute_and_capture(cmd, frame):
        res = await execute(cmd, frame)
        # The capturer's heartbeat: the same screen, kept a moment later.
        brain.ring.push(Frame(same, W, H, brain.clock.now() + 0.5, changed=False))
        return res

    brain.executor.execute = execute_and_capture
    result = asyncio.run(brain.run("busca 101 dalmatas en stremio"))
    assert result.status == "stuck", (result.status, result.error)
    assert result.turns == 2
    assert "changed nothing on screen" in provider.calls[1]["messages"][1].content
