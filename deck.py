"""Shared helpers for talking to the Stream Deck Mini.

Both the colour demo (`main.py`) and the speech-to-text app (`voice.py`) open the
device and paint keys the same way, so that lives here rather than in each.
"""

import contextlib

from PIL import ImageDraw, ImageFont
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper

FONT_PATH = "/System/Library/Fonts/Supplemental/Arial.ttf"
LABEL_SIZE = 13
TOP_LABEL_SIZE = 11
BRIGHTNESS = 60

NO_DECK = (
    "No Stream Deck found. Is it plugged in, and is the Elgato "
    "Stream Deck app closed? Try `just release-device`."
)


def render_key(deck, label, colour, top_label=None):
    """Rasterise a solid-colour key, labelled across the bottom.

    `top_label` adds a smaller second line at the top, which the agent keys use
    to carry the repo name above the status.
    """
    image = PILHelper.create_key_image(deck, background=colour)
    draw = ImageDraw.Draw(image)
    if top_label:
        draw.text(
            (image.width / 2, 5),
            top_label,
            font=ImageFont.truetype(FONT_PATH, TOP_LABEL_SIZE),
            anchor="mt",
            fill="white",
        )
    if label:
        draw.text(
            (image.width / 2, image.height - 6),
            label,
            font=ImageFont.truetype(FONT_PATH, LABEL_SIZE),
            anchor="ms",
            fill="white",
        )
    return PILHelper.to_native_key_format(deck, image)


@contextlib.contextmanager
def open_deck(brightness=BRIGHTNESS):
    """Yield the first deck, blanked and lit, and always hand it back clean."""
    decks = DeviceManager().enumerate()
    if not decks:
        raise SystemExit(NO_DECK)

    deck = decks[0]
    deck.open()
    try:
        print(f"{deck.deck_type()} ({deck.key_count()} keys) — {deck.get_serial_number()}")
        deck.reset()
        deck.set_brightness(brightness)
        yield deck
    finally:
        # The panel keeps the last image forever otherwise, even once we exit.
        print("\nClearing deck.")
        with deck:
            deck.reset()
            deck.close()
