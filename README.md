# steamdeck_mini

Driving an Elgato **Stream Deck Mini: Discord Edition** (`0x0FD9:0x00B3`) directly
over USB HID — no Elgato app involved.

**`just board`** is the point of the repo. Key 0 is dictation: press it once to
start talking and again to stop, and the transcript is pasted into whatever
window has focus. System audio is muted while you record.
Key 1 always points at whichever agent most wants you; keys 2-5 each track one
Herdr agent. Press any of them to jump straight to that agent.

```sh
just setup           # hidapi + venv (idempotent)
just set-key         # store your OpenAI API key in a gitignored .env
just grant-accessibility  # open the right settings pane, wait for the toggle
just doctor          # key, permissions, microphone, deck, Herdr — fix for each
just board           # the whole deck: dictation + agent keys
just voice           # dictation only, no Herdr needed
just run             # paint the six keys, invert on press
just restore-elgato  # hand the device back
just info            # what the library sees, without touching the display
```

Only one of `board`, `voice` and `run` can run at a time — HID access to the
deck is exclusive, so the second one to start gets `Could not open HID device`.

## Running it in the background

```sh
just board-bg      # detach it from this terminal
just board-status  # is it up?
just board-logs    # follow its output
just board-stop
```

**This is deliberately not a launchd agent.** macOS grants Accessibility to the
terminal you launch from, and a launchd-spawned process is not that terminal: a
probe run under `launchctl` reports `CGPreflightPostEventAccess() == False`, so
it could never paste. It would start, fail the permission check, and be
restarted forever. Launched from your terminal, it inherits the grant that
terminal already has.

The cost is that it does not start at login — run `just board-bg` once per
reboot. If you want it truly automatic, the honest options are granting
Accessibility to the `uv`/Python binary itself (which then applies to every
script you run through it), or letting Herdr keep it in a persistent pane.

## The agent keys

**Key 1 is reserved.** It always points at whichever agent most wants you, so
there is one key worth pressing in a fixed place — no hunting across the deck.
Blocked outranks done, because a blocked agent cannot make progress without you
while a done one has already finished; within a status the one waiting longest
wins, so the key settles rather than skipping to whatever changed most
recently. It reads **next** and stays dark when nothing is waiting, and pressing
it then does nothing. It focuses the agent it is *showing*, not whatever is most
urgent at the instant you press, so it never lands somewhere you did not read.

Because the reserved key reaches any agent, it is also how you get to the ones
beyond the four slots.

**Keys 2-5 are the per-agent slots.** Each carries a name and a status,
coloured by what that agent is doing:

| Colour | Status | Means |
| --- | --- | --- |
| grey | `idle` | finished its turn, waiting for you |
| deep orange | `blocked` | wants an answer before it can continue |
| green | `done` | the session ended |
| amber | `working` | busy |
| black | — | no agent in that slot |

Press a lit key and it calls `agent.focus` and raises your terminal.

**Agents keep their key for as long as they exist.** A key must not change
owner while you are looking at it, or you press the key you remember and focus
something else. New agents only take slots that have been freed.

**There are four slots.** A fifth agent gets no slot, and the app says so on
stdout rather than hiding it silently — the reserved key still reaches it.

## Permissions

Three macOS permissions are involved, all granted to **the terminal you launch
from**, all under System Settings -> Privacy & Security. `just doctor` tells you
which one is missing; this is what each is for:

| Permission | Needed for | Symptom when missing |
| --- | --- | --- |
| **Input Monitoring** | reading key presses off the deck | the app runs, nothing happens on press |
| **Microphone** | recording you | transcripts come back empty; `doctor` reports pure silence |
| **Accessibility** | synthesising the Cmd-V that pastes | `voice` refuses to start |

`just grant-accessibility` handles the fiddliest one: it opens the pane, names
the app you actually have to tick (the terminal, not Python), and blocks until
macOS reports the grant. If it times out, macOS wants the terminal quit and
reopened before child processes inherit it.

## The dictation key

Key 0 latches: press once to start recording, press again to stop, transcribe
and paste. It is not held down. The key is also the status light — deep red
**talk** when idle, vivid red **REC** while recording, yellow **...** while the
API is working, dark **error** for a few seconds when something failed. The
reason is printed to the terminal.

**The key lights up on the press, not when the microphone opens.** Opening takes
about a second — the start cue has to finish before the mute lands, and the mute
is two `osascript` round trips at ~130 ms each before PortAudio even starts — and
a key that stays dark through all of that reads as a dropped press. Rendering and
pushing the image is ~1 ms, so the paint goes first and the slow work follows.

**You can start the next recording while the last one is still transcribing.**
Stopping only hands the clip to a background worker, so the key goes straight
back to being pressable — keep talking in bursts and the transcripts catch up
behind you. While a recording is live the key reads **REC** even if clips are
still queued; the terminal reports the queue depth.

