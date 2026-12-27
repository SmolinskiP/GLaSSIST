"""Filters for the microphone audio sent to Home Assistant in ESPHome mode."""
import collections
import math

import numpy as np

REFERENCE_SECONDS = 5.0
LEVEL_SECONDS = 0.1
SILENT_DB = -96.0


class NoiseGate:
    """Replace audio much quieter than the speaker's voice with silence (#77).

    Home Assistant's speech detection ignores loudness, so a TV in the background keeps it
    listening. The voice level is a high percentile of the recent levels: a single bang
    does not raise it, and until somebody speaks the background itself is the reference.
    """

    def __init__(self, sample_rate: int, threshold_db: float, hold_ms: int, skip_seconds: float = 0.0) -> None:
        self._rate = sample_rate
        self._skip = int(sample_rate * skip_seconds)
        self._threshold = threshold_db
        self._hold = hold_ms / 1000
        self._quiet_for = 0.0
        self._recent = collections.deque()      # (seconds, mean square) of the last LEVEL_SECONDS
        self._levels = collections.deque()      # (seconds, dB) of the last REFERENCE_SECONDS

    @staticmethod
    def _push(items, seconds, value, limit):
        items.append((seconds, value))
        total = sum(item[0] for item in items)
        while len(items) > 1 and total - items[0][0] >= limit:
            total -= items.popleft()[0]
        return total

    def process(self, chunk: bytes) -> bytes:
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768
        if not samples.size:
            return chunk
        if self._skip > 0:
            self._skip -= samples.size
            return chunk
        seconds = samples.size / self._rate
        total = self._push(self._recent, seconds, float(np.mean(samples ** 2)), LEVEL_SECONDS)
        power = sum(length * value for length, value in self._recent) / total
        level = 10 * math.log10(power) if power > 0 else SILENT_DB
        self._push(self._levels, seconds, level, REFERENCE_SECONDS)
        voice = float(np.percentile([value for _, value in self._levels], 90))

        if level >= voice - self._threshold:
            self._quiet_for = 0.0
            return chunk
        self._quiet_for += seconds
        return bytes(len(chunk)) if self._quiet_for > self._hold else chunk


class SpeechStartDetector:
    """Tells whether somebody has started speaking (#80)."""

    FRAME_MS = 20
    WINDOW_FRAMES = 25      # 500 ms
    SPEECH_FRAMES = 15      # 300 ms of it voiced

    def __init__(self, sample_rate: int, mode: int, skip_seconds: float = 0.0) -> None:
        import webrtcvad
        self._vad = webrtcvad.Vad(mode)
        self._rate = sample_rate
        self._frame_bytes = sample_rate * self.FRAME_MS // 1000 * 2
        self._skip = int(sample_rate * skip_seconds) * 2
        self._buffer = b""
        self._voiced = collections.deque(maxlen=self.WINDOW_FRAMES)
        self.detected = False

    def process(self, chunk: bytes) -> None:
        if self.detected:
            return
        if self._skip > 0:
            self._skip -= len(chunk)
            return
        self._buffer += chunk
        while len(self._buffer) >= self._frame_bytes:
            frame, self._buffer = self._buffer[:self._frame_bytes], self._buffer[self._frame_bytes:]
            self._voiced.append(self._vad.is_speech(frame, self._rate))
        self.detected = sum(self._voiced) >= self.SPEECH_FRAMES
