"""Load `.env` in the app itself, not only in `just`.

`set dotenv-load` in the justfile only helps when a recipe is what starts the
process. Anything else — launchd, a bare `python board.py`, a debugger — gets no
API key and fails at startup for a reason that looks nothing like the cause.
"""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / ".env"


def load_env(path=ENV_FILE):
    """Read `KEY=value` lines into the environment without overriding it.

    Real environment variables win, so `STT_MODEL=... just board` still does
    what you would expect.
    """
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return {}  # no .env is normal; the caller reports a missing key itself

    loaded = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded
