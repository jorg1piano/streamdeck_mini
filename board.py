"""The whole deck: dictation on key 0, Herdr agents on keys 1-5.

Press key 0 to start dictating and again to stop (see `voice.py`). Key 1 always
points at whichever agent most wants you; keys 2-5 each track one agent — grey
when it has gone idle, deep orange when it is blocked waiting on you, green when
it is done, amber while it works. Press one to jump to that agent.
"""

import signal
import threading

from agents import AgentBoard
from environ import load_env
from deck import open_deck
from paste import AccessibilityError, ensure_can_post_events
from recorder import exit_now
from transcribe import TranscriptionError, require_api_key
from voice import TRIGGER_KEY, Dictation


def main():
    # Not every launcher loads .env for us — launchd certainly does not.
    load_env()
    try:
        require_api_key()
        ensure_can_post_events()
    except (TranscriptionError, AccessibilityError) as error:
        raise SystemExit(f"error: {error}")

    with open_deck() as deck:
        dictation = Dictation(deck)
        dictation.show_idle()
        board = AgentBoard(deck)

        def on_key_press(_deck, key, pressed):
            if key == TRIGGER_KEY:
                dictation.on_key_press(_deck, key, pressed)
            else:
                board.on_key_press(key, pressed)

        deck.set_key_callback(on_key_press)

        watcher = threading.Thread(target=board.run)
        watcher.daemon = True
        watcher.start()

        print(
            f"Key {TRIGGER_KEY}: press to start and stop dictating. "
            f"Keys {board.keys[0]}-{board.keys[-1]}: agents. Ctrl-C to exit.",
            flush=True,
        )
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        try:
            stop.wait()
        finally:
            board.stop()
            dictation.shutdown()

    # The deck is reset and the audio restored by here; leave before PortAudio's
    # exit handler gets a chance to block on an abandoned stream.
    exit_now()


if __name__ == "__main__":
    main()
