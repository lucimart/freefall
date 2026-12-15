"""Connect the companion to the agent without changing the brain.

OverlayExecutor wraps the executor: before a command runs, the companion flies
to its target (in dry-run it waits there, so you can follow each step); `say`
lines become speech bubbles and `done` lands with a check. overlay_confirm
wraps the safety gate's confirmation so the companion waits on the target
with the question next to it while you answer in the terminal.
"""
from __future__ import annotations

import asyncio

from ..act.mapping import Mapping
from ..commands import MUTATING, Command

DRY_RUN_DWELL_S = 0.45  # dry-run: time on each target after landing
LIVE_WAIT_CAP_S = 0.15  # live: how long an action may wait for the companion


def target_of(cmd: Command, frame) -> tuple[float, float] | None:
    """Global screen point a command acts on, or None (type, press, ...)."""
    if frame is None:
        return None
    args = cmd.args
    if "x" in args and "y" in args:
        x, y = args["x"], args["y"]
    elif "x1" in args and "y1" in args:
        x, y = args["x1"], args["y1"]
    else:
        return None
    return Mapping.for_frame(frame).to_global(x, y)


def label_of(cmd: Command) -> str | None:
    v, a = cmd.verb, cmd.args
    if v == "click":
        button = a.get("button", "left")
        count = a.get("count", 1)
        return ("double click" if count == 2 else "click") + ("" if button == "left" else f" ({button})")
    if v == "double":
        return "double click"
    if v == "type":
        text = a.get("text", "")
        return f'type "{text[:40]}{"…" if len(text) > 40 else ""}"'
    if v == "press":
        return "press " + "+".join(a.get("keys", []))
    if v == "open":
        return f'open {a.get("text", "")}'
    if v in ("drag", "scroll"):
        return v
    return None


class OverlayExecutor:
    """Executor wrapper. Everything else is passed through to the wrapped executor."""

    def __init__(self, inner, overlay, *, dry_run: bool, speaker=None):
        self._inner = inner
        self.overlay = overlay
        self.dry_run = dry_run
        self.speaker = speaker
        self.spoke = False  # a say line was spoken this run

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def execute(self, cmd: Command, frame):
        ov = self.overlay
        if cmd.verb == "say":
            ov.say(cmd.args.get("text", ""))
            if self.speaker is not None and cmd.args.get("text"):
                self.speaker.say(cmd.args["text"])
                self.spoke = True
        elif cmd.verb == "done":
            ov.state("done", cmd.args.get("text") or "Done")
        elif cmd.verb in MUTATING:
            label = label_of(cmd)
            point = target_of(cmd, frame)
            if point is not None:
                duration = ov.fly_to(point[0], point[1], label, fast=not self.dry_run)
                wait = duration + DRY_RUN_DWELL_S if self.dry_run else min(duration, LIVE_WAIT_CAP_S)
                await asyncio.sleep(wait)
            else:
                ov.state("working", label)
                if self.dry_run:
                    await asyncio.sleep(DRY_RUN_DWELL_S)
        res = await self._inner.execute(cmd, frame)
        if cmd.verb in MUTATING:
            if res.error and not res.error.startswith("stopped"):
                ov.state("error", res.error[:120])
            else:
                ov.state("thinking")
        return res


def overlay_confirm(confirm, overlay, newest_frame):
    """Wrap a gate confirmation callback (cmd, verdict) -> bool."""

    async def wrapped(cmd: Command, verdict) -> bool:
        point = target_of(cmd, newest_frame())
        if point is not None:
            overlay.fly_to(point[0], point[1])
        overlay.state("paused")
        overlay.show_pill(f"{label_of(cmd) or cmd.raw} ({verdict.reason})")
        overlay.confirming = True  # answering is not taking over
        try:
            return await confirm(cmd, verdict)
        finally:
            overlay.confirming = False
            overlay.clear_pill()
            overlay.state("thinking")

    return wrapped
