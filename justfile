# Secrets live in a gitignored .env; `just set-key` writes it.
set dotenv-load := true

hidapi_prefix := `brew --prefix hidapi 2>/dev/null || echo /opt/homebrew/opt/hidapi`

# ctypes does not find Homebrew's libhidapi.dylib on Apple Silicon without this.
export DYLD_LIBRARY_PATH := hidapi_prefix / "lib"

default:
    @just --list

# Install everything needed to talk to the deck.
setup: _hidapi
    uv sync
    @echo "Ready. Run 'just doctor'."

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

# Store the OpenAI API key in a gitignored .env (never in shell history).
set-key:
    #!/usr/bin/env bash
    set -euo pipefail
    read -rsp "OpenAI API key: " key
    echo
    if [ -z "$key" ]; then
        echo "Nothing entered; .env left alone." >&2
        exit 1
    fi
    touch .env
    # Rewrite rather than append, so re-running replaces the old key.
    grep -v '^OPENAI_API_KEY=' .env > .env.new || true
    printf 'OPENAI_API_KEY=%s\n' "$key" >> .env.new
    mv .env.new .env
    # After the mv, not before — otherwise this chmods the file we discard.
    chmod 600 .env
    echo "Wrote OPENAI_API_KEY to .env"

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

# Open the Accessibility pane and wait until the paste permission is granted.
grant-accessibility: setup
    #!/usr/bin/env bash
    set -euo pipefail
    # A fresh process each time: TCC answers are cached for the life of one.
    granted() {
        uv run python -c 'import Quartz, sys; sys.exit(0 if Quartz.CGPreflightPostEventAccess() else 1)'
    }
    if granted; then
        echo "Accessibility: ok"
        exit 0
    fi
    app="${TERM_PROGRAM:-your terminal}"
    echo "Enable *${app}* in the list that is about to open:"
    echo "  1. System Settings -> Privacy & Security -> Accessibility"
    echo "  2. Toggle ${app} on (unlock with Touch ID if the list is greyed out)"
    echo "  3. Come back here — this waits for you."
    open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
    for _ in $(seq 1 60); do
        sleep 2
        if granted; then
            echo "Accessibility: ok"
            exit 0
        fi
    done
    echo >&2
    echo "Still not granted after two minutes." >&2
    echo "If you did toggle ${app} on, macOS wants it restarted before child" >&2
    echo "processes inherit the grant: quit ${app} entirely, reopen, and rerun." >&2
    exit 1

# The whole deck: dictation on key 0, Herdr agents on keys 1-5.
board: setup release-device
    uv run board.py

# Dictation only — no Herdr needed. Use `just board` for the full deck.
voice: setup release-device
    uv run voice.py

logfile := env_var('HOME') / "Library/Logs/steamdeck-mini.log"

# Run the board detached, so it survives closing this terminal pane.
board-bg: setup release-device
    #!/usr/bin/env bash
    set -euo pipefail
    # Deliberately not a launchd agent. macOS grants Accessibility to the
    # terminal you launch from, and a launchd-spawned process is not that
    # terminal: it gets CGPreflightPostEventAccess() == False and can never
    # paste. Launched from here it inherits the grant the terminal already has.
    if pgrep -f "board\.py|voice\.py" >/dev/null; then
        echo "A deck app is already running (HID access is exclusive):" >&2
        pgrep -fl "board\.py|voice\.py" >&2
        exit 1
    fi
    mkdir -p "$(dirname "{{ logfile }}")"
    nohup uv run board.py >> "{{ logfile }}" 2>&1 &
    sleep 3
    if ! pgrep -f "board\.py" >/dev/null; then
        echo "It exited immediately. Last lines of the log:" >&2
        tail -20 "{{ logfile }}" >&2
        exit 1
    fi
    echo "Running in the background. 'just board-logs' to watch, 'just board-stop' to stop."

# Stop the detached board.
board-stop:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! pgrep -f "board\.py" >/dev/null; then
        echo "Not running."
        exit 0
    fi
    pkill -f "board\.py"
    for _ in $(seq 1 20); do
        pgrep -f "board\.py" >/dev/null || break
        sleep 0.25
    done
    echo "Stopped."

# Is the detached board running?
board-status:
    #!/usr/bin/env bash
    set -euo pipefail
    if pgrep -fl "board\.py"; then
        echo "Log: {{ logfile }}"
    else
        echo "Not running. Start it with 'just board-bg'."
        exit 1
    fi

# Follow the detached board's output.
board-logs:
    tail -f "{{ logfile }}"

# Verify the key, the three macOS permissions, the mic and the deck.
doctor: setup release-device
    uv run doctor.py

# Paint each key a different colour.
run: setup release-device
    uv run main.py

# Print what the library sees, without touching the display.
info: setup release-device
    #!/usr/bin/env bash
    set -euo pipefail
    uv run python - <<'PY'
    import sys
    from StreamDeck.DeviceManager import DeviceManager

    decks = DeviceManager().enumerate()
    if not decks:
        sys.exit("No Stream Deck enumerated. Run `just doctor` for the likely causes.")
    for deck in decks:
        print(deck.deck_type(), deck.key_count(), "keys", deck.key_image_format())
    PY
