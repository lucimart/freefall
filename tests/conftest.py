"""Tests never touch the real desktop or the user's own Freefall data.

On Windows the companion overlay is a real window on the user's screen, and
the tray keeps its conversation history in %LOCALAPPDATA%: a test run while
the user is at the computer must show nothing and change nothing of theirs.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_real_desktop(monkeypatch, tmp_path_factory):
    import freefall.overlay as overlay

    monkeypatch.setattr(overlay, "make_overlay", lambda enabled=True: overlay.NullOverlay())
    try:
        from freefall.tray import dialogs
    except ImportError:  # no tkinter
        dialogs = None
    if dialogs is not None:
        def no_dialog(*a, **k):
            pytest.fail("a test opened a real dialog on the user's screen")

        for name in ("ask_text", "ask_yes_no", "show_info"):
            monkeypatch.setattr(dialogs, name, no_dialog)  # a test may still patch its own fake
    try:
        import freefall.tray.app as tray_app
    except ImportError:  # tray extras not installed
        return
    data = tmp_path_factory.mktemp("freefall-data")
    monkeypatch.setattr(tray_app, "_data_dir", lambda: data)
