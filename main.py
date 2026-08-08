"""Paint each key of a Stream Deck Mini a different solid colour.

Requires exclusive USB HID access, so the Elgato Stream Deck app must not be
running: `just run` handles that for you.
"""

import signal
import threading

from PIL import Image, ImageDraw, ImageFont
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper

# One colour per key, in key order (top-left to bottom-right on the 3x2 grid).
COLOURS = [
    ("red", (220, 50, 47)),
    ("orange", (203, 75, 22)),
    ("yellow", (181, 137, 0)),
    ("green", (133, 153, 0)),
    ("blue", (38, 139, 210)),
    ("violet", (108, 113, 196)),
]

FONT_PATH = "/System/Library/Fonts/Supplemental/Arial.ttf"
BRIGHTNESS = 60


def render_key(deck, label, colour):
    """Rasterise a solid-colour key with its name across the bottom."""
    image = PILHelper.create_key_image(deck, background=colour)
    draw = ImageDraw.Draw(image)
    draw.text(
        (image.width / 2, image.height - 6),
        label,
        font=ImageFont.truetype(FONT_PATH, 13),
        anchor="ms",
        fill="white",
    )
    return PILHelper.to_native_key_format(deck, image)


def on_key_press(deck, key, pressed):
    """Invert a key while it is held, so we can see input working too."""
    if key >= len(COLOURS):
        return

    label, colour = COLOURS[key]
    if pressed:
        inverted = tuple(255 - channel for channel in colour)
        image = PILHelper.create_key_image(deck, background=inverted)
        native = PILHelper.to_native_key_format(deck, image)
        print(f"key {key} ({label}) down", flush=True)
    else:
        native = render_key(deck, label, colour)
        print(f"key {key} ({label}) up", flush=True)

    with deck:
        deck.set_key_image(key, native)


def main():
    decks = DeviceManager().enumerate()
    if not decks:
        raise SystemExit(
            "No Stream Deck found. Is it plugged in, and is the Elgato "
            "Stream Deck app closed? Try `just release-device`."
        )

    deck = decks[0]
    deck.open()
    try:
        print(f"{deck.deck_type()} ({deck.key_count()} keys) — {deck.get_serial_number()}")
        deck.reset()
        deck.set_brightness(BRIGHTNESS)

        for key, (label, colour) in enumerate(COLOURS[: deck.key_count()]):
            deck.set_key_image(key, render_key(deck, label, colour))

        deck.set_key_callback(on_key_press)

        print("Press keys to test input. Ctrl-C to exit.", flush=True)
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        stop.wait()
    finally:
        # The panel keeps the last image forever otherwise, even once we exit.
        print("\nClearing deck.")
        with deck:
            deck.reset()
            deck.close()


if __name__ == "__main__":
    main()
