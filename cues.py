"""Audio cues for the dictation key: recording started, stopped, text pasted.

They go through `afplay` and macOS's own system sounds, so there is nothing to
ship and nothing to decode ourselves. Volumes are deliberately low: a cue that
makes you flinch is worse than no cue.

The start cue is the awkward one. Recording mutes the system output (see
`mute.py`), and a mute lands on audio that is already playing — so the start cue
has to finish *before* the mute, which is why `play_now` exists alongside the
fire-and-forget `play`.
"""

import subprocess
import threading

SOUND = "/System/Library/Sounds/{}.aiff"

# (sound, volume) per cue. Start and stop are different sounds rather than the
# same one twice, so you can tell from the room whether the mic is open.
START = ("Bottle", 0.5)
STOP = ("Pop", 0.4)
PASTED = ("Purr", 0.18)  # the subtle one: it lands while you are reading, not acting

TIMEOUT = 2.0  # a cue still going by now is stuck; the mute matters more


def play_now(cue):
    """Play a cue to completion, so a following mute cannot cut it off."""
    name, volume = cue
    command = ["afplay", "-v", str(volume), SOUND.format(name)]
    try:
        subprocess.run(command, timeout=TIMEOUT, capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        # A missing sound or a wedged afplay is not worth losing a recording to.
        print(f"could not play cue {name}: {error}", flush=True)


def play(cue):
    """Start a cue and return at once; nothing depends on it being heard.

    On a thread rather than a bare `Popen` so the child is always waited on —
    this runs for days at a time, and unreaped `afplay` zombies would pile up.
    """
    worker = threading.Thread(target=play_now, args=(cue,))
    worker.daemon = True
    worker.start()
