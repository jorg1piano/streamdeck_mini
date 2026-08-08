# steamdeck_mini

Driving an Elgato **Stream Deck Mini: Discord Edition** (`0x0FD9:0x00B3`) directly
over USB HID — no Elgato app involved. `main.py` paints each of the six 80x80 keys
a different colour and inverts a key while it is held.

```sh
just setup           # hidapi + venv (idempotent)
just run             # quits the Elgato app, then paints the deck
just restore-elgato  # hand the device back
just info            # what the library sees, without touching the display
```

## Notes

**HID access is exclusive.** The Elgato Stream Deck app holds the device open, so
`just run` quits it first. `just restore-elgato` brings it back.

**The library is pinned to a git commit, not a PyPI release.** The Discord Edition's
product ID (`0x00b3`) is on master but not in the 0.9.8 release, so the released
version enumerates zero devices on this hardware. Revisit the pin once a release
after 0.9.8 ships.

**`DYLD_LIBRARY_PATH` is set by the recipes.** `ctypes` does not find Homebrew's
`libhidapi.dylib` on Apple Silicon without it.

**The panel is persistent.** It keeps the last image pushed to it even after the
process exits, so `main.py` resets the deck in a `finally` block.

If key presses stop being reported, grant your terminal **Input Monitoring** in
System Settings -> Privacy & Security.
