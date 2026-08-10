"""Check everything `voice.py` needs, and name the fix for whatever is missing.

The three macOS permissions involved cannot be granted from a script — they are
per-application toggles in System Settings — so the next best thing is a command
that tells you precisely which one is missing instead of a stack trace on the
first button press.
"""

import array
import io
import sys
import time
import wave
from collections import Counter

import sounddevice as sd
from StreamDeck.DeviceManager import DeviceManager

import herdr
from deck import NO_DECK
from environ import load_env
from paste import NO_ACCESSIBILITY
from recorder import Recorder
from transcribe import require_api_key

PROBE_SECONDS = 0.6
SILENCE = 1 / 32768  # a peak this low means no signal reached us at all

NO_MICROPHONE = (
    "The microphone returned pure silence.\n"
    "Either the room is very quiet, or macOS is feeding us zeros because the\n"
    "permission is missing: System Settings -> Privacy & Security ->\n"
    "Microphone -> enable your terminal."
)


def check(label, probe, required=True):
    """Run one probe, print its verdict, and report whether it blocks us.

    Optional probes still print what is wrong, but a missing Herdr should not
    make `just voice` look broken — dictation does not need it.
    """
    try:
        detail = probe()
    except Exception as error:
        indented = str(error).replace("\n", "\n      ")
        print(f"{'FAIL' if required else 'warn'}  {label}\n      {indented}")
        return not required
    print(f"ok    {label} — {detail}")
    return True


def probe_deck():
    decks = DeviceManager().enumerate()
    if not decks:
        raise RuntimeError(NO_DECK)
    return ", ".join(deck.deck_type() for deck in decks)


def probe_api_key():
    key = require_api_key()
    return f"{key[:6]}...{key[-4:]}"


def probe_accessibility():
    # Imported here rather than at module scope so that asking for the
    # permission stays a deliberate act of this one probe.
    from paste import ensure_can_post_events

    try:
        ensure_can_post_events(request=False)
    except Exception:
        raise RuntimeError(NO_ACCESSIBILITY) from None
    return "can synthesise Cmd-V"


def probe_microphone():
    """Record a moment through the real capture path and measure the peak."""
    name = sd.query_devices(kind="input")["name"]
    microphone = Recorder()
    microphone.start()
    try:
        time.sleep(PROBE_SECONDS)
    finally:
        wav, _ = microphone.stop()

    with wave.open(io.BytesIO(wav)) as audio:
        samples = array.array("h", audio.readframes(audio.getnframes()))
    if not samples:
        raise RuntimeError(f"{name} produced no audio at all")

    peak = max(max(samples), -min(samples)) / 32768
    if peak < SILENCE:
        raise RuntimeError(NO_MICROPHONE)
    # Two decimals: a quiet room still passes, and rounding that to "0%" reads
    # like a failure sitting next to an "ok".
    return f"{name}, peak {peak:.2%}"


def probe_herdr():
    agents = herdr.list_agents()
    if not agents:
        return "server up, no agents running"
    states = Counter(a.get("agent_status", herdr.UNKNOWN) for a in agents)
    return f"{len(agents)} agent(s) — " + ", ".join(f"{n} {s}" for s, n in states.items())


# (label, probe, required). Herdr is optional: only `just board` uses it.
CHECKS = [
    ("Stream Deck", probe_deck, True),
    ("OPENAI_API_KEY", probe_api_key, True),
    ("Accessibility (paste)", probe_accessibility, True),
    ("Microphone", probe_microphone, True),
    ("Herdr (agent keys)", probe_herdr, False),
]


def main():
    load_env()
    print(f"Say something — the microphone check records {PROBE_SECONDS}s.\n")
    results = [check(label, probe, required) for label, probe, required in CHECKS]
    if not all(results):
        sys.exit("\nSome checks failed; the deck will not work until they pass.")
    print("\nAll good. Run `just board`.")


if __name__ == "__main__":
    main()
