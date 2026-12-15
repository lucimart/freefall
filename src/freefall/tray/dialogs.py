"""Small topmost dialogs for the tray app (tkinter, from the standard library).

Each dialog runs in its own short-lived Tk root on the calling thread, so call
them from a worker thread (asyncio.to_thread), never from the event loop.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

ORANGE = "#FF5A1F"


def _root(title: str) -> tk.Tk:
    root = tk.Tk()
    root.title(title)
    root.attributes("-topmost", True)
    root.resizable(False, False)
    try:
        ttk.Style(root).theme_use("vista")
    except tk.TclError:
        pass
    return root


def _center(root: tk.Tk) -> None:
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 3
    root.geometry(f"+{x}+{y}")
    root.lift()
    root.focus_force()


def ask_text(title: str = "Freefall", prompt: str = "What should Freefall do?") -> str | None:
    """One-line task entry. Returns the text, or None if cancelled."""
    root = _root(title)
    result: dict[str, str | None] = {"text": None}
    frame = ttk.Frame(root, padding=14)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=prompt).pack(anchor="w")
    entry = ttk.Entry(frame, width=56)
    entry.pack(fill="x", pady=(6, 10))
    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e")

    def ok(_=None):
        result["text"] = entry.get().strip() or None
        root.destroy()

    ttk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Run", command=ok).pack(side="right", padx=(0, 6))
    root.bind("<Return>", ok)
    root.bind("<Escape>", lambda _: root.destroy())
    _center(root)
    entry.focus_set()
    root.mainloop()
    return result["text"]


def ask_yes_no(title: str, text: str, yes: str = "Allow", no: str = "Cancel", timeout_s: float = 60.0) -> bool:
    """Yes/No with a countdown; no answer in time counts as No."""
    root = _root(title)
    answer = {"yes": False}
    left = {"s": int(timeout_s)}
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=text, wraplength=420, justify="left").pack(anchor="w")
    hint = ttk.Label(frame, foreground="#666")
    hint.pack(anchor="w", pady=(8, 10))
    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e")

    def choose(value: bool):
        answer["yes"] = value
        root.destroy()

    ttk.Button(buttons, text=no, command=lambda: choose(False)).pack(side="right")
    ttk.Button(buttons, text=yes, command=lambda: choose(True)).pack(side="right", padx=(0, 6))
    root.bind("<Escape>", lambda _: choose(False))
    root.protocol("WM_DELETE_WINDOW", lambda: choose(False))

    def tick():
        if left["s"] <= 0:
            choose(False)
            return
        hint.configure(text=f"{no} in {left['s']} s if there is no answer")
        left["s"] -= 1
        root.after(1000, tick)

    tick()
    _center(root)
    root.mainloop()
    return answer["yes"]


def show_info(title: str, text: str) -> None:
    root = _root(title)
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=text, wraplength=460, justify="left").pack(anchor="w", pady=(0, 10))
    ttk.Button(frame, text="OK", command=root.destroy).pack(anchor="e")
    root.bind("<Return>", lambda _: root.destroy())
    root.bind("<Escape>", lambda _: root.destroy())
    _center(root)
    root.mainloop()
