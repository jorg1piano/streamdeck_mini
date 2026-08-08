hidapi_prefix := `brew --prefix hidapi 2>/dev/null || echo /opt/homebrew/opt/hidapi`

default:
    @just --list

# Install everything needed to talk to the deck.
setup: _hidapi
    uv sync
    @echo "Ready. Run 'just run'."

_hidapi:
    #!/usr/bin/env bash
    set -euo pipefail
    if brew list hidapi &>/dev/null; then
        echo "hidapi: ok"
        exit 0
    fi
    if ! command -v brew &>/dev/null; then
        echo "Homebrew is required to install hidapi. See https://brew.sh" >&2
        exit 1
    fi
    brew install hidapi

# Quit the Elgato app; it holds an exclusive lock on the USB HID device.
release-device:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! pgrep -x "Stream Deck" &>/dev/null; then
        echo "Device free."
        exit 0
    fi
    echo "Quitting Elgato Stream Deck app..."
    # The app often vanishes before replying, so osascript reports -128 even on
    # success. Trust the process table below, not this exit code.
    osascript -e 'quit app "Elgato Stream Deck"' &>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -x "Stream Deck" &>/dev/null || break
        sleep 0.25
    done
    if pgrep -x "Stream Deck" &>/dev/null; then
        echo "Elgato app is still running; quit it manually and retry." >&2
        exit 1
    fi
    echo "Device free."

# Hand the deck back to the Elgato app.
restore-elgato:
    open -a "Elgato Stream Deck"

# Paint each key a different colour.
run: setup release-device
    DYLD_LIBRARY_PATH="{{ hidapi_prefix }}/lib" uv run main.py

# Print what the library sees, without touching the display.
info: setup release-device
    #!/usr/bin/env bash
    set -euo pipefail
    export DYLD_LIBRARY_PATH="{{ hidapi_prefix }}/lib"
    uv run python - <<'PY'
    import sys
    from StreamDeck.DeviceManager import DeviceManager

    decks = DeviceManager().enumerate()
    if not decks:
        sys.exit(
            "No Stream Deck enumerated.\n"
            "  - Plugged in?           ioreg -p IOUSB -l -w 0 | grep -A3 'Stream Deck'\n"
            "  - Elgato app closed?    just release-device\n"
            "  - PID recognised?       an unlisted product ID enumerates as zero\n"
            "    devices rather than erroring; compare yours against\n"
            "    .venv/lib/python*/site-packages/StreamDeck/ProductIDs.py"
        )
    for deck in decks:
        print(deck.deck_type(), deck.key_count(), "keys", deck.key_image_format())
    PY
