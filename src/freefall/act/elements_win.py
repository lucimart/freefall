"""Accessibility element tables on Windows, read locally through UI Automation.

On macOS a client app reads the target app's accessibility tree and sends a
numbered table (freefall.elements). On Windows the brain reads it itself: the
interactive controls of the window in front (buttons, links, fields, tabs,
list and menu items), with their names and on-screen rectangles, so the
planner can write `press #12` or `type #7 "text"` instead of guessing pixels
on a downscaled screenshot.

One cross-process call (FindAllBuildCache) fetches every property at once.
Only the window in front is read, only elements whose centre is on the
screenshot reach the table (what the model could see anyway), and password
fields never carry a value. Names and values are app text: untrusted.

Element commands run as ordinary input: a click at the element's centre
(and, for `type #N`, the text after it), so the safety gate, the kill switch
and the confirmation dialog treat them like any other click or typing.
"""
from __future__ import annotations

import asyncio
import ctypes
import itertools
import time
from ctypes import wintypes

from ..elements import MAX_ELEMENTS, ElementTable, _clean_text
from .front_win import (
    CONTROL_TYPES, _VARIANT, _get_bstr, _get_int, _method, _release, _with_uia,
)
from .mapping import Mapping
from ..safety.gate import LOCAL_TABLE_PREFIX

READ_TIMEOUT_S = 1.0  # a large web page can take a while; the turn will not wait longer

# IUIAutomation
_ELEMENT_FROM_HANDLE = 6
_CREATE_CACHE_REQUEST = 20
_CREATE_TRUE_CONDITION = 21
_CREATE_PROPERTY_CONDITION = 23
_CREATE_AND_CONDITION = 25
_CREATE_OR_CONDITION = 28
# IUIAutomationCacheRequest
_CR_ADD_PROPERTY = 3
# IUIAutomationElement
_FIND_ALL_BUILD_CACHE = 8
_GET_CACHED_PROPERTY_VALUE = 12
_CACHED_CONTROL_TYPE = 53
_CACHED_NAME = 55
_CACHED_IS_ENABLED = 60
_CACHED_IS_PASSWORD = 67
_CACHED_BOUNDING_RECTANGLE = 75
# IUIAutomationElementArray
_ARRAY_LENGTH = 3
_ARRAY_GET_ELEMENT = 4

_TREE_SCOPE_DESCENDANTS = 4
_P_BOUNDING_RECTANGLE = 30001
_P_CONTROL_TYPE = 30003
_P_NAME = 30005
_P_IS_ENABLED = 30010
_P_IS_PASSWORD = 30019
_P_IS_OFFSCREEN = 30022
_P_VALUE = 30045
_VT_I4, _VT_BOOL, _VT_BSTR = 3, 11, 8

# Controls a person clicks or types into.
INTERACTIVE = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
    50007: "listitem", 50011: "menuitem", 50013: "radiobutton", 50015: "slider", 50019: "tabitem",
    50024: "treeitem", 50029: "dataitem", 50031: "splitbutton", 50030: "document",
}
_ALWAYS_LISTED = {"edit", "combobox", "document"}  # listed even without a name: they take text
MAX_READ = 600  # elements read before filtering; a page with more is truncated


def _variant(vt: int, value: int) -> _VARIANT:
    v = _VARIANT()
    v.vt, v.lo = vt, value & 0xFFFFFFFFFFFFFFFF
    return v


def _out(fn, *args) -> int | None:
    p = ctypes.c_void_p()
    hr = fn(*args, ctypes.byref(p))
    return p.value if hr >= 0 and p.value else None


def _cached_value(el: int) -> str:
    v = _VARIANT()
    hr = _method(el, _GET_CACHED_PROPERTY_VALUE, ctypes.c_int, ctypes.POINTER(_VARIANT))(el, _P_VALUE, ctypes.byref(v))
    try:
        if hr < 0 or v.vt != _VT_BSTR or not v.lo:
            return ""
        oleaut32 = ctypes.windll.oleaut32
        oleaut32.SysStringLen.argtypes = [ctypes.c_void_p]
        return ctypes.wstring_at(v.lo, min(oleaut32.SysStringLen(v.lo), 400))
    finally:
        ctypes.windll.oleaut32.VariantClear(ctypes.byref(v))


def _cached_rect(el: int) -> tuple[int, int, int, int] | None:
    r = wintypes.RECT()
    hr = _method(el, _CACHED_BOUNDING_RECTANGLE, ctypes.POINTER(wintypes.RECT))(el, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom) if hr >= 0 else None


