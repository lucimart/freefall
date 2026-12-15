"""On-screen companion for the command line: shows where Freefall is about to act.

make_overlay() returns a Windows overlay, or a NullOverlay that does nothing
(other OSes, --no-overlay, or when the window cannot be created).
"""
from __future__ import annotations

import sys

from .sink import OverlayExecutor, overlay_confirm


class NullOverlay:
    name = "none"
    error: str | None = None
    excluded_from_capture = False
    confirming = False

    def state(self, state, text=None):
        pass

    def fly_to(self, x, y, label=None, fast=False):
        return 0.0

    def say(self, text):
        pass

    def show_pill(self, text):
        pass

    def clear_pill(self):
        pass

    def close(self, linger_s=0.0):
        pass


def make_overlay(enabled: bool = True):
    if not enabled or sys.platform != "win32":
        return NullOverlay()
    from .win import WinOverlay

    overlay = WinOverlay().start()
    if overlay.error:
        null = NullOverlay()
        null.error = overlay.error
        return null
    return overlay


__all__ = ["NullOverlay", "OverlayExecutor", "make_overlay", "overlay_confirm"]
