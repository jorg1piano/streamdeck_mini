"""Silence the system output while dictating.

Whatever is playing goes into the microphone as well as your ears, and the
transcript is measurably worse for it. macOS exposes the output mute through
AppleScript, which is the only route that also covers apps we know nothing
about.
"""

import subprocess

READ_MUTED = "output muted of (get volume settings)"
SET_MUTED = "set volume output muted {}"


def _osascript(script):
    result = subprocess.run(
        ["osascript", "-e", script], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "osascript failed")
    return result.stdout.strip()


def is_muted():
    return _osascript(READ_MUTED) == "true"


def set_muted(value):
    _osascript(SET_MUTED.format("true" if value else "false"))


class SystemMute:
    """Mute the system output, and put it back exactly as it was.

    Failing to unmute would leave the machine silent long after the app exits,
    which is far worse than a noisy recording — so `restore` is safe to call at
    any time, including when nothing was ever muted.
    """

    def __init__(self):
        self._was_muted = None

    @property
    def active(self):
        return self._was_muted is not None

    def mute(self):
        if self._was_muted is not None:
            return
        try:
            self._was_muted = is_muted()
            if not self._was_muted:
                set_muted(True)
        except (OSError, RuntimeError) as error:
            # Not being able to mute is no reason to lose the recording.
            print(f"could not mute system audio: {error}", flush=True)
            self._was_muted = None

    def restore(self):
        was_muted, self._was_muted = self._was_muted, None
        if was_muted is None or was_muted:
            return  # nothing to undo, or it was already muted before us
        try:
            set_muted(False)
        except (OSError, RuntimeError) as error:
            print(f"could not unmute system audio: {error}", flush=True)
