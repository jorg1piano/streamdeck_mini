"""Speech to text via OpenAI's audio transcription endpoint."""

import os

import httpx

API_URL = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_MODEL = "whisper-1"
DEFAULT_LANGUAGE = "en"
TIMEOUT = 120.0

# Sentinel that opts back into the API's own language detection, since an empty
# `STT_LANGUAGE` cannot mean "no language" once there is a default to fall back to.
AUTODETECT = "auto"

MISSING_KEY = "OPENAI_API_KEY is not set. Run `just set-key` to store one in .env."


class TranscriptionError(RuntimeError):
    """The audio could not be turned into text."""


def require_api_key():
    """Return the API key, or explain exactly what is missing.

    Called at startup as well as per request, so a missing key fails when you
    launch the app rather than the first time you hold the button down.
    """
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise TranscriptionError(MISSING_KEY)
    return key


def transcribe(wav_bytes):
    """Return the spoken text in `wav_bytes`.

    `STT_MODEL` swaps the model (`gpt-4o-transcribe` is a drop-in). The language
    is pinned to `en` unless `STT_LANGUAGE` names another ISO-639-1 code such as
    `no`, because autodetection is the weakest part of the pipeline on short
    clips. `STT_LANGUAGE=auto` hands the choice back to the API.
    """
    form = {"model": os.environ.get("STT_MODEL", DEFAULT_MODEL)}
    language = os.environ.get("STT_LANGUAGE", "").strip() or DEFAULT_LANGUAGE
    if language != AUTODETECT:
        form["language"] = language

    try:
        response = httpx.post(
            API_URL,
            headers={"Authorization": f"Bearer {require_api_key()}"},
            data=form,
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as error:
        raise TranscriptionError(f"could not reach the API: {error}") from error

    if response.status_code != httpx.codes.OK:
        raise TranscriptionError(
            f"API returned {response.status_code}: {response.text.strip()[:300]}"
        )

    return response.json().get("text", "").strip()