def read_elements(hwnd: int, limit: int = MAX_READ, onscreen_only: bool = True) -> list[dict]:
    """The interactive, on-screen controls of window hwnd: role, name, value,
    enabled, password and the global rectangle, in tree (reading) order."""

    def run(uia: int) -> list[dict]:
        held: list[int] = []  # COM objects to release, whatever happens

        def keep(p):
            if p:
                held.append(p)
            return p

        try:
            root = keep(_out(_method(uia, _ELEMENT_FROM_HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                             uia, hwnd))
            cache = keep(_out(_method(uia, _CREATE_CACHE_REQUEST, ctypes.POINTER(ctypes.c_void_p)), uia))
            if not root or not cache:
                return []
            add = _method(cache, _CR_ADD_PROPERTY, ctypes.c_int)
            for prop in (_P_CONTROL_TYPE, _P_NAME, _P_BOUNDING_RECTANGLE, _P_IS_ENABLED, _P_IS_PASSWORD, _P_VALUE):
                add(cache, prop)
            prop_cond = _method(uia, _CREATE_PROPERTY_CONDITION, ctypes.c_int, _VARIANT,
                                ctypes.POINTER(ctypes.c_void_p))
            either = _method(uia, _CREATE_OR_CONDITION, ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_void_p))
            cond = None
            for ct in INTERACTIVE:
                c = keep(_out(prop_cond, uia, _P_CONTROL_TYPE, _variant(_VT_I4, ct)))
                cond = c if cond is None else keep(_out(either, uia, cond, c))
            if onscreen_only:
                onscreen = keep(_out(prop_cond, uia, _P_IS_OFFSCREEN, _variant(_VT_BOOL, 0)))
                both = _method(uia, _CREATE_AND_CONDITION, ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_void_p))
                cond = keep(_out(both, uia, cond, onscreen)) if cond and onscreen else None
            if not cond:
                return []
            arr = keep(_out(_method(root, _FIND_ALL_BUILD_CACHE, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_void_p)),
                            root, _TREE_SCOPE_DESCENDANTS, cond, cache))
            if not arr:
                return []
            n = _get_int(arr, _ARRAY_LENGTH) or 0
            get = _method(arr, _ARRAY_GET_ELEMENT, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
            out = []
            for i in range(min(n, limit)):
                el = _out(get, arr, i)
                if not el:
                    continue
                try:
                    rect = _cached_rect(el)
                    role = INTERACTIVE.get(_get_int(el, _CACHED_CONTROL_TYPE) or 0)
                    if rect is None or role is None:
                        continue
                    password = bool(_get_int(el, _CACHED_IS_PASSWORD))
                    out.append({
                        "role": role, "name": _get_bstr(el, _CACHED_NAME),
                        "value": "" if password else _cached_value(el),
                        "enabled": _get_int(el, _CACHED_IS_ENABLED) != 0, "password": password, "rect": rect,
                    })
                finally:
                    _release(el)
            return out
        finally:
            for p in reversed(held):
                _release(p)

    try:
        return _with_uia(run) or []
    except OSError:  # includes access violations, which ctypes turns into OSError on Windows
        return []


def build_table(raw: list[dict], mapping: Mapping, frame_seq: int, window: tuple[int, int, int, int] | None = None,
                table_id: str = LOCAL_TABLE_PREFIX) -> ElementTable:
    """A prompt table from read_elements() output, in screenshot pixels.

    Kept: elements whose centre is on the screenshot (and inside the front
    window, when given), with a name unless they take text, without
    duplicates, at most MAX_ELEMENTS. A document covering most of the window
    (a whole web page) is left out: pressing its centre means nothing."""
    out: dict[int, dict] = {}
    seen: set[tuple] = set()
    truncated = False
    area = mapping.shot_w * mapping.shot_h
    for e in raw:
        l, t, r, b = e["rect"]
        if r <= l or b <= t:
            continue
        cx, cy = (l + r) / 2, (t + b) / 2
        if window is not None and not (window[0] <= cx < window[2] and window[1] <= cy < window[3]):
            continue
        if mapping.to_shot(cx, cy) is None:
            continue
        box = mapping.rect_to_shot(l, t, r, b)
        if box is None:
            continue
        x1, y1, x2, y2 = box
        w, h = max(1, x2 - x1), max(1, y2 - y1)
        role, name = e["role"], _clean_text(e.get("name")) or ""
        if role == "document" and w * h > 0.4 * area:
            continue
        if not name and role not in _ALWAYS_LISTED:
            continue
        key = (role, name, x1, y1, w, h)
        if key in seen:
            continue
        seen.add(key)
        if len(out) >= MAX_ELEMENTS:
            truncated = True
            break
        el: dict = {"role": role, "x": x1, "y": y1, "w": w, "h": h}
        if name:
            el["title"] = name
        value = _clean_text(e.get("value"))
        if value and not e.get("password"):
            el["value"] = value
        if e.get("password"):
            el["placeholder"] = "password field"
        if e.get("enabled") is False:
            el["enabled"] = False
        out[len(out) + 1] = el
    truncated = truncated or len(raw) >= MAX_READ
    return ElementTable(table_id, frame_seq, mapping.shot_w, mapping.shot_h, out, truncated=truncated)


class WinElementSource:
    """Stands in for elements.ElementStore on Windows: reads the window in
    front for the frame the planner is about to see."""

    _ids = itertools.count(1)
    local = True  # the brain passes the frame and skips it in dry runs

    def __init__(self, front, read=read_elements, timeout_s: float = READ_TIMEOUT_S, own_pid: int | None = None):
        self.front = front  # front(with_focus) -> FrontInfo | None
        self.read = read
        self.timeout_s = timeout_s
        self.own_pid = own_pid
        self.latest: ElementTable | None = None
        self.received = 0
        self.last_ms = 0.0

    async def wait_for(self, seq: int, width: int, height: int, timeout: float | None = None, *, frame=None):
        """A table for this frame, or None (nothing readable in time)."""
        if frame is None or frame.display is None:
            return None
        mapping = Mapping.for_frame(frame)

        def read():
            t0 = time.perf_counter()
            info = self.front(False)
            if info is None or not info.hwnd or (self.own_pid is not None and info.pid == self.own_pid):
                return None
            raw = self.read(info.hwnd)
            self.last_ms = (time.perf_counter() - t0) * 1000
            return build_table(raw, mapping, seq, window=info.rect, table_id=f"{LOCAL_TABLE_PREFIX}{next(self._ids)}")

        try:
            table = await asyncio.wait_for(asyncio.to_thread(read), timeout or self.timeout_s)
        except Exception:  # timeout included: the turn goes on with coordinates
            return None
        if table is not None and len(table):
            self.latest = table
            self.received += 1
            return table
        return None

    def for_frame(self, width: int, height: int) -> ElementTable | None:
        t = self.latest
        return t if t is not None and t.fits(width, height) else None

    def clear(self) -> None:
        self.latest = None
