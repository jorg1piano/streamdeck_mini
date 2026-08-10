"""Toggle-to-talk speech to text, on the red key of a Stream Deck Mini.

Press once to start recording, press again to stop: the audio goes to OpenAI's
transcription API and the text is pasted into whatever window has focus. The
system output is muted while recording, because whatever is playing goes into
the microphone too.
"""

import signal
import sys
import threading

from environ import load_env
from deck import open_deck, render_key
from mute import SystemMute
from paste import AccessibilityError, ensure_can_post_events, paste
from recorder import Recorder, exit_now
from transcribe import TranscriptionError, require_api_key, transcribe

TRIGGER_KEY = 0  # top-left, the red one in the colour demo

# (label, colour) per state of the trigger key. Idle is a deep red so the key
# still reads as "the red button", and recording is vivid enough that you can
# tell across the room — which matters now that it latches rather than being
# held down.
IDLE = ("talk", (150, 30, 26))
RECORDING = ("REC", (255, 45, 40))
WORKING = ("...", (181, 137, 0))
FAILED = ("error", (70, 20, 18))

MIN_SECONDS = 0.35  # below this it was a fumble, not a sentence
MAX_SECONDS = 12 * 60  # the API rejects uploads over 25 MB; this is ~23 MB
ERROR_LINGER = 3.0  # how long the key stays red-black after a failure


class Dictation:
    """The trigger key, latching between idle and recording."""

    def __init__(self, deck):
        self._deck = deck
        self._recorder = Recorder()
        self._mute = SystemMute()
        self._busy = False  # transcribing; presses are ignored until it clears
        self._lock = threading.Lock()

    def show_idle(self):
        self._show(IDLE)

    def on_key_press(self, _deck, key, pressed):
        # A latch acts on the press. The release is not interesting, and acting
        # on both would toggle twice per tap.
        if key != TRIGGER_KEY or not pressed:
            return

        with self._lock:
            if self._busy:
                print("still transcribing; press ignored", flush=True)
                return
            if not self._recorder.recording:
                self._start()
                return
            self._busy = True

        # Stopping means an upload; the HID read thread must not wait for it.
        worker = threading.Thread(target=self._finish)
        worker.daemon = True
        worker.start()

    def shutdown(self):
        """Never exit with the mic open or the machine left muted."""
        try:
            if self._recorder.recording:
                self._recorder.stop()
        except Exception:
            pass
        finally:
            # Same ordering rule as `_finish`: close the stream, then unmute.
            self._mute.restore()

    def _start(self):
        """Begin recording. Caller holds the lock."""
        self._mute.mute()
        try:
            self._recorder.start()
        except Exception as error:  # sounddevice raises a grab-bag of these
            self._mute.restore()
            self._fail(f"could not open the microphone: {error}")
            return
        print("recording — press again to stop", flush=True)
        self._show(RECORDING)

    def _finish(self):
        try:
            try:
                wav, seconds = self._recorder.stop()
            finally:
                # Strictly after the stream is closed. Changing the system
                # volume while a CoreAudio input stream is open wedges
                # PortAudio's teardown — measurably, every time. `stop` is
                # bounded, so this still runs promptly whatever happens.
                self._mute.restore()
        except Exception as error:
            self._fail(f"could not read the microphone: {error}")
            self._clear_busy()
            return

        try:
            if seconds < MIN_SECONDS:
                print(f"ignoring {seconds:.2f}s of audio", flush=True)
                self._show(IDLE)
                return
            if seconds > MAX_SECONDS:
                self._fail(f"{seconds / 60:.0f} minutes is too long to upload; discarded")
                return

            print(f"transcribing {seconds:.1f}s...", flush=True)
            self._show(WORKING)
            try:
                text = transcribe(wav)
            except TranscriptionError as error:
                self._fail(str(error))
                return

            if not text:
                print("heard nothing", flush=True)
                self._show(IDLE)
                return

            try:
                paste(text)
            except AccessibilityError as error:
                self._fail(str(error))
                return

            print(f"pasted: {text}", flush=True)
            self._show(IDLE)
        finally:
            self._clear_busy()

    def _clear_busy(self):
        with self._lock:
            self._busy = False

    def _show(self, state):
        label, colour = state
        with self._deck:
            self._deck.set_key_image(TRIGGER_KEY, render_key(self._deck, label, colour))

    def _fail(self, message):
        print(f"error: {message}", file=sys.stderr, flush=True)
        self._show(FAILED)
        timer = threading.Timer(ERROR_LINGER, self._settle)
        timer.daemon = True
        timer.start()

    def _settle(self):
        """Return to idle, unless a new recording has started meanwhile."""
        with self._lock:
            if self._busy or self._recorder.recording:
                return
        self._show(IDLE)


def main():
    # Not every launcher loads .env for us — launchd certainly does not.
    load_env()
    # Both of these are startup-time facts, so check them before the first
    # press rather than losing a recording to a misconfiguration.
    try:
        require_api_key()
        ensure_can_post_events()
    except (TranscriptionError, AccessibilityError) as error:
        raise SystemExit(f"error: {error}")

    with open_deck() as deck:
        app = Dictation(deck)
        app.show_idle()
        deck.set_key_callback(app.on_key_press)

        print(f"Press key {TRIGGER_KEY} to start and stop dictating. Ctrl-C to exit.", flush=True)
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        try:
            stop.wait()
        finally:
            app.shutdown()

    # The deck is reset and the audio restored by here; leave before PortAudio's
    # exit handler gets a chance to block on an abandoned stream.
    exit_now()


if __name__ == "__main__":
    main()
