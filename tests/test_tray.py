"""Tray app push-to-talk logic with fakes: no microphone, no window, no model."""
import asyncio
import sys

import pytest

from freefall.audio.stt import FakeSTT, make_stt
from freefall.config import Config
from freefall.overlay import NullOverlay
from freefall.tray.app import Recorder, TrayApp


class FakeStream:
    def __init__(self, cb, seconds=1.0):
        self.cb, self.seconds, self.closed = cb, seconds, False

    def start(self):
        n = int(16000 * self.seconds)
        self.cb(b"\x01\x00" * n, n, None, None)

    def stop(self):
        pass

    def close(self):
        self.closed = True


class RecordingOverlay(NullOverlay):
    def __init__(self):
        self.calls = []

    def state(self, state, text=None):
        self.calls.append((state, text))

    def say(self, text):
        self.calls.append(("say", text))


def _app(seconds=1.0, stt_text="open calculator"):
    app = TrayApp("fake:demo", "local", "fake:x")
    app.overlay = RecordingOverlay()
    app.recorder = Recorder(stream_factory=lambda cb: FakeStream(cb, seconds))
    app.stt = FakeSTT(stt_text)
    app.stt_ready.set()
    submitted = []
    app._submit = submitted.append
    return app, submitted


def test_recorder_returns_what_the_stream_gave_and_closes_it():
    streams = []

    def factory(cb):
        streams.append(FakeStream(cb, 0.5))
        return streams[-1]

    rec = Recorder(stream_factory=factory)
    rec.start()
    assert rec.recording
    pcm = rec.stop()
    assert not rec.recording and streams[0].closed
    assert rec.seconds(pcm) == pytest.approx(0.5)


def test_hold_speak_release_submits_the_transcript():
    async def go():
        app, submitted = _app()
        app._ptt_down()
        assert ("listening", None) in app.overlay.calls
        app._ptt_up()
        await asyncio.sleep(0.05)
        return submitted

    assert asyncio.run(go()) == ["open calculator"]


def test_a_tap_is_ignored():
    async def go():
        app, submitted = _app(seconds=0.1)
        app._ptt_down()
        app._ptt_up()
        await asyncio.sleep(0.05)
        return app, submitted

    app, submitted = asyncio.run(go())
    assert submitted == [] and app.overlay.calls[-1] == ("idle", None)


def test_silence_is_not_a_task():
    async def go():
        app, submitted = _app(stt_text="")
        app._ptt_down()
        app._ptt_up()
        await asyncio.sleep(0.05)
        return app, submitted

    app, submitted = asyncio.run(go())
    assert submitted == [] and app.overlay.calls[-1] == ("idle", "I didn't catch that")


def test_push_to_talk_stops_the_running_task():
    from freefall.safety import KillSwitch

    async def go():
        app, _ = _app()
        app.killswitch = KillSwitch()
        app.task = asyncio.ensure_future(asyncio.sleep(10))
        app._ptt_down()
        app.task.cancel()
        return app.killswitch

    ks = asyncio.run(go())
    assert ks.stopped and ks.reason == "push to talk"


DEVICES = [
    {"name": "Microsoft Sound Mapper - Input", "max_input_channels": 2, "hostapi": 0},
    {"name": "Microphone (Steam Streaming Mic", "max_input_channels": 8, "hostapi": 0},
    {"name": "Headset (OnePlus Buds 4)", "max_input_channels": 1, "hostapi": 0},
    {"name": "Speakers", "max_input_channels": 0, "hostapi": 0},
    {"name": "Microphone (Virtual Desktop Audio)", "max_input_channels": 1, "hostapi": 1},
]


def test_a_virtual_default_microphone_is_skipped_for_a_real_one():
    from freefall.tray.app import pick_microphone

    assert pick_microphone(DEVICES, 1) == 2
    assert pick_microphone(DEVICES, 2) == 2
    assert pick_microphone(DEVICES, 1, wanted="virtual desktop") == 4  # the user's choice wins
    assert pick_microphone(DEVICES[:2], 1) is None


def test_whisper_spec_builds_a_local_stt_without_loading_it():
    stt = make_stt("whisper:small", Config())
    assert stt.name == "whisper:small" and stt._model is None


@pytest.mark.skipif(sys.platform != "win32", reason="tray icon files are Windows-only")
def test_tray_icons_are_written_once(tmp_path):
    from freefall.tray.win_tray import icon_file

    path = icon_file("listening", tmp_path)
    assert path.exists() and path.stat().st_size > 0
    assert icon_file("listening", tmp_path) == path
