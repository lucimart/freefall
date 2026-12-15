"""Draw one companion frame with Pillow. Pure, unit tested on any OS.

render(pose, scale, bounds) returns an RGBA image and the global screen
position of its top-left corner; the OS window shows exactly that image.
"""
from __future__ import annotations

import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .model import Pose

ORANGE = (255, 90, 31)
COLORS = {
    "idle": ORANGE, "listening": ORANGE, "thinking": ORANGE, "working": ORANGE,
    "paused": (245, 165, 36), "error": (229, 72, 77), "done": (48, 164, 108), "stopped": (139, 141, 152),
}
BORDERS = {"confirm": (245, 165, 36), "error": (229, 72, 77), "done": (48, 164, 108)}
SS = 3  # supersampling for anti-aliased shapes
SPRITE = 72  # sprite box edge at scale 1, pixels


@lru_cache(maxsize=8)
def _font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeui.ttf", "SegoeUI.ttf", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=32)
def _glow(color: tuple[int, int, int], radius: int, alpha: int) -> Image.Image:
    size = radius * 4
    im = Image.new("RGBA", (size, size), color + (0,))
    ImageDraw.Draw(im).ellipse((radius, radius, 3 * radius, 3 * radius), fill=color + (alpha,))
    return im.filter(ImageFilter.GaussianBlur(radius * 0.6))


@lru_cache(maxsize=64)
def _dot(radius: int, alpha: int) -> Image.Image:
    size = radius * 2 + 4
    big = Image.new("RGBA", (size * SS, size * SS), ORANGE + (0,))
    ImageDraw.Draw(big).ellipse((2 * SS, 2 * SS, (2 + 2 * radius) * SS, (2 + 2 * radius) * SS), fill=ORANGE + (alpha,))
    return big.resize((size, size), Image.LANCZOS)


