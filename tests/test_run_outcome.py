from types import SimpleNamespace

from freefall.cli import _failure_line, _overlay_result
from freefall.providers.openai_compatible import OpenAICompatibleProvider


def _result(status, turns=6, summary="", error=None):
    return SimpleNamespace(status=status, turns=turns, summary=summary, error=error)


class _Overlay:
    def __init__(self):
        self.states = []

    def state(self, name, text=None):
        self.states.append((name, text))

    def close(self, linger_s=0):
        pass


def test_failure_line_speaks_the_task_language():
    assert _failure_line(_result("max_turns"), spanish=True) == "No he podido terminarlo en 6 intentos."
    assert _failure_line(_result("max_turns"), spanish=False) == "I could not finish it in 6 turns."
    assert _failure_line(_result("done"), spanish=True) is None
    assert _failure_line(_result("stopped"), spanish=True) is None


def test_max_turns_is_shown_as_a_failure_not_idle():
    ov = _Overlay()
    _overlay_result(ov, _result("max_turns"), failure="No he podido terminarlo en 6 intentos.")
    assert ov.states == [("error", "No he podido terminarlo en 6 intentos.")]


def test_deepseek_thinking_is_off_by_default(monkeypatch):
    monkeypatch.delenv("FREEFALL_DEEPSEEK_THINKING", raising=False)
    ds = OpenAICompatibleProvider("deepseek-flash", "k", "https://api.deepseek.com/v1", vendor="deepseek")
    assert ds.payload([], [], 600)["thinking"] == {"type": "disabled"}
    monkeypatch.setenv("FREEFALL_DEEPSEEK_THINKING", "1")
    assert "thinking" not in ds.payload([], [], 600)
    other = OpenAICompatibleProvider("llama", None, "http://localhost:11434/v1")
    assert "thinking" not in other.payload([], [], 600)
