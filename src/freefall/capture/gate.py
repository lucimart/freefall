"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""
from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


def changed_pixels(a: Image.Image, b: Image.Image, width: int = 640, delta: int = 24,
                   ignore_bottom: float = 0.06) -> int:
    """How many pixels differ by more than `delta` (0..255 gray) between two
    screenshots scaled to `width`. Finer than the change gate's thumbnail, so
    a few typed characters count. The bottom strip (taskbar clock) is left
    out: a minute ticking over is not a reaction to an action."""
    h = max(1, round(a.height * width / max(1, a.width)))
    ga = a.convert("L").resize((width, h), Image.Resampling.BILINEAR)
    gb = b.convert("L").resize((width, h), Image.Resampling.BILINEAR)
    keep = max(1, h - round(h * ignore_bottom))
    d = ImageChops.difference(ga, gb).crop((0, 0, width, keep))
    return sum(d.point(lambda v: 255 if v > delta else 0).histogram()[255:])


def decode_jpeg(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.last_thumb: Image.Image | None = None
        self.last_kept_t: float | None = None

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        th = thumbnail(img)
        score = diff_score(self.last_thumb, th)
        changed = score >= self.threshold
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_kept_t = t
        return keep, changed, score
