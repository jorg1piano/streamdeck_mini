"""Mirror Herdr's agents onto the deck's keys.

The first key is reserved: it follows whichever agent most wants you. The rest
own one agent each. On every key the colour is the agent's status and the labels
are its name and that status, and pressing it focuses that agent in Herdr and
raises the terminal.
"""

import os
import subprocess
import threading

import herdr
from deck import render_key

# Key 0 belongs to dictation. Key 1 is reserved for whichever agent wants you
# right now, so there is always one key worth pressing in the same place. The
# rest are the per-agent slots.
ATTENTION_KEY = 1
SLOT_KEYS = (2, 3, 4, 5)

# Blocked outranks done: a blocked agent cannot make progress without you,
# where a done one has already finished and can wait.
ATTENTION_ORDER = (herdr.BLOCKED, herdr.DONE)

# Shown on the reserved key when nothing is waiting. Dark, but labelled, so the
# key still reads as reserved rather than as an empty slot.
ATTENTION_EMPTY = ("next", (20, 20, 24))

# Blocked keeps the orange end of the range and working the yellow, so the two
# stay apart at a glance despite being neighbours on the colour wheel.
STATUS_COLOURS = {
    herdr.IDLE: (105, 108, 112),
    herdr.BLOCKED: (215, 80, 0),
    herdr.DONE: (60, 150, 70),
    herdr.WORKING: (205, 150, 0),
    herdr.UNKNOWN: (24, 24, 24),
}
EMPTY_COLOUR = (0, 0, 0)
OFFLINE_COLOUR = (70, 20, 18)

# Herdr's own words for the statuses are what the keys show.
STATUS_LABELS = {
    herdr.IDLE: "idle",
    herdr.BLOCKED: "blocked",
    herdr.DONE: "done",
    herdr.WORKING: "working",
    herdr.UNKNOWN: "?",
}

LABEL_CHARS = 10  # what fits across an 80px key at the top label size

# Worktree directories are named for the branch they hold, prefixed with the
# convention below. The prefix is the same on every one of them, so it is pure
# noise on a key that only has room for ten characters.
LABEL_PREFIX = "worktree-"

# Distinguishes "this key has no recorded arm" from "this key is armed to
# nothing", which are different things on the paint-failure path below.
_UNRECORDED = object()
RECONNECT_DELAY = 5.0

# The only subscription we take. Its event name is derived rather than spelled
# out a second time — see `herdr.event_name`.
SUB_STATUS_CHANGED = "pane.agent_status_changed"
STATUS_CHANGED = herdr.event_name(SUB_STATUS_CHANGED)

# How often to ask Herdr what is actually true. Events drive the fast path, but
# a subscription only covers the panes it was opened with, and a dropped or
# unnoticed event would otherwise leave a key showing the wrong colour forever.
# This is also how agents that come and go are noticed.
#
# 500 ms is affordable because `agent.list` costs ~0.4 ms over the local socket
# — a 0.08% duty cycle — and the paint cache means a tick that finds nothing
# changed writes nothing to the deck.
RECONCILE_SECONDS = 0.5

# `agent.focus` moves focus inside Herdr, which does nothing visible if the
# terminal itself is behind another window.
TERMINAL_APP = os.environ.get("DECK_TERMINAL_APP") or os.environ.get("TERM_PROGRAM", "")


def agent_label(agent, workspaces, tabs):
    """The name of the place this agent is running, trimmed to fit a key.

    Herdr panes carry no name of their own, so the nearest thing is the tab —
    except tabs default to their own number, which tells you nothing. Those
    fall back to the workspace label, which Herdr derives from the worktree and
    so already arrives without the `worktree-` prefix the directory name has.
    The directory is the last resort.
    """
    tab = tabs.get(agent.get("tab_id")) or {}
    label = (tab.get("label") or "").strip()
    if not label or label.isdigit():
        workspace = workspaces.get(agent.get("workspace_id")) or {}
        label = (workspace.get("label") or "").strip()
    if not label:
        label = os.path.basename((agent.get("cwd") or "").rstrip("/"))

    # Only strip when something is left over, so a name that is exactly the
    # prefix still shows rather than going blank.
    label = label.removeprefix(LABEL_PREFIX) or label
    return label[:LABEL_CHARS] or "?"