Queued clips are transcribed by a single worker, one at a time. Parallel uploads
would not help: text has to arrive in the order you dictated it, so a quick clip
would wait on a slow earlier one either way, and one worker also keeps two
pastes from fighting over the clipboard. Consecutive pastes are spaced a second
apart for that reason (see `RESTORE_DELAY` in `paste.py`).

The only window where a press is ignored is the few milliseconds spent closing
the microphone, which has to be released before it can be reopened. Quitting
waits up to 15 seconds for transcripts still in flight rather than throwing away
words you have already said.

## Configuration

`.env` (gitignored, written by `just set-key`) is loaded into every recipe.

| Variable | Default | |
| --- | --- | --- |
| `OPENAI_API_KEY` | — | required |
| `STT_MODEL` | `whisper-1` | `gpt-4o-transcribe` is a drop-in |
| `STT_LANGUAGE` | `en` | ISO-639-1, e.g. `no`. Pinned because autodetection is the weakest link on short clips; `auto` hands the choice back to the API |

## Notes

**HID access is exclusive.** The Elgato Stream Deck app holds the device open, so
the recipes quit it first. `just restore-elgato` brings it back.

**Herdr's socket takes one request per connection.** The server answers and
closes; even a second `agent.list` on the same socket gets a broken pipe.
`events.subscribe` is the sole exception — that connection then streams events
but accepts nothing further, so changing the subscription set means
reconnecting. `herdr.py` is built around this rather than fighting it.

**A subscription only covers the panes it was opened with.** An agent that
starts later is invisible to it, and there is no global "any agent changed"
subscription to fall back on. So the board pairs the event stream with a
`RECONCILE_SECONDS` timer that asks `agent.list` what is actually true. Events
are the fast path; the timer is what notices new agents — and what guarantees
the keys are right within half a second even if no event ever arrives. Polling
that fast is affordable because `agent.list` costs ~0.4 ms over the local
socket, and the paint cache means a tick that finds nothing changed writes
nothing to the deck.

**Subscribe to one kind of thing per connection.** Mixing the global pane
lifecycle subscriptions into the same batch as the per-pane status ones is what
made the first version sit frozen on its opening colours. The board now
subscribes to `pane.agent_status_changed` and nothing else.

**Subscriptions are dotted, events are underscored** — you subscribe to
`pane.agent_status_changed` and receive `pane_agent_status_changed`. The event
names are derived from the subscription names in `herdr.event_name` so the two
spellings cannot drift; subscribing under an event name is rejected for the
whole batch, silently costing you every subscription in it.

**Agent targets are pane IDs.** `agent.focus` takes `w2:pR`, not a title or a
list index — both are rejected with `agent_not_found`.

**Pasting goes through the clipboard.** macOS has no "insert text into the
focused control" API, so the text is put on the clipboard and Cmd-V is
synthesised. Your previous clipboard *text* is put back a second later, unless
something else claimed the clipboard meanwhile. If you had an image or a file on
the clipboard it cannot be restored, so the transcript is left there instead.

**Three audio cues mark the round trip** (`cues.py`): a *Bottle* when recording
starts, a *Pop* when it stops, and a near-inaudible *Purr* once the text has
been pasted. The start cue plays to completion *before* the mute, because a mute
silences audio that is already playing and because a cue that fires after the
stream opens is a cue you can hear in your own transcript. That is where the
half-second between press and recording comes from.

**The microphone opens on press, not at startup**, so the orange recording
indicator is only lit while you are actually recording. The cost is that the
first fraction of a second can be clipped — start talking just after you press,
not with it.

**Never change the system volume while an input stream is open.** Muting during
dictation is the whole reason this matters: doing it with the stream live wedges
PortAudio's teardown — `Pa_StopStream` *and* `Pa_AbortStream` both block
forever, measurably and repeatably. So the order is fixed: mute before opening
the stream, unmute strictly after closing it. `Recorder.stop` additionally
closes on a worker with a timeout and abandons a stream that will not release,
so a stuck audio layer can never hang the app or leave the machine silent.

**`exit_now` skips PortAudio's atexit handler.** `Pa_Terminate` waits on every
stream, so an abandoned one would hang the process on the way out. The deck is
already reset and the audio restored by then; a dictation app that will not quit
is worse than a leaked device handle the OS reclaims anyway.

**Audio is mono 16 kHz.** Whisper resamples to that anyway, so anything higher
only costs upload time. The 25 MB API limit works out to roughly 13 minutes;
`voice.py` refuses to upload past 12.

**The library is pinned to a git commit, not a PyPI release.** The Discord Edition's
product ID (`0x00b3`) is on master but not in the 0.9.8 release, so the released
version enumerates zero devices on this hardware. Revisit the pin once a release
after 0.9.8 ships.

**`DYLD_LIBRARY_PATH` is exported by the justfile.** `ctypes` does not find
Homebrew's `libhidapi.dylib` on Apple Silicon without it.

**The panel is persistent.** It keeps the last image pushed to it even after the
process exits, so `deck.open_deck()` resets it on the way out.
