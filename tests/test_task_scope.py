"""A run's planner context only carries its own task and notes, and a tray
confirmation gives the foreground back to the window the agent was using."""
import asyncio
import sys
import types

import pytest

from freefall.decide.fake import FakeDecider
from test_brain import make


def test_a_stale_active_task_and_its_notes_do_not_reach_a_new_run():
    brain, provider, _, _ = make('done "ok"\n')
    stale = brain.tasks.add("show me a dry run", activate=True)
    brain.tasks.note("Lista de la compra:\n- Leche\n- Huevos", stale.id)
    asyncio.run(brain.run("huevos, plátanos, brócoli"))
    ctx = provider.calls[0]["messages"][1].content
    assert brain.tasks.active().title == "huevos, plátanos, brócoli"
    assert "Leche" not in ctx
    assert "[active] show me a dry run" not in ctx


def test_a_task_the_caller_already_activated_is_not_duplicated():
    brain, _, _, _ = make('done "ok"\n')
    t = brain.tasks.add("abre la calculadora", activate=True)
    asyncio.run(brain.run("abre la calculadora"))
    assert [x.id for x in brain.tasks.list()] == [t.id]


@pytest.fixture
def tray(monkeypatch):
    from freefall.tray import app as tray_app
    from freefall.tray import dialogs

    calls = []
    fake = types.SimpleNamespace(foreground=lambda: 1234, restore=lambda hwnd: calls.append(hwnd) or True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "freefall.act.focus_win", fake)
    import freefall.act as act_pkg

    monkeypatch.setattr(act_pkg, "focus_win", fake, raising=False)
    monkeypatch.setattr(dialogs, "ask_yes_no", lambda *a, **k: True)
    self = types.SimpleNamespace(overlay=types.SimpleNamespace(confirming=False))
    cmd = types.SimpleNamespace(verb="type", args={"text": "a\nb"})
    verdict = types.SimpleNamespace(reason="multiline")
    return tray_app.TrayApp._confirm, self, cmd, verdict, fake, calls


def test_confirm_gives_the_foreground_back_to_the_target(tray, monkeypatch):
    confirm, self, cmd, verdict, _, calls = tray
    monkeypatch.setattr("freefall.commands.describe_command", lambda c: "type")
    assert asyncio.run(confirm(self, cmd, verdict)) is True
    assert calls == [1234]


def test_confirm_skips_the_action_when_focus_cannot_return(tray, monkeypatch):
    confirm, self, cmd, verdict, fake, _ = tray
    monkeypatch.setattr("freefall.commands.describe_command", lambda c: "type")
    fake.restore = lambda hwnd: False
    assert asyncio.run(confirm(self, cmd, verdict)) is False


def test_typing_the_same_text_twice_tells_the_planner_to_look_instead():
    script = 'click 10 10\ntype "101 dalmatians"\npress return\n'
    brain, provider, _, _ = make(script, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=3)
    asyncio.run(brain.run("busca 101 dalmatas"))
    contexts = [c["messages"][1].content for c in provider.calls]
    assert "typed '101 dalmatians'" not in contexts[1]
    assert "typed '101 dalmatians' 2 times" in contexts[2]