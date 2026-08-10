"""Drop text into whatever window currently has focus.

macOS has no API for "insert this string into the focused control", so we do
what every dictation tool does: put the text on the clipboard and synthesise a
Cmd-V. Typing the characters one synthetic keystroke at a time is the other
option, but it drops characters in slower apps and mangles anything non-ASCII.
"""

import threading
import time

import Quartz
from AppKit import NSPasteboard, NSPasteboardTypeString

V_KEYCODE = 0x09  # kVK_ANSI_V
PASTE_SETTLE = 0.05  # let the frontmost app observe the new clipboard first
RESTORE_DELAY = 1.0  # give the paste time to land before putting the old value back

NO_ACCESSIBILITY = (
    "Accessibility permission is missing, so Cmd-V cannot be synthesised.\n"
    "Run `just grant-accessibility` — it opens the right pane, names the app to\n"
    "enable, and waits until macOS agrees."
)


class AccessibilityError(RuntimeError):
    """Not allowed to post synthetic keyboard events."""


def ensure_can_post_events(request=True):
    """Fail early if we may not synthesise keystrokes.

    Checked at startup rather than on the first paste, so the transcript of your
    first sentence is not the thing that discovers the permission is missing.
    """
    if Quartz.CGPreflightPostEventAccess():
        return
    if request:
        # Shows the system prompt; the grant only takes effect on relaunch.
        Quartz.CGRequestPostEventAccess()
    raise AccessibilityError(NO_ACCESSIBILITY)


def paste(text, restore_clipboard=True):
    """Paste `text` into the focused app, leaving the clipboard as we found it."""
    board = NSPasteboard.generalPasteboard()
    previous = board.stringForType_(NSPasteboardTypeString)

    board.clearContents()
    board.setString_forType_(text, NSPasteboardTypeString)
    written_at = board.changeCount()

    time.sleep(PASTE_SETTLE)
    _tap_cmd_v()

    if restore_clipboard:
        thread = threading.Thread(target=_restore, args=(board, previous, written_at))
        thread.daemon = True
        thread.start()


def _tap_cmd_v():
    source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(source, V_KEYCODE, down)
        # Set the flags explicitly so a modifier you happen to be holding —
        # Shift, Option — does not turn this into some other shortcut.
        Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _restore(board, previous, written_at):
    time.sleep(RESTORE_DELAY)
    if board.changeCount() != written_at:
        return  # something else claimed the clipboard; leave it alone
    if previous is None:
        # The clipboard was empty, or held something we cannot put back — an
        # image, a file. Leaving the transcript there beats wiping it.
        return
    board.clearContents()
    board.setString_forType_(previous, NSPasteboardTypeString)
