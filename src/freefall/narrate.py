"""The spoken reply: a second, fast model call that tells the user what
happened the way a person sitting next to them would.

The planner's own summary is written for the loop ("verified complete by
step_done (p=0.92)..."). The narrator gets the request, what was done, how it
ended, the last screenshot and the recent conversation, and answers with one
or two short sentences that lead with what the user cares about.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Sequence

from .providers.base import Message

NARRATOR_PROMPT = """You are the voice of a personal assistant that has just operated the user's computer for them. You speak to the user out loud, like a helpful person sitting next to them.

Write what you would say now:
- In the language of the user's request (Spanish request: Spanish reply).
- One or two short sentences, at most about 30 words. It will be read aloud: no markdown, no lists, no emojis, no quotes around values.
- Lead with what the user cares about: the answer or the outcome. If they asked for a value, read it from the screenshot and say it, rounded sensibly for speech. Do not narrate the steps unless a step matters to them.
- Never mention internals: turns, steps, verification, probabilities, commands, coordinates, models, "the screenshot".
- Sound positive and natural, without fillers like "¡Claro!" or "Certainly".
- If it did not work, say plainly what happened and the single most useful next thing.
- Judge the result against the request, not against the agent's note: if what was done does not really fulfil it (a title sent instead of the content, the wrong place or person, a guess), say so honestly instead of claiming success.
- Offer options to continue only when they clearly matter here: the request was ambiguous, the result is partial, or there is an obvious next step they would likely want. Otherwise offer nothing.
- Earlier exchanges are context only: do not repeat them.
- If the user has already been told everything (see "Already said"), reply with nothing but a dash: -"""

MAX_WORDS = 45


@dataclass
class RunStory:
    request: str
    status: str
    summary: str = ""
    said: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    error: str | None = None
    history: list[tuple[str, str]] = field(default_factory=list)  # (request, reply) of earlier tasks

    def as_text(self) -> str:
        parts = [f"User's request: {self.request}"]
        if self.history:
            parts.append("Earlier in this conversation:\n" + "\n".join(
                f"- user: {q}\n  you: {a}" for q, a in self.history[-4:]))
        parts.append("What was done: " + ("; ".join(self.actions[-12:]) if self.actions else "nothing"))
        parts.append(f"How it ended: {_STATUS.get(self.status, self.status)}")
        if self.summary:
            parts.append(f"Agent's note: {self.summary}")
        if self.error == "missing_content":
            parts.append("Problem: the request needs content the user has not given (for example what the "
                         "list or message should say). Nothing was written or sent. Ask for it in one short question.")
        elif self.error:
            parts.append(f"Problem: {self.error}")
        if self.said:
            parts.append("Already said to the user: " + " | ".join(self.said[-3:]))
        return "\n".join(parts)


_STATUS = {
    "done": "finished",
    "asked": "the agent asked the user something",
    "unverified": "actions were done but the result could not be confirmed on screen",
    "max_turns": "gave up after several attempts without finishing",
    "stuck": "stopped because its clicks and keys changed nothing on screen",
    "timeout": "ran out of time",
    "error": "failed with an error",
    "stopped": "stopped by the user",
}


def clean(text: str) -> str:
    text = re.sub(r"[*_`#>\"]+", "", text or "").strip()
    text = re.sub(r"\s+", " ", text)
    words = text.split(" ")
    if len(words) > MAX_WORDS:  # a runaway reply: keep whole sentences that fit
        cut = " ".join(words[:MAX_WORDS])
        end = max(cut.rfind("."), cut.rfind("?"), cut.rfind("!"))
        text = cut[: end + 1] if end > 20 else cut
    return text


async def narrate(provider, story: RunStory, frame=None, *, timeout_s: float = 4.0,
                  max_tokens: int = 120) -> str | None:
    """The sentence to speak, "" when nothing needs saying, None on failure."""
    images: Sequence = [frame] if frame is not None and getattr(provider, "supports_images", False) else []
    messages = [Message("system", NARRATOR_PROMPT), Message("user", story.as_text())]

    async def collect() -> str:
        chunks = []
        async for piece in provider.stream(messages, images=images, max_tokens=max_tokens):
            chunks.append(piece)
        return "".join(chunks)

    try:
        text = await asyncio.wait_for(collect(), timeout_s)
    except Exception:
        return None
    text = clean(text)
    return "" if text in ("", "-") else text
