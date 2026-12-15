# Windows fork roadmap

The agent maps loosely onto a brain. The planner (DeepSeek) acts as the
prefrontal cortex: it reasons about what to do. Jev acts as the fast
checking circuits: risk, "is it done?", "is content missing?". The phases
below add the senses and memory it still lacks.

| Phase | What | State |
|---|---|---|
| 1a | Front window + keyboard focus in the planner context; keys held back when the app in front changed | in code, not live-tested |
| 1b | Stuck detector: actions that change nothing on screen → feedback, stop after 2 turns | in code, not live-tested |
| 1c | Whisper hotwords from running app names + `FREEFALL_STT_HOTWORDS` | in code, not live-tested |
| 2a | UI Automation element table of the front window (`press #N`, `type #N`) | in code, not live-tested |
| **2b** | **Grounding model for apps without accessibility** | **parked: decide after live tests** |
| 3 | Step plan checked by Jev before acting; per-action verification | not started |
| 4 | Per-app procedural memory, user profile, nightly consolidation | not started |
| 5 | Continuous listening: wake word, barge-in | not started |

## 2b. Grounding model (parked, not dropped)

**Problem.** The planner sees a screenshot downscaled from 4096 px to
1280 px and writes pixel coordinates, so small targets get missed. Phase 2a
fixes this wherever the app exposes UI Automation: Win32, WPF, UWP, browsers
and WebView2 (Stremio). It cannot help with apps that draw their own pixels:
games, canvas web apps, some Electron and Qt apps, remote desktops and
video players.

**Idea.** A model trained only to answer "where on this image is X?". The
planner writes `point "the search field"`. The grounding model returns exact
coordinates on the full-resolution crop, and the brain clicks there. The
plug-in point already exists: the pointer lane in `src/freefall/point/`
(upstream uses it with dexter-server on macOS). 2b adds a Windows pointer
that implements `Pointer.point()`.

**Options.**

| Option | Where | Cost | Privacy | VRAM |
|---|---|---|---|---|
| UI-TARS-1.5-7B / Qwen2.5-VL-7B via OpenRouter | cloud | cents per call | screenshots leave the PC | none |
| `qwen2.5vl:7b` (or UI-TARS GGUF) via Ollama on the RTX 4070 | local | free | stays on the PC | ~5-6 GB; competes with Whisper and with Immich ML when it runs on the PC |
| OmniParser (YOLO icon detector + captioner) | local | free | stays on the PC | ~2-3 GB; returns boxes, the planner still picks |

**When to decide.** After live-testing 1a-2a: count how often a run still
misses a click while the element table is empty or wrong for that app. If
that is rare, 2b stays parked. If it matters (games, canvas apps), pick an
option by privacy and VRAM.

## 3. Verified plan, checked actions

- Before the first action, the planner writes a short plan: each step with
  the result it expects. Jev checks the plan against the request: missing
  content, risky steps, a wrong app.
- After each action (not each turn), a quick check that the expected effect
  happened. Cheap checks first: the element table (the field now holds the
  text, the dialog closed). Jev `step_done` only when the table cannot tell.
- On a mismatch: one different attempt, then ask. A failure is caught one
  action after it happens, not three turns later.

## 4. Memory

- Per-app procedures: after a successful run, store how it went ("Stremio:
  search = the magnifier at the top, type, Enter"). The next run in that app
  gets it as a hint, so fewer turns are spent finding the way.
- User profile: names, chats, preferences, language. Written only from what
  Lu says or confirms, never guessed.
- Nightly consolidation, like sleep: a job reads the day's run logs, keeps
  what worked, turns failures into "avoid this" notes, prunes the rest.
- Encrypted with DPAPI like the history. Lu can list and delete entries.

## 5. Continuous listening

- A local wake word (openWakeWord) instead of holding the key; voice
  activity detection ends the utterance.
- Barge-in: speaking while it talks or acts stops it and listens.
- Off by default, with a tray indicator while listening. Always-on needs a
  non-Bluetooth mic: the buds' hands-free profile muffles all other audio.

## Beyond phase 5

- **Tools besides the screen.** App APIs instead of clicks where they exist
  (Telegram, Spotify, files, the shell), behind a permission model stronger
  than today's confirmations. Clicking stays the fallback.
- **Maritere ↔ Freefall.** Maritere (OpenClaw on the NAS) hands PC tasks to
  Freefall ("on the PC, open X"), and Freefall reports back on Telegram.
- **Acting without taking the screen.** UI Automation patterns (Invoke,
  SetValue) act on a window that is not in front, so Lu can keep working
  while it runs.
- **Learning from corrections.** "No, not that one" becomes a memory entry
  for that app or contact.
- **Measurement.** A fixed set of tasks replayed after each change (the
  upstream bench) to count successes, turns and time, so improvements are
  measured, not guessed.

## Open items

- Stremio: clicks on the search bar did nothing after `fit_on_screen` moved
  the window. Retest with the element table (`type #N`); if it still fails,
  try maximizing instead of moving.
- Question for Lu: should typing into terminals and Claude Code be refused
  unless the request names them?
- Question for Lu: should frame dumps in `%LOCALAPPDATA%\Freefall\frames`
  be encrypted like the tray history?