def _sprite(state: str, t: float, scale: float) -> Image.Image:
    """The companion itself, centred in a SPRITE*scale box."""
    edge = max(int(SPRITE * scale), 24)
    big = Image.new("RGBA", (edge * SS, edge * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = edge * SS / 2
    u = scale * SS
    color = COLORS[state]

    def circle(r, **kw):
        d.ellipse((c - r, c - r, c + r, c + r), **kw)

    if state == "listening":
        for offset in (0.0, 0.5):
            phase = (t * 1.1 + offset) % 1.0
            r = (10 + 16 * phase) * u
            circle(r, outline=color + (int(190 * (1 - phase)),), width=max(int(2 * u), 1))
    elif state == "thinking":
        r = 15 * u
        circle(r, outline=color + (45,), width=max(int(2 * u), 1))
        start = (t * 400) % 360
        d.arc((c - r, c - r, c + r, c + r), start, start + 110, fill=color + (230,), width=max(int(2.6 * u), 1))

    core = 8.0
    if state == "working":
        core = 8.5 + 0.8 * math.sin(t * 9)
    elif state in ("done", "error", "paused", "stopped"):
        core = 10.0
    circle((core + 2.2) * u, fill=(255, 255, 255, 245))
    circle(core * u, fill=color + (255,))

    w = max(int(2 * u), 1)
    if state == "done":
        d.line([(c - 4.5 * u, c + 0.2 * u), (c - 1.2 * u, c + 3.4 * u), (c + 4.8 * u, c - 3.4 * u)],
               fill=(255, 255, 255, 255), width=w, joint="curve")
    elif state == "error":
        d.line([(c, c - 5 * u), (c, c + 1.2 * u)], fill=(255, 255, 255, 255), width=w)
        d.ellipse((c - 1.3 * u, c + 3 * u, c + 1.3 * u, c + 5.6 * u), fill=(255, 255, 255, 255))
    elif state == "paused":
        for dx in (-2.6, 2.6):
            d.rectangle((c + (dx - 1.1) * u, c - 4 * u, c + (dx + 1.1) * u, c + 4 * u), fill=(255, 255, 255, 255))
    elif state == "stopped":
        d.rectangle((c - 3.5 * u, c - 3.5 * u, c + 3.5 * u, c + 3.5 * u), fill=(255, 255, 255, 255))

    sprite = big.resize((edge, edge), Image.LANCZOS)
    glow_r = max(int(12 * scale), 4)
    glow = _glow(color, glow_r, 110 if state in ("working", "thinking") else 70)
    out = Image.new("RGBA", (edge, edge), (0, 0, 0, 0))
    out.alpha_composite(glow, ((edge - glow.width) // 2, (edge - glow.height) // 2))
    out.alpha_composite(sprite)
    return out


def _wrap(text: str, font, max_w: float, max_lines: int = 3) -> list[str]:
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if font.getlength(trial) <= max_w or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,; ") + "…"
    return lines or [""]


def _bubble(text: str, style: str, scale: float) -> Image.Image:
    font = _font(max(int(13 * scale), 9))
    pad_x, pad_y, gap = 11 * scale, 7 * scale, 3 * scale
    if style == "confirm":
        text = f"Confirm in the terminal: {text}"
    lines = _wrap(text, font, 340 * scale)
    asc, desc = font.getmetrics()
    line_h = asc + desc
    w = int(max(font.getlength(s) for s in lines) + 2 * pad_x)
    h = int(len(lines) * line_h + (len(lines) - 1) * gap + 2 * pad_y)
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    border = BORDERS.get(style)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, w * SS - 1, h * SS - 1), radius=int(10 * scale * SS), fill=(24, 24, 27, 238),
        outline=border + (255,) if border else None, width=int(1.6 * scale * SS) if border else 0,
    )
    im = big.resize((w, h), Image.LANCZOS)
    d = ImageDraw.Draw(im)
    y = pad_y
    for s in lines:
        d.text((pad_x, y), s, font=font, fill=(255, 255, 255, 255))
        y += line_h + gap
    return im


def render(pose: Pose, scale: float = 1.0, bounds: tuple[int, int, int, int] | None = None):
    """(RGBA image, left, top) for one frame. `bounds` = (left, top, right, bottom)
    of the screen the companion is on, used to keep the bubble on screen."""
    parts: list[tuple[Image.Image, int, int]] = []  # (image, global left, global top)

    for x, y, age in pose.trail:
        r = max(int(7 * scale * (1 - 0.6 * age)), 1)
        dot = _dot(r, int(190 * (1 - age)))
        parts.append((dot, int(x - dot.width / 2), int(y - dot.height / 2)))

    if pose.target is not None and pose.state == "working":
        ring_r = int(13 * scale)
        size = ring_r * 2 + 4
        big = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
        a = int(200 * max(0.0, 1 - pose.t / 1.5))
        if a > 0:
            ImageDraw.Draw(big).ellipse((2 * SS, 2 * SS, (size - 2) * SS, (size - 2) * SS),
                                        outline=ORANGE + (a,), width=int(2 * scale * SS))
            ring = big.resize((size, size), Image.LANCZOS)
            parts.append((ring, int(pose.target[0] - size / 2), int(pose.target[1] - size / 2)))

    sprite = _sprite(pose.state, pose.t, scale)
    parts.append((sprite, int(pose.x - sprite.width / 2), int(pose.y - sprite.height / 2)))

    if pose.bubble is not None and pose.bubble.text:
        b = _bubble(pose.bubble.text, pose.bubble.style, scale)
        bx, by = int(pose.x + 16 * scale), int(pose.y + 12 * scale)
        if bounds is not None:
            left, top, right, bottom = bounds
            if bx + b.width > right:
                bx = int(pose.x - 16 * scale - b.width)
            if by + b.height > bottom:
                by = int(pose.y - 12 * scale - b.height)
            bx, by = max(bx, left), max(by, top)
        parts.append((b, bx, by))

    left = min(p[1] for p in parts)
    top = min(p[2] for p in parts)
    right = max(p[1] + p[0].width for p in parts)
    bottom = max(p[2] + p[0].height for p in parts)
    canvas = Image.new("RGBA", (right - left, bottom - top), (0, 0, 0, 0))
    for im, x, y in parts:
        canvas.alpha_composite(im, (x - left, y - top))
    return canvas, left, top