def pick_attention(agents):
    """The pane the reserved key should jump to, or None if nothing wants you.

    Within a status the oldest state change wins, so the key settles on the
    thing that has been waiting longest instead of skipping to whatever changed
    most recently.
    """
    for status in ATTENTION_ORDER:
        waiting = [a for a in agents.values() if a.get("agent_status") == status]
        if waiting:
            return min(waiting, key=lambda a: a.get("state_change_seq", 0))["pane_id"]
    return None


class SlotMap:
    """Assign agents to keys, and keep them there.

    An agent must not migrate to another key while you are looking at the deck —
    you would press the key you remember and focus something else. So panes hold
    their key for as long as they exist, and newcomers only take freed ones.
    """

    def __init__(self, keys):
        self._keys = list(keys)
        self._placement = {}

    def clear(self):
        """Forget every assignment, so a stopped board leaves nothing mapped."""
        self._placement = {}

    def assign(self, pane_ids):
        live = set(pane_ids)
        self._placement = {p: k for p, k in self._placement.items() if p in live}
        taken = set(self._placement.values())
        free = [k for k in self._keys if k not in taken]
        for pane in sorted(live - set(self._placement)):
            if not free:
                break  # more agents than keys; the rest are simply not shown
            self._placement[pane] = free.pop(0)
        return dict(self._placement)


