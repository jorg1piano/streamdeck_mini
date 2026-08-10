"""Client for the Herdr socket API.

Three things about the protocol, established against the running server
(v0.8.0, protocol 19) rather than assumed:

- **One request per connection.** The server answers and closes. A second
  request on the same socket gets a broken pipe, even two plain `agent.list`
  calls, so every request opens its own short-lived connection.
- **`events.subscribe` is the exception.** That connection stays open and
  streams events forever, but no further request may be sent on it. Changing
  the subscription set therefore means reconnecting.
- **Agent targets resolve by `pane_id` only.** Titles and list indices are
  rejected with `agent_not_found`.
"""

import json
import os
import socket
from contextlib import closing
from pathlib import Path

SOCKET_PATH = Path(
    os.environ.get("HERDR_SOCKET", Path.home() / ".config" / "herdr" / "herdr.sock")
)
TIMEOUT = 5.0

# Statuses Herdr reports; see the AgentStatus enum in `herdr api schema`.
IDLE = "idle"
WORKING = "working"
BLOCKED = "blocked"
DONE = "done"
UNKNOWN = "unknown"

UNAVAILABLE = (
    f"No Herdr server at {SOCKET_PATH}.\n"
    "Start Herdr (`herdr`) and try again, or check `herdr status`."
)


class HerdrError(RuntimeError):
    """The server refused a request."""


class HerdrUnavailable(HerdrError):
    """The server is not running, or the socket has gone away."""


def _connect():
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect(str(SOCKET_PATH))
    except OSError as error:
        sock.close()
        raise HerdrUnavailable(UNAVAILABLE) from error
    return sock


def _read_line(sock):
    """Read one newline-terminated JSON message."""
    chunks = []
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            raise HerdrUnavailable("Herdr closed the connection without replying.")
        chunks.append(chunk)
        if b"\n" in chunk:
            break
    return b"".join(chunks).split(b"\n", 1)[0]


def request(method, params=None):
    """Send one request on its own connection and return its result."""
    with closing(_connect()) as sock:
        payload = {"id": f"deck:{method}", "method": method, "params": params or {}}
        try:
            sock.sendall((json.dumps(payload) + "\n").encode())
            line = _read_line(sock)
        except OSError as error:
            raise HerdrUnavailable(f"Herdr connection failed: {error}") from error

    message = json.loads(line)
    if "error" in message:
        error = message["error"]
        raise HerdrError(f"{error.get('code')}: {error.get('message')}")
    return message["result"]


def event_name(subscription_type):
    """The event name a subscription delivers under.

    Subscriptions are named with dots (`pane.agent_status_changed`) but the
    events arrive with underscores (`pane_agent_status_changed`). Deriving one
    from the other stops the two spellings drifting apart — subscribing under
    an event name is silently wrong until the server rejects the whole batch.
    """
    return subscription_type.replace(".", "_")


def list_agents():
    """Every agent Herdr knows about, across all workspaces."""
    return request("agent.list")["agents"]


def list_workspaces():
    """Workspaces, keyed by id. `label` is Herdr's human name for each."""
    return {w["workspace_id"]: w for w in request("workspace.list")["workspaces"]}


def list_tabs():
    """Tabs, keyed by id. `label` defaults to the tab's own number."""
    return {t["tab_id"]: t for t in request("tab.list")["tabs"]}


def focus_agent(pane_id):
    """Bring an agent's pane to the front within Herdr."""
    request("agent.focus", {"target": pane_id})


class EventStream:
    """One subscription connection, iterated for `(event, data)` pairs.

    Subscriptions are fixed for the life of the connection, so callers rebuild
    the stream when the set of panes changes.
    """

    def __init__(self, subscriptions):
        self._subscriptions = subscriptions
        self._sock = None
        self._buffer = b""

    def __enter__(self):
        self._sock = _connect()
        # No read timeout: this connection idles between events, sometimes for
        # hours. `close` unblocks it by shutting the socket down.
        self._sock.settimeout(None)
        payload = {
            "id": "deck:events",
            "method": "events.subscribe",
            "params": {"subscriptions": self._subscriptions},
        }
        self._sock.sendall((json.dumps(payload) + "\n").encode())

        # Read the ack before handing the stream back. A rejected subscription
        # otherwise looks like a stream that simply never delivers anything.
        # This buffers rather than reads a raw line, because the first events
        # can arrive in the same packet as the ack.
        self._sock.settimeout(TIMEOUT)
        ack = self._next_message()
        if ack is not None and "error" in ack:
            self.close()
            raise HerdrError(f"subscription refused: {ack['error'].get('message')}")
        self._sock.settimeout(None)
        return self

    def _next_message(self):
        """Pull one JSON message, buffering whatever else arrives with it."""
        while b"\n" not in self._buffer:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise HerdrUnavailable("Herdr closed the subscription.")
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line) if line.strip() else None

    def __exit__(self, *_):
        self.close()

    def close(self):
        sock, self._sock = self._sock, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already gone
        sock.close()

    def __iter__(self):
        while True:
            # Read the socket into a local. `close` clears the attribute from
            # another thread, and testing it then using it raced: the recv
            # raised AttributeError, which is not an OSError and so escaped the
            # handler below as a traceback on the reader thread.
            sock = self._sock
            if sock is None:
                return
            while b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                message = json.loads(line)
                if "error" in message:
                    raise HerdrError(str(message["error"]))
                event = message.get("event")
                if event:  # the subscription_started ack has no event name
                    yield event, message.get("data", {})
            try:
                chunk = sock.recv(65536)
            except OSError:
                return  # closed underneath us, by `close` or by the server
            if not chunk:
                return
            self._buffer += chunk
