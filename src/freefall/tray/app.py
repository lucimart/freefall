"""Freefall tray app for Windows: hold Ctrl+Space, speak, let go.

One process: the notification-area icon and push-to-talk hotkey (win_tray),
the on-screen companion (overlay), local speech-to-text, and the same agent
run as `freefall run` for each request. The microphone is open only while the
hotkey is held. Pressing it during a task stops that task first.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

MIN_UTTERANCE_S = 0.35
MAX_UTTERANCE_S = 30.0


VIRTUAL_MICS = ("steam streaming", "virtual desktop", "vdvad", "sound mapper", "primary sound capture",
                "stereo mix", "voicemeeter", "cable output", "nvidia broadcast")


def pick_microphone(devices: list[dict], default_index: int | None, wanted: str | None = None) -> int | None:
    """Index of the microphone to record from.

    `wanted` (FREEFALL_MIC) is a name substring and wins. Otherwise the
    Windows default, unless it is a virtual device that records silence
    (Steam Streaming Microphone, Virtual Desktop Audio, ...): then the first
    real input. None = let the audio library choose.
    """
    inputs = [(i, d) for i, d in enumerate(devices) if d.get("max_input_channels", 0) > 0]

    def virtual(d):
        name = d["name"].lower()
        return any(v in name for v in VIRTUAL_MICS)

    if wanted:
        for i, d in inputs:
            if wanted.lower() in d["name"].lower():
                return i
    if default_index is not None and default_index >= 0:
        if not virtual(devices[default_index]):
            return default_index
        api = devices[default_index].get("hostapi")
        same_api = [i for i, d in inputs if d.get("hostapi") == api and not virtual(d)]
        if same_api:
            return same_api[0]
    real = [i for i, d in inputs if not virtual(d)]
    return real[0] if real else None


class Recorder:
    """Microphone to PCM16 mono while recording. `stream_factory` is for tests."""

    def __init__(self, rate: int = 16000, stream_factory=None):
        self.rate = rate
        self.device_name = "test" if stream_factory else None
        self._device = None
        self._chunks: list[bytes] = []
        self._stream = None
        self._started = 0.0
        self._factory = stream_factory or self._sounddevice_stream

    def _resolve_device(self):
        import sounddevice as sd

        if self.device_name is None:
            devices = [dict(d) for d in sd.query_devices()]
            self._device = pick_microphone(devices, sd.default.device[0], os.environ.get("FREEFALL_MIC"))
            self.device_name = devices[self._device]["name"] if self._device is not None else "system default"
            print(f"microphone: {self.device_name}", flush=True)
        return self._device

    def _sounddevice_stream(self, callback):
        import sounddevice as sd

        device = self._resolve_device()
        try:
            return sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16", device=device,
                                     blocksize=self.rate * 30 // 1000, callback=callback)
        except sd.PortAudioError:
            # Some drivers refuse 16 kHz: record at the device's own rate (STT resamples).
            self.rate = int(sd.query_devices(device, "input")["default_samplerate"])
            return sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16", device=device,
                                     blocksize=self.rate * 30 // 1000, callback=callback)

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        if self._stream is not None:
            return
        self._chunks = []

        def cb(indata, frames, t, status):
            if time.monotonic() - self._started < MAX_UTTERANCE_S:
                self._chunks.append(bytes(indata))

        self._started = time.monotonic()
        self._stream = self._factory(cb)
        self._stream.start()

    def stop(self) -> bytes:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        return b"".join(self._chunks)

    def seconds(self, pcm: bytes) -> float:
        return len(pcm) / 2 / self.rate


def _data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "Freefall"


HISTORY_FILE = "history.bin"
HISTORY_MAX_AGE_S = 30 * 60  # a restart in the middle of a conversation keeps it; an old one is gone
HISTORY_KEEP = 6


def _seal(data: bytes) -> bytes:
    from . import dpapi

    return dpapi.protect(data)


def _unseal(data: bytes) -> bytes:
    from . import dpapi

    return dpapi.unprotect(data)


def drop_legacy_history(folder: Path) -> None:
    """66660b6 saved the conversation as plaintext history.json; a failed
    save can leave history.tmp behind. Neither is ever read again."""
    for name in ("history.json", "history.tmp"):
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass


def load_history(path: Path, now: float | None = None) -> list[tuple[str, str, str]]:
    """The recent conversation saved by the previous tray, if it is fresh.
    A stale or unreadable file is deleted."""
    import json

    now = time.time() if now is None else now
    try:
        data = json.loads(_unseal(path.read_bytes()).decode("utf-8"))
        if now - float(data["saved"]) <= HISTORY_MAX_AGE_S:
            return [(str(a), str(b), str(c)) for a, b, c in data["entries"]][-HISTORY_KEEP:]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        pass
    path.unlink(missing_ok=True)
    return []


def save_history(path: Path, history: list, now: float | None = None) -> None:
    """Requests, replies and typed text can hold anything the user said or
    wrote: secrets are masked and the file is DPAPI-encrypted to this user."""
    import json

    from ..agent_tools import mask_secrets

    entries = [[mask_secrets(str(x)) for x in h] for h in history[-HISTORY_KEEP:]]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = _seal(json.dumps({"saved": time.time() if now is None else now, "entries": entries},
                                ensure_ascii=False).encode("utf-8"))
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)
    except OSError:
        pass


class TrayApp:
    def __init__(self, provider: str, decider: str, stt: str, live: bool = False, tts: str | None = "piper"):
        self.provider, self.decider, self.stt_spec = provider, decider, stt
        self.live = live
        self.tts_spec = tts or "off"
        self.speak = self.tts_spec != "off"
        self.speaker = None
        # Recent (request, reply, typed text): context for the planner and the narrator.
        # Saved after each request, so a restart mid-conversation keeps it.
        self.history_path = _data_dir() / HISTORY_FILE
        drop_legacy_history(_data_dir())
        self.history: list[tuple[str, str, str]] = load_history(self.history_path)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.overlay = None
        self.tray = None
        self.stt = None
        self.stt_ready = threading.Event()
        self.recorder = Recorder()
        self.task: asyncio.Task | None = None
        self.killswitch = None
        self._quit: asyncio.Event | None = None

    # ------------------------------------------------------------ menu
    def _menu(self):
        from .win_tray import MenuItem

        hotkey = self.tray.hotkey_label if self.tray else ""
        return [
            MenuItem(f"Freefall: hold {hotkey} and speak" if hotkey else "Freefall", lambda: None, enabled=lambda: False),
            MenuItem(f"{self.provider}  ·  decider {self.decider}", lambda: None, enabled=lambda: False),
            MenuItem("", None),
            MenuItem("Ask by typing…", self._ask_typed),
            MenuItem("Stop the current task", self._stop_clicked, enabled=self._busy),
            MenuItem("", None),
            MenuItem("Dry-run (show the plan, click nothing)", lambda: self._set_live(False), checked=lambda: not self.live),
            MenuItem("Live (moves your mouse and keyboard)", lambda: self._set_live(True), checked=lambda: self.live),
            MenuItem("", None),
            MenuItem("Speak replies", self._toggle_speak, checked=lambda: self.speak,
                     enabled=lambda: self.speaker is not None),
            MenuItem("Open the log", lambda: os.startfile(_data_dir() / "tray.log")),
            MenuItem("Quit", self._quit_clicked),
        ]

    def _busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def _call(self, fn, *args) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(fn, *args)

    def _ask_typed(self) -> None:
        from .dialogs import ask_text

        text = ask_text()
        if text:
            self._call(self._submit, text)

    def _toggle_speak(self) -> None:
        self.speak = not self.speak
        if not self.speak and self.speaker is not None:
            self.speaker.stop()

    def _stop_clicked(self) -> None:
        self._call(self._stop_task, "stopped from the tray menu")

    def _quit_clicked(self) -> None:
        self._call(self._quit.set)

    def _set_live(self, live: bool) -> None:
        if live and not self.live:
            from .dialogs import ask_yes_no

            ok = ask_yes_no(
                "Freefall: Live mode",
                "In Live mode Freefall moves your mouse and types on this computer.\n\n"
                "Press Esc twice to stop it at any time. Touching the mouse or keyboard pauses it. "
                "It asks before sending, deleting, paying or entering passwords.",
                yes="Turn on Live", no="Keep Dry-run", timeout_s=60,
            )
            if not ok:
                return
        self.live = live
        self._call(self._refresh_tray)

    # ------------------------------------------------------------ state
    def _refresh_tray(self, state: str | None = None) -> None:
        if self.tray is None:
            return
        mode = "LIVE" if self.live else "dry-run"
        state = state or ("live" if self.live else "idle")
        self.tray.set_state(state, f"Freefall ({mode}) · hold {self.tray.hotkey_label} to talk")

    def _stop_task(self, reason: str) -> None:
        if self._busy() and self.killswitch is not None:
            self.killswitch.trigger(reason)

    # ------------------------------------------------------------ push to talk
    def _ptt_down(self) -> None:
        if self.recorder.recording:
            return
        if self.speaker is not None:
            self.speaker.stop()  # talking over it means: be quiet and listen
        self._stop_task("push to talk")
        if not self.stt_ready.is_set():
            self.overlay.state("thinking", "Loading speech recognition…")
        try:
            self.recorder.start()
        except Exception as exc:
            self.overlay.state("error", f"Microphone unavailable: {exc}"[:120])
            return
        self.overlay.state("listening")
        self._refresh_tray("listening")
        if hasattr(self.stt, "hotwords"):
            # Ready before the user lets go: reading windows and the Start
            # menu list takes from a few ms to a second (first time).
            threading.Thread(target=self._refresh_hotwords, name="stt-hotwords", daemon=True).start()

    def _refresh_hotwords(self) -> None:
        from ..audio import vocab

        try:
            words = vocab.current()
        except Exception as exc:  # a vocabulary is a hint, never a reason to fail
            print(f"hotwords unavailable: {type(exc).__name__}", flush=True)
            return
        if self.stt is not None and words != getattr(self.stt, "hotwords", None):
            self.stt.hotwords = words
            print(f"hotwords: {words}", flush=True)

    def _ptt_up(self) -> None:
        if not self.recorder.recording:
            return
        pcm = self.recorder.stop()
        self._refresh_tray()
        if self.recorder.seconds(pcm) < MIN_UTTERANCE_S:
            self.overlay.state("idle")
            return
        asyncio.ensure_future(self._transcribe_and_run(pcm))

    async def _transcribe_and_run(self, pcm: bytes) -> None:
        self.overlay.state("thinking")
        try:
            await asyncio.to_thread(self.stt_ready.wait, 180)
            text = await self.stt.transcribe(pcm, self.recorder.rate)
        except Exception as exc:
            print(f"speech-to-text failed: {exc}", flush=True)
            self.overlay.state("error", f"Speech-to-text failed: {exc}"[:120])
            return
        print(f"heard ({getattr(self.stt, 'last_ms', 0):.0f} ms): {text!r}", flush=True)
        if not text or len(text.strip(" .,!?¿¡")) < 2:
            self.overlay.state("idle", "I didn't catch that")
            return
        self._submit(text)

    # ------------------------------------------------------------ tasks
    def _submit(self, text: str) -> None:
        previous = self.task
        self.task = asyncio.ensure_future(self._run_task(text, previous))

    async def _confirm(self, cmd, verdict) -> bool:
        from ..commands import describe_command
        from .dialogs import ask_yes_no

        target = 0
        if sys.platform == "win32":
            from ..act import focus_win

            target = focus_win.foreground()
        self.overlay.confirming = True
        try:
            ok = await asyncio.to_thread(
                ask_yes_no, "Freefall: confirm",
                f"Freefall wants to: {describe_command(cmd)}\n\nWhy it asks: {verdict.reason}",
            )
        finally:
            self.overlay.confirming = False
        # The dialog took the foreground; give it back before the confirmed
        # input runs, or the keys land in whatever window Windows picked.
        if ok and target and not await asyncio.to_thread(focus_win.restore, target):
            print("confirm: could not give focus back to the target window, skipping the action", flush=True)
            return False
        return ok

    async def _run_task(self, text: str, previous: asyncio.Task | None) -> None:
        from ..cli import _config_from_args, _run_async, build_parser
        from ..safety import KillSwitch

        if previous is not None and not previous.done():
            await asyncio.gather(previous, return_exceptions=True)
        argv = ["run", "--text", text, "--provider", self.provider, "--decider", self.decider, "--yes-live"]
        if self.live:
            argv.append("--live")
        args = build_parser().parse_args(argv)
        cfg = _config_from_args(args)
        cfg.dry_run = not self.live
        self.killswitch = KillSwitch()
        self.overlay.say(f"“{text}”")
        self._refresh_tray("working")
        print(f"\n=== task ({'LIVE' if self.live else 'dry-run'}): {text}", flush=True)
        try:
            code = await _run_async(args, cfg, overlay=self.overlay, killswitch=self.killswitch,
                                    confirm=self._confirm, speaker=self.speaker if self.speak else None,
                                    history=self.history)
            print(f"=== exit {code}", flush=True)
        except Exception as exc:
            print(f"=== task failed: {type(exc).__name__}: {exc}", flush=True)
            self.overlay.state("error", f"{type(exc).__name__}: {exc}"[:120])
        finally:
            save_history(self.history_path, self.history)
            self._refresh_tray()

    # ------------------------------------------------------------ main
    def _load_stt(self) -> None:
        from ..audio.stt import make_stt
        from ..audio.tts import make_speaker
        from ..config import Config

        if self.tts_spec != "off":
            speaker = make_speaker(self.tts_spec)
            if hasattr(speaker, "warm_up"):
                try:
                    speaker.warm_up()
                except Exception as exc:
                    print(f"tts warm-up failed: {exc}", flush=True)
            self.speaker = speaker
            print(f"spoken replies: {speaker.name}", flush=True)
        try:
            self.stt = make_stt(self.stt_spec, Config())
            if hasattr(self.stt, "preload"):
                self.stt.preload()
            if hasattr(self.stt, "hotwords"):
                self._refresh_hotwords()  # warms the Start menu list for the first utterance
            print(f"speech-to-text ready: {self.stt.name} ({getattr(self.stt, 'device', 'remote')})", flush=True)
        except Exception as exc:
            print(f"speech-to-text unavailable: {exc}", flush=True)
            if self.tray:
                self.tray.notify("Freefall", f"Speech-to-text unavailable: {exc}"[:250], warning=True)
        finally:
            self.stt_ready.set()

    async def run(self) -> int:
        from ..overlay import make_overlay
        from .win_tray import TrayIcon

        self.loop = asyncio.get_running_loop()
        self._quit = asyncio.Event()
        self.overlay = make_overlay(True)
        if self.overlay.error:
            print(f"overlay unavailable: {self.overlay.error}", flush=True)
        self.tray = TrayIcon(
            "Freefall", self._menu, on_click=self._ask_typed,
            on_ptt_down=lambda: self._call(self._ptt_down), on_ptt_up=lambda: self._call(self._ptt_up),
            icon_dir=_data_dir() / "icons",
        ).start()
        if self.tray.error:
            print(f"tray unavailable: {self.tray.error}", flush=True)
            self.overlay.close()
            return 2
        if self.tray.hotkey_error:
            self.tray.notify("Freefall", self.tray.hotkey_error, warning=True)
        threading.Thread(target=self._load_stt, name="stt-load", daemon=True).start()
        self._refresh_tray()
        hotkey = self.tray.hotkey_label or "the tray menu"
        self.tray.notify("Freefall is ready",
                         f"Hold {hotkey} and speak. Mode: {'LIVE' if self.live else 'dry-run'}. "
                         f"Right-click the icon for options.")
        print(f"tray ready: provider={self.provider} decider={self.decider} stt={self.stt_spec} "
              f"hotkey={self.tray.hotkey_label} live={self.live}", flush=True)
        try:
            await self._quit.wait()
        finally:
            if self.recorder.recording:
                self.recorder.stop()
            self._stop_task("quit")
            if self.task is not None:
                await asyncio.gather(self.task, return_exceptions=True)
            if self.speaker is not None:
                self.speaker.close()
            self.tray.stop()
            self.overlay.close()
        return 0


def open_log() -> Path:
    """pythonw has no console: send output to %LOCALAPPDATA%/Freefall/tray.log."""
    path = _data_dir() / "tray.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or not sys.stdout.isatty():
        log = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
        sys.stdout = sys.stderr = log
    return path