class AgentBoard:
    """The reserved key plus the per-agent slots, kept in step with Herdr."""

    def __init__(self, deck, keys=SLOT_KEYS, attention_key=ATTENTION_KEY):
        # Materialise once: reading `keys` three times consumed an iterator and
        # left a board with no slots at all, silently.
        keys = tuple(keys)
        if attention_key in keys:
            raise ValueError(
                f"key {attention_key} cannot be both the reserved key and a slot"
            )
        self._deck = deck
        self._slot_keys = keys
        self._attention_key = attention_key
        self._slots = SlotMap(keys)
        self._agents = {}  # pane_id -> agent record
        self._placement = {}  # pane_id -> key
        self._attention = None  # pane the reserved key currently points at
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._stream = None
        self._painted = {}
        # Confined to the `run` thread, so it needs no lock.
        self._hidden_reported = 0  # last "agents beyond the slots" count logged
        self._shown = {}  # key -> pane it is actually displaying
        self._failed = set()  # keys whose last paint failed, to log once not forever
        self._seq_high = 0  # highest state_change_seq seen, for stamping events
        # Guards painting: the cache, the pixels and `_shown` move together.
        # Separate from `_lock` because it is held across a USB write.
        self._paint_lock = threading.Lock()

    @property
    def keys(self):
        """Every key this board owns, low to high."""
        return (self._attention_key,) + self._slot_keys

    def owns(self, key):
        return key == self._attention_key or key in self._slot_keys

    def on_key_press(self, key, pressed):
        if not pressed or not self.owns(key) or self._stop.is_set():
            return
        # What the key has actually *painted*, never the latest decision. A
        # slot is reassigned before it is repainted, so between the two the key
        # still shows the previous agent — and that is the one pressed.
        #
        # One dict read, deliberately without `_paint_lock`: an entry only ever
        # becomes a pane the key is displaying, so the worst a racing read can
        # return is the pane that was on the key a moment ago — precisely the
        # one the user pressed. Taking the lock here would queue key presses
        # behind a stalled USB write.
        pane = self._shown.get(key)
        if pane is None:
            return
        # Focusing talks to Herdr and shells out; the HID read thread must not
        # wait for either.
        worker = threading.Thread(target=self._focus, args=(pane,))
        worker.daemon = True
        worker.start()

    def run(self):
        """Own the agent keys until `stop`, reconnecting as needed."""
        while not self._stop.is_set():
            try:
                self._watch(self._resync())
            except herdr.HerdrUnavailable as error:
                self._show_offline(error)
                self._stop.wait(RECONNECT_DELAY)
            except herdr.HerdrError as error:
                print(f"herdr error: {error}", flush=True)
                self._stop.wait(RECONNECT_DELAY)
            except Exception as error:
                # This runs on a daemon thread. Letting anything unexpected out
                # kills the agent keys for the rest of the session, silently,
                # while dictation carries on as if nothing happened.
                print(f"agent board error: {error!r}", flush=True)
                self._stop.wait(RECONNECT_DELAY)

    def stop(self):
        # Set first: `_show` checks this under `_paint_lock`, so a repaint
        # already walking the keys cannot re-arm one behind the clear below.
        self._stop.set()
        with self._paint_lock:
            self._shown.clear()
            # `_painted` goes too. Left behind, a later paint of an unchanged
            # state would hit the cache and return without re-arming, while a
            # changed one would repaint and re-arm — making shutdown depend on
            # whether an agent happened to change status.
            self._painted.clear()
            self._failed.clear()
        with self._lock:
            self._agents = {}
            self._placement = {}
            self._attention = None
            self._slots.clear()
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def _focus(self, pane_id):
        try:
            herdr.focus_agent(pane_id)
        except herdr.HerdrError as error:
            print(f"could not focus {pane_id}: {error}", flush=True)
            return
        if TERMINAL_APP:
            subprocess.run(["open", "-a", TERMINAL_APP], check=False, capture_output=True)
        print(f"focused {pane_id}", flush=True)

    def _resync(self):
        """Take Herdr's word for the whole picture, repaint, and report the set."""
        agents = {a["pane_id"]: a for a in herdr.list_agents()}
        # Names come from the tab or workspace, so those have to be fetched
        # alongside. Three small calls, still well under a millisecond total.
        workspaces, tabs = herdr.list_workspaces(), herdr.list_tabs()
        for agent in agents.values():
            agent["label"] = agent_label(agent, workspaces, tabs)
        with self._lock:
            self._agents = agents
            self._placement = self._slots.assign(agents)
            self._attention = pick_attention(agents)
            self._seq_high = max(
                [self._seq_high] + [a.get("state_change_seq", 0) for a in agents.values()]
            )
            hidden = len(agents) - len(self._placement)
            live = set(agents)
        # Say so rather than let an agent silently have no key — but only when
        # the number changes. This runs every `RECONCILE_SECONDS`, so printing
        # unconditionally would put two lines a second into `board-bg`'s log
        # for as long as the machine is up.
        if hidden != self._hidden_reported:
            self._hidden_reported = hidden
            if hidden > 0:
                print(f"{hidden} agent(s) beyond the {len(self._slot_keys)} slots, "
                      "reachable only from the reserved key", flush=True)
        self._repaint()
        return live

    def _watch(self, subscribed):
        """Stream status changes, reconciling on a timer until the set changes.

        The subscription covers exactly the panes it was opened with, so an
        agent that appears later is invisible to it. The reconcile loop is what
        notices, and it doubles as the correctness backstop: even if not one
        event ever arrived, the keys would still be right within
        `RECONCILE_SECONDS`, because `_resync` paints from Herdr's own answer.
        """
        if not subscribed:
            self._stop.wait(RECONCILE_SECONDS)
            return

        subscriptions = [{"type": SUB_STATUS_CHANGED, "pane_id": p} for p in subscribed]
        with herdr.EventStream(subscriptions) as stream:
            # Held so `stop` can unblock the recv the reader is parked on.
            self._stream = stream
            reader = threading.Thread(target=self._consume, args=(stream,))
            reader.daemon = True
            reader.start()
            try:
                while not self._stop.is_set():
                    self._stop.wait(RECONCILE_SECONDS)
                    if self._stop.is_set() or not reader.is_alive():
                        return
                    if self._resync() != subscribed:
                        return  # agents came or went: resubscribe around them
            finally:
                self._stream = None
                stream.close()

    def _consume(self, stream):
        """Apply status events as they arrive; this is the fast path."""
        try:
            # The iteration itself is inside the guard, not just the body: the
            # stream can be closed from under us mid-recv, and an unhandled
            # exception here dumps a traceback from a daemon thread.
            for event, data in stream:
                if self._stop.is_set():
                    return
                if event == STATUS_CHANGED:
                    self._apply_status(data.get("pane_id"), data.get("agent_status"))
        except Exception as error:
            # `_watch` notices via `reader.is_alive()` and rebuilds the stream;
            # the next reconcile repaints from truth regardless.
            print(f"agent event reader stopped: {error!r}", flush=True)

    def _apply_status(self, pane_id, status):
        if pane_id is None or status is None:
            return
        with self._lock:
            agent = self._agents.get(pane_id)
            if agent is None:
                return
            if agent.get("agent_status") == status:
                return
            agent["agent_status"] = status
            # Status events carry no `state_change_seq` — the schema has no such
            # field — so without this the agent keeps the number from the last
            # resync and outranks agents that have been waiting far longer.
            self._seq_high += 1
            agent["state_change_seq"] = self._seq_high
            key = self._placement.get(pane_id)
            self._attention = pick_attention(self._agents)
        print(f"{agent.get('label', '?')}: {status}", flush=True)
        if key is not None:
            self._paint_agent(key, agent, pane_id)
        # Any status change can promote or release the reserved key.
        self._paint_attention()

    def _repaint(self):
        with self._lock:
            placement = dict(self._placement)
            agents = dict(self._agents)
        for key in self._slot_keys:
            pane = next((p for p, k in placement.items() if k == key), None)
            if pane is None:
                self._show(key, "", EMPTY_COLOUR)
            else:
                self._paint_agent(key, agents[pane], pane)
        self._paint_attention()

    def _paint_attention(self):
        """Point the reserved key at whoever is waiting, or stand it down."""
        with self._lock:
            pane = self._attention
            agent = self._agents.get(pane) if pane else None
        if agent is None:
            self._show(self._attention_key, *ATTENTION_EMPTY)
        else:
            self._paint_agent(self._attention_key, agent, pane)

    def _paint_agent(self, key, agent, pane):
        status = agent.get("agent_status", herdr.UNKNOWN)
        return self._show(
            key,
            STATUS_LABELS.get(status, status),
            STATUS_COLOURS.get(status, STATUS_COLOURS[herdr.UNKNOWN]),
            agent.get("label", "?"),
            pane,
        )

    def _show(self, key, label, colour, top_label=None, pane=None):
        """Paint a key only when it would change, and record what it now shows.

        Every repaint is a USB write and the board repaints on every reconcile,
        so the cache keeps the device from being saturated. `pane` is not drawn:
        it makes a key that retargets between two agents rendering identically
        still count as a change, and it is what a press on this key resolves to.

        The whole sequence is held under `_paint_lock`. Three threads paint —
        the reconcile loop, the event reader and the offline path — and unless
        painting and recording move together their writes can land out of order,
        leaving a key showing one agent while a press focuses another.
        """
        state = (label, colour, top_label, pane)
        with self._paint_lock:
            if self._stop.is_set():
                # A repaint already in flight must not re-arm a key that `stop`
                # has just cleared: the key callback stays installed until the
                # deck closes, so an armed key there outlives the board.
                return False
            if self._painted.get(key) == state:
                return True
            try:
                self._paint(key, label, colour, top_label)
            except Exception as error:
                # Forget the cached pixels. `set_key_image` sends an image as
                # a sequence of USB reports, so a write that dies part-way
                # leaves the panel holding half the old image and half the new.
                # Keeping the old cache entry would let a later revert to that
                # state hit the cache and skip, stranding the torn image.
                self._painted.pop(key, None)
                # Disarm only if this paint was *retargeting* the key. A failed
                # write usually means the panel was never touched — the
                # transport raises on the first report, and a render failure
                # raises before any USB at all — and even a torn write is
                # normally between two states of the same agent, which the key
                # still unambiguously shows. Disarming unconditionally turned a
                # correct-looking key into a permanently unpressable one for any
                # failure that did not clear itself, such as a missing font.
                # A departed agent repaints its slot with `pane=None`, which
                # differs from the old arm, so that case still disarms.
                if self._shown.get(key, _UNRECORDED) != pane:
                    self._shown.pop(key, None)
                if key not in self._failed:
                    self._failed.add(key)
                    print(f"could not paint key {key}: {error!r}", flush=True)
                return False
            if key in self._failed:
                self._failed.discard(key)
                print(f"key {key} painting again", flush=True)
            self._painted[key] = state
            self._shown[key] = pane
            return True

    def _paint(self, key, label, colour, top_label=None):
        with self._deck:
            self._deck.set_key_image(key, render_key(self._deck, label, colour, top_label))

    def _show_offline(self, error):
        print(f"herdr: {error}", flush=True)
        with self._lock:
            self._agents = {}
            self._placement = {}
            self._attention = None
        # The reserved key carries the bad news; the slots just go dark, so an
        # unreachable Herdr never looks like "no agent needs you".
        self._show(self._attention_key, "herdr?", OFFLINE_COLOUR)
        for key in self._slot_keys:
            self._show(key, "", EMPTY_COLOUR)
