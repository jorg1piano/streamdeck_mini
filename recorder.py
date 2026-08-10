"""Microphone capture for dictation.

Records mono 16 kHz PCM for as long as the button is latched on and hands it
back as a WAV file in memory. 16 kHz because the transcription API resamples to
that anyway, so anything higher only costs upload time.
"""

import io
import os
import sys
import threading
import wave

import sounddevice as sd

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2  # int16
BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH

# How long to wait for PortAudio to release the device before giving up on it.
CLOSE_TIMEOUT = 2.0


class Recorder:
    """One microphone stream, opened on `start` and drained by `stop`.

    The stream is opened per recording rather than held open, so macOS only
    shows the orange microphone indicator while you are actually talking.
    """

    def __init__(self, device=None):
        self._device = device
        self._stream = None
        self._chunks = None

    @property
    def recording(self):
        return self._stream is not None

    def start(self):
        if self._stream is not None:
            raise RuntimeError("already recording")

        # Each recording owns its buffer, and the callback closes over it. That
        # way a stream we had to abandon cannot append into the next recording,
        # and the callback needs no lock — audio callbacks must never block.
        chunks = []

        def on_audio(indata, frames, time_info, status):
            # PortAudio reuses this buffer for the next callback, so copy it.
            chunks.append(bytes(indata))

        stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            device=self._device,
            callback=on_audio,
        )
        stream.start()
        self._stream, self._chunks = stream, chunks

    def stop(self):
        """Release the device and return `(wav_bytes, seconds)`."""
        stream, self._stream = self._stream, None
        chunks, self._chunks = self._chunks, None
        if stream is None:
            raise RuntimeError("not recording")

        close_without_blocking(stream)
        pcm = b"".join(chunks)
        return to_wav(pcm), len(pcm) / BYTES_PER_SECOND


def close_without_blocking(stream):
    """Close a stream, but never let a stuck audio layer hang the caller.

    Both `Pa_StopStream` and `Pa_AbortStream` have been observed to block
    forever on CoreAudio when a system volume change lands next to the
    teardown, which is exactly what muting during dictation does. The samples
    are already ours by this point, so a stream that will not close is
    abandoned rather than waited on.
    """
    def close():
        try:
            stream.abort()
            stream.close()
        except Exception:
            pass  # nothing useful left to do with a stream this broken

    worker = threading.Thread(target=close)
    worker.daemon = True
    worker.start()
    worker.join(CLOSE_TIMEOUT)
    if worker.is_alive():
        print("warning: audio device did not release; abandoning the stream", flush=True)


def exit_now(code=0):
    """Exit immediately, skipping PortAudio's atexit teardown.

    `Pa_Terminate` waits on every stream, so one we had to abandon would hang
    the process on the way out. A dictation app that will not quit is worse
    than one that leaks a device handle the OS reclaims for us anyway. Call
    this only once the deck has been reset and the audio unmuted.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def to_wav(pcm):
    """Wrap raw little-endian int16 PCM in a WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(SAMPLE_WIDTH)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)
    return buffer.getvalue()
