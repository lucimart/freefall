import asyncio

from freefall.narrate import NARRATOR_PROMPT, RunStory, clean, narrate


class _Provider:
    supports_images = True

    def __init__(self, reply, delay=0.0):
        self.reply, self.delay, self.calls = reply, delay, []

    async def stream(self, messages, *, images=(), max_tokens=0):
        self.calls.append((messages, list(images), max_tokens))
        await asyncio.sleep(self.delay)
        for word in self.reply.split(" "):
            yield word + " "


def _story(**kw):
    base = dict(request="Abre la calculadora y pon logaritmo 88.", status="done",
                summary="verified complete by step_done (p=0.92) without another planner turn",
                actions=['open "Calculator"', 'type "88"', "press l"])
    return RunStory(**(base | kw))


def test_story_hides_nothing_the_narrator_needs():
    text = _story(history=[("abre spotify", "Spotify abierto.")], said=["Abriendo"]).as_text()
    assert "logaritmo 88" in text and 'type "88"' in text and "finished" in text
    assert "abre spotify" in text and "Already said to the user: Abriendo" in text


def test_narrate_returns_the_spoken_line_and_sends_the_frame():
    p = _Provider("El logaritmo de 88 es uno coma noventa y cuatro.")
    frame = object()
    out = asyncio.run(narrate(p, _story(), frame))
    assert out == "El logaritmo de 88 es uno coma noventa y cuatro."
    messages, images, _ = p.calls[0]
    assert messages[0].content == NARRATOR_PROMPT and images == [frame]


def test_a_dash_means_nothing_to_say_and_a_slow_model_means_none():
    assert asyncio.run(narrate(_Provider("-"), _story())) == ""
    assert asyncio.run(narrate(_Provider("tarde", delay=0.3), _story(), timeout_s=0.05)) is None


def test_clean_strips_markdown_and_caps_runaway_replies():
    assert clean('**Hecho.** El "resultado" es 3.') == "Hecho. El resultado es 3."
    long = "Esta es una frase corta. " + "palabra " * 80
    assert clean(long) == "Esta es una frase corta."
