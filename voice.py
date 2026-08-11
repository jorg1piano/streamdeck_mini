"""Toggle-to-talk speech to text, on the red key of a Stream Deck Mini.

Press once to start recording, press again to stop: the audio goes to OpenAI's
transcription API and the text is pasted into whatever window has focus. The
system output is muted while recording, because whatever is playing goes into
the microphone too.

Stopping only hands the clip to a background worker, so the key is free again
straight away — you can start the next sentence while the last one is still
being transcribed.
"""

import queue
import signal
import sys
import threading
import time

import cues
from environ import load_env
from deck import open_deck, render_key
from mute import SystemMute
from paste import RESTORE_DELAY, AccessibilityError, ensure_can_post_events, paste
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
DRAIN_TIMEOUT = 15.0  # how long quitting waits for transcripts still in flight


class Dictation:
    """The trigger key, latching between idle and recording.

    Recording is exclusive — there is one microphone — but transcription is not
    tied to it. Stopping drops the clip on a queue and returns, so the next
    press can open the microphone again while earlier clips are still in flight.

    That queue is drained by a *single* worker rather than a thread per clip.
    Parallel uploads would only pay off if each transcript could be pasted the
    moment it arrived, and they cannot: text has to land in the order you
    dictated it, so a quick second clip would wait on a slow first one either
    way. One worker gets that ordering for free and keeps the clipboard to
    itself.
    """

    def __init__(self, deck):
        self._deck = deck
        self._recorder = Recorder()
        self._mute = SystemMute()
        self._clips = queue.Queue()  # stopped recordings awaiting transcription

        # `_lock` guards the three fields under it. Key presses all arrive on
        # the library's single read thread, so they never race each other — but
        # they do race the transcription worker and the error timer.
        self._lock = threading.Lock()
        self._opening = False  # a start is under way; treat the key as live
        self._closing = False  # a stop is under way; the mic is not free yet
        self._pending = 0  # clips queued or being transcribed
        self._failed = False  # until the error timer clears it
        self._screen = threading.Lock()  # one painter at a time, see `_refresh`
        self._stopped = False  # set once, on the way out; see `_show`
        self._last_paste = 0.0  # worker thread only, so it needs no lock

        worker = threading.Thread(target=self._drain)
        worker.daemon = True
        worker.start()

    def show_idle(self):
        """Paint the key for the first time. Nothing is happening yet."""
        self._show(IDLE)

    def on_key_press(self, _deck, key, pressed):
        # A latch acts on the press. The release is not interesting, and acting
        # on both would toggle twice per tap.
        if key != TRIGGER_KEY or not pressed:
            return

        with self._lock:
            if self._closing:
                # Milliseconds, not the length of an upload: the microphone has
                # to be released before it can be opened again.
                print("still closing the microphone; press ignored", flush=True)
                return
            stopping = self._recorder.recording
            if stopping:
                self._closing = True
            else:
                self._opening = True

        # Both branches are slow and neither holds the lock, so the
        # transcription worker can keep the key up to date meanwhile.
        if stopping:
            # Closing the stream is bounded but not instant, and this thread
            # also carries the agent keys — hand it off.
            self._spawn(self._stop)
        else:
            # Paint first, then do the slow part. Opening a recording costs
            # about a second — the start cue has to finish before the mute, and
            # the mute and PortAudio are each an unhurried step after it — and a
            # key that only lights up once all that is done feels broken.
            self._refresh()
            self._start()

    def shutdown(self):
        """Never exit with the mic open, the machine muted, or words dropped."""
        try:
            if self._recorder.recording:
                self._recorder.stop()
        except Exception:
            pass
        finally:
            # Same ordering rule as `_stop`: close the stream, then unmute.
            self._mute.restore()

        # Words you have already said are worth a short wait; the alternative is
        # discarding a transcript that was a second away from being pasted.
        lost = self._await_transcripts()
        if lost:
            print(f"gave up on {lost} unfinished transcript(s)", file=sys.stderr, flush=True)
        self._stopped = True

    def _start(self):
        """Open the microphone. The key already reads REC — see `_opening`."""
        # The cue goes before the mute and before the stream opens: after the
        # mute there is nothing to hear, and after the stream opens the cue
        # lands in the recording. Costs about a second of press-to-recording
        # latency, which is the gap you want anyway — talk after the chirp.
        cues.play_now(cues.START)
        self._mute.mute()
        failure = None
        try:
            self._recorder.start()
        except Exception as error:  # sounddevice raises a grab-bag of these
            self._mute.restore()
            failure = error
        finally:
            # Hand the key back to `recording`, which is now the honest answer.
            with self._lock:
                self._opening = False

        if failure is not None:
            self._fail(f"could not open the microphone: {failure}")
            return
        # No repaint: the key has read REC since the press, and it still should.
        print("recording — press again to stop", flush=True)

    def _stop(self):
        """Close the microphone and hand the clip to the worker."""
        error = None
        try:
            wav, seconds = self._recorder.stop()
        except Exception as failure:
            wav, seconds, error = None, 0.0, failure
        finally:
            # Strictly after the stream is closed. Changing the system volume
            # while a CoreAudio input stream is open wedges PortAudio's
            # teardown — measurably, every time. `stop` is bounded, so this
            # still runs promptly whatever happens.
            self._mute.restore()
            # After the unmute, or it plays into a silenced output. Here rather
            # than on the success path: the press deserves an answer even when
            # the microphone let us down.
            cues.play(cues.STOP)
            # Whatever happened above, the device is ours to open again.
            with self._lock:
                self._closing = False

        if error is not None:
            self._fail(f"could not read the microphone: {error}")
            return
        if seconds < MIN_SECONDS:
            print(f"ignoring {seconds:.2f}s of audio", flush=True)
            self._refresh()
            return
        if seconds > MAX_SECONDS:
            self._fail(f"{seconds / 60:.0f} minutes is too long to upload; discarded")
            return

        with self._lock:
            self._pending += 1
            depth = self._pending
        self._clips.put((wav, seconds))
        if depth > 1:
            print(f"queued {seconds:.1f}s — {depth} waiting", flush=True)
        self._refresh()

    def _drain(self):
        """Transcribe and paste queued clips, oldest first, one at a time."""
        while True:
            wav, seconds = self._clips.get()
            try:
                self._transcribe(wav, seconds)
            except Exception as error:  # a worker that dies stops all dictation
                print(f"error: transcription worker: {error}", file=sys.stderr, flush=True)
            finally:
                with self._lock:
                    self._pending -= 1
                self._refresh()

    def _transcribe(self, wav, seconds):
        print(f"transcribing {seconds:.1f}s...", flush=True)
        try:
            text = transcribe(wav)
        except TranscriptionError as error:
            self._fail(str(error))
            return

        if not text:
            print("heard nothing", flush=True)
            return

        try:
            self._paste_in_turn(text)
        except AccessibilityError as error:
            self._fail(str(error))
            return

        cues.play(cues.PASTED)
        print(f"pasted: {text}", flush=True)

    def _paste_in_turn(self, text):
        """Paste, keeping consecutive pastes a clipboard-restore apart.

        `paste` puts the previous clipboard back a second later (see
        `paste.py`). Two pastes closer together than that and the second one
        captures the *first* transcript as the value to put back, quietly
        leaving it on your clipboard afterwards. Only reachable now that clips
        can queue up, and it only ever delays a back-to-back pair.
        """
        wait = self._last_paste + RESTORE_DELAY - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        paste(text)
        self._last_paste = time.monotonic()

    def _await_transcripts(self):
        """Wait for the queue to empty; return how many clips were abandoned."""
        deadline = time.monotonic() + DRAIN_TIMEOUT
        while True:
            with self._lock:
                if not self._pending:
                    return 0
                if time.monotonic() >= deadline:
                    return self._pending
            time.sleep(0.1)

    def _refresh(self):
        """Paint the key for whatever is true right now.

        Every state change goes through here rather than pushing a chosen
        image, because the states now overlap: a recording started while an
        earlier clip transcribes must not have its `REC` painted over when that
        clip finishes and would once have shown `IDLE`.

        Held under `_screen`, with the facts read *inside* it, so two threads
        cannot leave the older of two states on the key.
        """
        with self._screen:
            with self._lock:
                # `_opening` counts as recording: it is what keeps a worker
                # finishing a transcript mid-press from painting over the REC we
                # put up before the microphone was actually open.
                if self._opening or self._recorder.recording:
                    state = RECORDING
                elif self._failed:
                    state = FAILED
                elif self._pending:
                    state = WORKING
                else:
                    state = IDLE
            self._show(state)

    def _show(self, state):
        if self._stopped:
            return  # the deck is being handed back; nothing left to paint on
        label, colour = state
        with self._deck:
            self._deck.set_key_image(TRIGGER_KEY, render_key(self._deck, label, colour))

    def _fail(self, message):
        print(f"error: {message}", file=sys.stderr, flush=True)
        with self._lock:
            self._failed = True
        self._refresh()
        timer = threading.Timer(ERROR_LINGER, self._settle)
        timer.daemon = True
        timer.start()

    def _settle(self):
        """Drop the error colour. `_refresh` decides what replaces it."""
        with self._lock:
            self._failed = False
        self._refresh()

    def _spawn(self, target):
        worker = threading.Thread(target=target)
        worker.daemon = True
        worker.start()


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
