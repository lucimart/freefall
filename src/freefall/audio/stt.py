"""Pluggable speech-to-text. Specs:

  openai:<model>      OpenAI /v1/audio/transcriptions (e.g. gpt-4o-mini-transcribe)
  groq:<model>        any OpenAI-compatible transcription endpoint via base_urls
  openai-compatible:<model>  a local or self-hosted server; the key is optional
  gemini:<model>      Google Gemini generateContent with inline WAV audio
  whisper:<size>      faster-whisper on this machine, no key (the local-stt extra)
  fake:<text>         returns fixed text (tests)
"""
from __future__ import annotations

import base64
import io
import time
import wave
from typing import Protocol

import httpx

from ..config import Config, split_spec
from ..providers._http import _safe_error_text, client


class STT(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int) -> str: ...


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# Local OpenAI-compatible servers (LiteLLM, vLLM, faster-whisper-server, ...)
# often run without a key, like the openai-compatible planner provider.
KEYLESS_VENDORS = {"openai-compatible"}


class OpenAITranscription:
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "openai"):
        self.model = model
        self.vendor = vendor
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key and self.vendor not in KEYLESS_VENDORS:
            raise RuntimeError(f"no API key for STT {self.name}")
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/audio/transcriptions",
            headers={"authorization": f"Bearer {self._key}"} if self._key else {},
            data={"model": self.model, "response_format": "json"},
            files={"file": ("audio.wav", pcm_to_wav(pcm, rate), "audio/wav")},
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {resp.text[:200]}")
        return (resp.json().get("text") or "").strip()


class GeminiTranscription:
    _PROMPT = (
        "Transcribe this audio verbatim. Return only the spoken words, "
        "or an empty string if there is no speech."
    )

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = (model or "gemini-3.5-flash-lite").removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        audio_b64 = base64.b64encode(pcm_to_wav(pcm, rate)).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "audio/wav", "data": audio_b64}},
                        {"text": self._PROMPT},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self._key, "content-type": "application/json"},
            json=payload,
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {_safe_error_text(resp.content, 200)}")
        parts = [
            part.get("text", "")
            for cand in resp.json().get("candidates", [])
            for part in cand.get("content", {}).get("parts", [])
            if part.get("text") and not part.get("thought")
        ]
        return "".join(parts).strip()


class WhisperLocal:
    """faster-whisper on this machine: no key, audio never leaves it.

    `whisper:<size>` (tiny, base, small, medium, large-v3-turbo, ...). Uses the
    GPU when CUDA libraries are present, else the CPU with int8. The model
    loads on first use (or preload()); FREEFALL_STT_LANGUAGE=es skips
    language detection, which is unreliable on very short clips.
    """

    def __init__(self, model: str = "small", language: str | None = None):
        self.model_name = model or "small"
        self.language = language
        self.name = f"whisper:{self.model_name}"
        self.device = None
        self.last_ms = 0.0
        # Comma-separated words to expect (audio.vocab): app names Whisper
        # would otherwise mishear. Set by the caller before each utterance.
        self.hotwords = ""
        self._model = None
        self._lock = None

    def preload(self):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("local STT needs: pip install 'freefall[local-stt]'") from exc
        _add_cuda_dll_dirs()
        errors = []
        for device, compute in (("cuda", "float16"), ("cpu", "int8")):
            try:
                model = WhisperModel(self.model_name, device=device, compute_type=compute)
                # CUDA can load and still fail at the first encode (missing cuBLAS/cuDNN DLLs).
                list(model.transcribe(_silence(16000), language="en")[0])
                self._model, self.device = model, device
                return model
            except Exception as exc:  # noqa: BLE001 - try the next device
                errors.append(f"{device}: {exc}")
        raise RuntimeError("whisper could not start: " + "; ".join(errors))

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        import asyncio

        return await asyncio.to_thread(self._transcribe, pcm, rate)

    def _transcribe(self, pcm: bytes, rate: int) -> str:
        import numpy as np

        from .sources import resample

        model = self.preload()
        t0 = time.perf_counter()
        audio = np.frombuffer(resample(pcm, rate, 16000), dtype=np.int16).astype(np.float32) / 32768.0
        extra = {"hotwords": self.hotwords} if self.hotwords else {}
        segments, _ = model.transcribe(audio, language=self.language, beam_size=1, vad_filter=True,
                                       condition_on_previous_text=False, **extra)
        text = " ".join(s.text.strip() for s in segments).strip()
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text


def _add_cuda_dll_dirs() -> None:
    """Windows: let CTranslate2 find cuBLAS/cuDNN from the nvidia-*-cu12 wheels
    (the gpu-stt extra). They install DLLs under site-packages/nvidia/*/bin,
    which is not on the DLL search path."""
    import os
    import sys

    if sys.platform != "win32":
        return
    try:
        import nvidia
    except ImportError:
        return
    for root in getattr(nvidia, "__path__", []):
        for sub in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
            path = os.path.join(root, sub, "bin")
            if os.path.isdir(path):
                os.add_dll_directory(path)
                os.environ["PATH"] = path + os.pathsep + os.environ.get("PATH", "")


def _silence(n: int):
    import numpy as np

    return np.zeros(n, dtype=np.float32)


class FakeSTT:
    def __init__(self, text: str = ""):
        self.text = text
        self.name = "fake"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        # Partial transcripts grow with audio length, like a real recognizer.
        words = self.text.split()
        secs = len(pcm) / 2 / rate
        n = max(1, min(len(words), int(secs * 3)))
        return " ".join(words[:n])


def make_stt(spec: str, config: Config) -> STT:
    vendor, model = split_spec(spec)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor in {"openai", "groq", "openai-compatible"}:
        return OpenAITranscription(model, config.api_key(vendor), config.base_url(vendor), vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    if vendor in {"whisper", "local"}:
        import os

        return WhisperLocal(model or "small", os.environ.get("FREEFALL_STT_LANGUAGE") or None)
    raise ValueError(f"unknown STT {spec!r}")
