"""Companion state and motion. Pure logic, no OS calls, unit tested.

The companion is a small dot that shows what Freefall is doing: it follows the
pointer while idle, flies to the spot where the agent is about to act, and
changes look with the agent's state. Coordinates are global screen pixels.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

STATES = ("idle", "listening", "thinking", "working", "paused", "error", "done", "stopped")
# States that keep the companion where it last acted instead of following the pointer.
ANCHORED = {"working", "paused", "error", "done", "stopped"}
CURSOR_OFFSET = (22.0, 24.0)
HOLD_AFTER_ACT_S = 1.2  # thinking right after an action: stay on the target this long
TRAIL_S = 0.32
SHAKE_S = 0.45


def ease_in_out(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return 4 * u * u * u if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def flight_duration(distance: float, fast: bool = False) -> float:
    """Seconds to fly `distance` pixels: short hops are quick, long ones stay under half a second."""
    d = min(max(0.2 + distance * 0.00025, 0.22), 0.5)
    return d * 0.6 if fast else d


@dataclass
class Flight:
    start: tuple[float, float]
    end: tuple[float, float]
    t0: float
    duration: float
    control: tuple[float, float] = (0.0, 0.0)

    @classmethod
    def make(cls, start, end, t0, fast=False) -> "Flight":
        dx, dy = end[0] - start[0], end[1] - start[1]
        dist = math.hypot(dx, dy)
        # A slight arc reads as motion with intent rather than a teleport.
        mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
        bend = 0.18 * dist
        nx, ny = (-dy / dist, dx / dist) if dist else (0.0, 0.0)
        return cls(start, end, t0, flight_duration(dist, fast), (mx + nx * bend, my + ny * bend))

    def at(self, t: float) -> tuple[tuple[float, float], bool]:
        """(position, landed) at time t, along a quadratic Bezier with easing."""
        u = ease_in_out((t - self.t0) / self.duration) if self.duration > 0 else 1.0
        (ax, ay), (cx, cy), (bx, by) = self.start, self.control, self.end
        x = (1 - u) ** 2 * ax + 2 * (1 - u) * u * cx + u * u * bx
        y = (1 - u) ** 2 * ay + 2 * (1 - u) * u * cy + u * u * by
        return (x, y), t >= self.t0 + self.duration


@dataclass
class Bubble:
    text: str
    until: float  # session time; math.inf = until cleared
    style: str = "say"  # say | label | confirm | error | done


@dataclass
class Pose:
    """Everything the renderer needs for one frame."""
    x: float
    y: float
    state: str
    t: float  # seconds since the state started, drives the animations
    trail: list[tuple[float, float, float]] = field(default_factory=list)  # (x, y, age 0..1)
    bubble: Bubble | None = None
    target: tuple[float, float] | None = None  # the exact point being acted on


def bubble_seconds(text: str) -> float:
    return min(3.0 + 0.06 * len(text), 9.0)


class Companion:
    def __init__(self, now: float = 0.0):
        self.state = "idle"
        self.state_t = now
        self.pos = (0.0, 0.0)
        self._placed = False
        self.flight: Flight | None = None
        self.anchor: tuple[float, float] | None = None
        self.anchor_t = now
        self.trail: list[tuple[float, float, float]] = []  # (x, y, t)
        self.bubble: Bubble | None = None
        self.pill: Bubble | None = None

    # ------------------------------------------------------------ commands
    def set_state(self, state: str, now: float, text: str | None = None) -> None:
        if state not in STATES:
            raise ValueError(f"unknown companion state {state!r}")
        if state != self.state:
            self.state, self.state_t = state, now
        if text:
            style = state if state in ("error", "done") else "say"
            self.bubble = Bubble(text, now + bubble_seconds(text), style)

    def fly_to(self, x: float, y: float, now: float, label: str | None = None, fast: bool = False) -> float:
        """Start a flight to (x, y). Returns its duration in seconds."""
        start = self.pos if self._placed else (x, y)
        self.flight = Flight.make(start, (x, y), now, fast=fast)
        self.anchor, self.anchor_t = (x, y), now
        self.set_state("working", now)
        if label:
            self.bubble = Bubble(label, now + self.flight.duration + 1.4, "label")
        return self.flight.duration

    def say(self, text: str, now: float) -> None:
        self.bubble = Bubble(text, now + bubble_seconds(text), "say")

    def show_pill(self, text: str) -> None:
        self.pill = Bubble(text, math.inf, "confirm")

    def clear_pill(self) -> None:
        self.pill = None

    # ------------------------------------------------------------ per frame
    def _follows_cursor(self, now: float) -> bool:
        if self.state in ANCHORED and self.anchor is not None:
            return False
        if self.state == "thinking" and self.anchor is not None and now - self.anchor_t < HOLD_AFTER_ACT_S:
            return False
        return True

    def step(self, now: float, cursor: tuple[float, float], dt: float = 1 / 60) -> Pose:
        if not self._placed:
            self.pos = (cursor[0] + CURSOR_OFFSET[0], cursor[1] + CURSOR_OFFSET[1])
            self._placed = True
        if self.flight is not None:
            self.pos, landed = self.flight.at(now)
            self.trail.append((self.pos[0], self.pos[1], now))
            if landed:
                self.flight = None
        elif self._follows_cursor(now):
            gx, gy = cursor[0] + CURSOR_OFFSET[0], cursor[1] + CURSOR_OFFSET[1]
            # Critically damped-ish follow: closes ~90% of the gap in ~0.15 s.
            k = 1 - math.exp(-dt * 15)
            self.pos = (self.pos[0] + (gx - self.pos[0]) * k, self.pos[1] + (gy - self.pos[1]) * k)
            if self.state not in ANCHORED:
                self.anchor = None
        self.trail = [p for p in self.trail if now - p[2] <= TRAIL_S]
        if self.bubble is not None and now >= self.bubble.until:
            self.bubble = None
        if self.state == "done" and now - self.state_t > 2.0:
            self.set_state("idle", now)
        x, y = self.pos
        if self.state == "error" and now - self.state_t < SHAKE_S:
            decay = 1 - (now - self.state_t) / SHAKE_S
            x += math.sin((now - self.state_t) * 48) * 6 * decay
        trail = [(px, py, (now - pt) / TRAIL_S) for px, py, pt in self.trail]
        return Pose(
            x, y, self.state, now - self.state_t, trail,
            self.pill or self.bubble,
            self.anchor if self.state in ("working", "paused") and self.flight is None else None,
        )
