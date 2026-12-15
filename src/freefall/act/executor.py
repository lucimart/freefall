"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""
from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from dataclasses import dataclass, field

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping
from .open_win import open_name

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    injected: bool = False
    error: str | None = None


FOCUS_ROLES = {"edit", "combobox", "textfield", "textarea", "searchfield"}


def element_events(cmd: Command, mapping: Mapping | None, held: HeldState) -> list[OSEvent]:
    """press #N / type #N / focus #N as plain input: a click at the element's
    centre (in the screenshot the table was read for), then the text."""
    el = cmd.args["element"]
    role = str(el.get("role") or "").lower()
    if cmd.verb == "el_focus" and (role not in FOCUS_ROLES or el.get("enabled") is False):
        # Focus is a click here: on anything but an enabled text field it would press it.
        raise ValueError(f"focus #{cmd.args['el']} works on enabled text fields here; use press #{cmd.args['el']}")
    cx, cy = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
    evs = plan_events(Command("click", {"x": cx, "y": cy}, f"click {cx} {cy}"), mapping, held)
    if cmd.verb == "el_type":
        evs.append(OSEvent("sleep", ms=120))  # let the field take focus before the text arrives
        evs += plan_events(Command("type", {"text": cmd.args["text"]}, "type"), mapping, held)
    return evs


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False,
                 local_elements: bool = False):
        self.backend = backend
        # Element tables read by the brain itself (act.elements_win): element
        # commands run here as a click at the element's centre.
        self.local_elements = local_elements
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.held = HeldState()
        if hasattr(backend, "should_stop"):
            # Long key-by-key typing checks this between characters (the kill
            # switch is a threading.Event set from the input hook thread).
            backend.should_stop = lambda: self.killswitch.stopped

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS and not self.local_elements:
            # Only a client that sent the element table can act on its ids.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            if sys.platform == "win32":
                if self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    return res
                # The CLI opens apps and folders itself on Windows.
                res.error = await asyncio.to_thread(open_name, cmd.args["text"])
                res.posted_t = self.clock.now()
                res.injected = res.error is None
                return res
            # Opening apps and folders is done by the Freefall app client.
            res.error = "open needs the Freefall app client"
            return res
        if cmd.verb not in INPUT_VERBS and cmd.verb not in ELEMENT_VERBS:
            res.posted_t = self.clock.now()
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            if cmd.verb in ELEMENT_VERBS:
                res.events = element_events(cmd, mapping, deepcopy(self.held))
            else:
                res.events = plan_events(cmd, mapping, deepcopy(self.held))
        except Exception as exc:
            res.error = str(exc)
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        for ev in res.events:
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
            elif ev.kind == "mouse_up":
                self.held.button = None
            prev = ev

    def release_all(self) -> list[OSEvent]:
        evs = release_all(self.held)
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs
