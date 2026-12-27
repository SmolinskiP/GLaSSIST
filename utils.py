"""
Application utility functions module.
"""
import os
import logging
import time
import queue
import threading
from datetime import datetime
from dotenv import load_dotenv
import requests
import sounddevice as sd
import soundfile as sf
import numpy as np
import io
import platform_utils

load_dotenv(platform_utils.get_env_file_path())

def safe_print(text):
    """
    Print text safely, handling Unicode encoding issues on Windows.
    
    Args:
        text: The text to print (string)
    """
    try:
        print(text)
    except UnicodeEncodeError:
        # Handle encoding issues by encoding to UTF-8 with error replacement
        safe_text = str(text).encode('utf-8', errors='replace').decode('utf-8')
        print(safe_text)

def setup_logger():
    """Return the shared logger; repeated calls do not recreate files/handlers."""
    from logging_config import configure_logging
    configure_logging(
        os.environ.get('GLASSIST_PREVIEW_PROCESS') != '1' and get_env_bool('DEBUG', False),
        platform_utils.get_config_dir() / 'logs',
    )
    return logging.getLogger('haassist')


def get_env_bool(key, default=False):
    """Get environment variable as boolean with safe parsing."""
    value = get_env(key, str(default).lower())
    
    if isinstance(value, str):
        return value.lower() in ('true', '1', 'yes', 'y', 't')
    else:
        return bool(value)

def get_env(key, default=None, as_type=str):
    """Get environment variable and optionally convert to specified type."""
    value = _read_from_env_file(key)
    
    if value is None:
        value = os.getenv(key, default)
    
    if value is None:
        return None
    
    if as_type == bool:
        # Safe boolean parsing
        if isinstance(value, str):
            return value.lower() in ('true', '1', 'yes', 'y', 't')
        else:
            return bool(value)
    
    try:
        return as_type(value)
    except (ValueError, TypeError):
        logger.warning(f"Cannot convert '{value}' to type {as_type.__name__} for key {key}")
        return default

def _read_from_env_file(key):
    """Read value directly from .env file."""
    possible_paths = [
        str(platform_utils.get_env_file_path()),
        os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'),
        '.env'
    ]

    for path in possible_paths:
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith('#'):
                            parts = line.split('=', 1)
                            if len(parts) == 2:
                                env_key, env_value = parts
                                if env_key.strip() == key:
                                    return env_value.strip()
            except Exception as e:
                logger.warning(f"Error reading .env file: {e}")
    
    return None

ANIMATION_THEMES = {
    "classic": "Classic ring",
    "hud": "HUD",
    "ember": "Ember",
    "campfire": "Campfire",
    "wireframe": "Wireframe",
    "void": "Void",
    "summoning-circle": "Summoning Circle",
    "golden-arcs": "Golden Arcs",
    "enso": "Ensō",
    "shade": "Shade",
    "black-hole": "Black Hole",
    "constellation": "Constellation",
    "vinyl": "Vinyl",
    "vortex": "Vortex",
    "pentagram": "Pentagram",
    "crystal-shrine": "Crystal Shrine",
    "norse-runes": "Norse Runes",
    "orbital-ring": "Orbital Ring",
    "golden-triangles": "Golden Triangles",
    "bullet-hell": "Bullet Hell",
    "masquerade": "Masquerade",
    "shards": "Shards",
    "logogram": "Logogram",
    "reactor": "Reactor",
    "lens": "Lens",
    "neon-disc": "Neon Disc",
    "triquetra": "Triquetra",
    "maze": "Maze",
    "hex-field": "Hex Field",
    "glyph-ring": "Glyph Ring",
    "tendrils": "Tendrils",
    "aurora": "Aurora",
    "jellyfish": "Jellyfish",
    "thunderstorm": "Thunderstorm",
    "tree": "Tree",
    "ice-crystal": "Ice Crystal",
    "ocean": "Ocean",
    "chladni-pattern": "Chladni Pattern",
    "atom": "Atom",
    "dna": "DNA",
    "oscilloscope": "Oscilloscope",
    "radar": "Radar",
    "ferrofluid": "Ferrofluid",
    "stained-glass": "Stained Glass",
    "kaleidoscope": "Kaleidoscope",
    "soap-bubble": "Soap Bubble",
    "starry-night": "Starry Night",
    "clockwork": "Clockwork",
    "lighthouse": "Lighthouse",
    "origami": "Origami",
    "ink-in-water": "Ink in Water",
    "nebula": "Nebula",
    "spiral-galaxy": "Spiral Galaxy",
    "pulsar": "Pulsar",
    "eclipse": "Eclipse",
    "comet": "Comet",
    "armillary-sphere": "Armillary Sphere",
    "meteor-shower": "Meteor Shower",
    "fractal": "Fractal",
    "phoenix": "Phoenix",
    "glowing-coals": "Glowing Coals",
    "plasma-globe": "Plasma Globe",
    "volcano": "Volcano",
    "fireworks": "Fireworks",
    "eye": "Eye",
    "swarm": "Swarm",
    "glowing-plankton": "Glowing Plankton",
    "window-frost": "Window Frost",
    "tarot-card": "Tarot Card",
    "alchemists-flask": "Alchemist’s Flask",
    "heart": "Heart",
}
ANIMATION_THEME_ALIASES = {"ognisko": "campfire", "pustka": "void"}
ANIMATION_SIZE_MIN = 50
ANIMATION_SIZE_MAX = 150

ANIMATION_OUTPUTS = {
    "none": ("No animations", False, False),
    "window": ("GLaSSIST window only", True, False),
    "wallpaper": ("Wallpaper only", False, True),
    "both": ("GLaSSIST window and wallpaper", True, True),
}


def get_animation_output():
    """Translate the two existing settings into a single output choice."""
    enabled = (
        get_env_bool("HA_ANIMATIONS_ENABLED", True),
        get_env_bool("HA_WALLPAPER_ENABLED", False),
    )
    return next(
        key for key, (_, window, wallpaper) in ANIMATION_OUTPUTS.items()
        if (window, wallpaper) == enabled
    )


def get_animation_theme():
    """Return a supported overlay theme, with the original ring as the default."""
    theme = get_env("HA_ANIMATION_THEME", "classic").strip().lower()
    theme = ANIMATION_THEME_ALIASES.get(theme, theme)
    return theme if theme in ANIMATION_THEMES else "classic"


def get_animation_size():
    """Return the size as a percentage of the selected theme's standard size."""
    size = get_env("HA_ANIMATION_SIZE", 100, int)
    return max(ANIMATION_SIZE_MIN, min(ANIMATION_SIZE_MAX, size))


def get_mic_on_demand():
    """Open the microphone only during conversations (#72).

    The wake word needs a live microphone, so this applies only with it disabled.
    """
    return get_env_bool("HA_MIC_ON_DEMAND", False) and not get_env_bool("HA_WAKE_WORD_ENABLED", False)

def get_output_device_index():
    """Return configured output device index or None for automatic selection."""
    output_device = get_env("HA_OUTPUT_DEVICE_INDEX", -1, int)
    if output_device is None or output_device < 0:
        return None
    return output_device

def get_output_sample_rate():
    """Return configured output sample rate or None for automatic selection."""
    output_rate = get_env("HA_OUTPUT_SAMPLE_RATE", -1, int)
    if output_rate is None or output_rate <= 0:
        return None
    return output_rate

def get_output_format():
    """Return (sample rate, channels) that suit the selected output device."""
    rate, channels = 48000, 2
    try:
        device = sd.query_devices(get_output_device_index(), 'output')
        rate = int(device['default_samplerate'])
        channels = min(2, device['max_output_channels'])
    except Exception as e:
        logger.warning(f"Cannot read the output device format: {e}")
    return get_output_sample_rate() or rate, channels


def normalize_audio_device_name(value):
    """Repair PortAudio UTF-8 names misdecoded by Windows legacy code pages.

    Strict round trips leave correctly decoded Unicode intact. Normalize only
    after repair: decomposing the mojibake first destroys reversible bytes.
    """
    import unicodedata
    if isinstance(value, bytes):
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            value = value.decode('mbcs' if os.name == 'nt' else 'cp1252', errors='replace')
    value = str(value).replace('\x00', '').strip()
    for encoding in ('cp1250', 'cp1252', 'latin1'):
        try:
            repaired = value.encode(encoding).decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if repaired != value:
            value = repaired
            break
    return unicodedata.normalize('NFC', value)


def get_available_output_devices():
    """Return a list of available output devices."""
    devices = []
    try:
        for index, device_info in enumerate(sd.query_devices()):
            if device_info.get('max_output_channels', 0) > 0:
                device_name = device_info.get('name', f"Output {index}")
                device_name = normalize_audio_device_name(device_name)
                if not device_name:
                    device_name = f"Output {index}"
                
                devices.append({
                    'index': index,
                    'name': device_name,
                    'channels': device_info.get('max_output_channels', 0),
                    'sample_rate': device_info.get(
                        'default_samplerate',
                        device_info.get('defaultSampleRate', 'unknown')
                    )
                })
    except Exception as e:
        logger.error(f"Failed to query output devices: {e}")
    
    return devices

def _resample_audio(audio_data, original_rate, target_rate):
    """Resample audio data to the target rate."""
    if original_rate == target_rate or target_rate is None:
        return audio_data

    try:
        from scipy.signal import resample_poly
    except Exception as e:
        logger.warning(f"Resampling unavailable: {e}")
        return audio_data

    try:
        import math
        original_rate = int(original_rate)
        target_rate = int(target_rate)
        if original_rate <= 0 or target_rate <= 0:
            return audio_data

        divisor = math.gcd(original_rate, target_rate)
        up = target_rate // divisor
        down = original_rate // divisor

        data = audio_data
        if data.dtype == np.int16:
            data = data.astype(np.float32) / 32768.0
        elif data.dtype.kind in ("i", "u"):
            data = data.astype(np.float32)
        else:
            data = data.astype(np.float32)

        return resample_poly(data, up, down, axis=0)
    except Exception as e:
        logger.warning(f"Failed to resample audio: {e}")
        return audio_data

def get_timestamp():
    """Return current timestamp in milliseconds."""
    return int(time.time() * 1000)

def get_datetime_string():
    """Return formatted date and time string."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def _looks_like_mp3(content):
    """True for an ID3 tag or an MPEG audio frame sync at the start."""
    return content[:3] == b'ID3' or (len(content) > 1 and content[0] == 0xFF
                                     and content[1] & 0xE0 == 0xE0)

def _decode_audio_bytes(content, logger):
    """
    Decode downloaded audio into (float32 data, samplerate).
    MP3 goes through miniaudio first: it decodes frame by frame to the end,
    while libsndfile trusts the length estimate of VBR files without a Xing
    header and drops the tail (issue #55). Windows has no ffmpeg for audioread.
    """
    if _looks_like_mp3(content):
        try:
            import miniaudio
            decoded = miniaudio.mp3_read_f32(content)
            data = np.asarray(decoded.samples, dtype=np.float32)
            if decoded.nchannels > 1:
                data = data.reshape((-1, decoded.nchannels))
            logger.info(f"Decoded with miniaudio: {len(data)} frames, "
                        f"{decoded.sample_rate}Hz, {decoded.nchannels}ch")
            return data, decoded.sample_rate
        except ImportError:
            pass  # only installed on Windows (requirements.txt)
        except Exception as e:
            logger.warning(f"miniaudio failed, trying audioread: {e!r}")

    import tempfile
    tmp_path = None
    try:
        import audioread
        with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)

        with audioread.audio_open(tmp_path) as f:
            samplerate = f.samplerate
            channels = f.channels
            audio_bytes = b''.join(f)

        data = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if channels == 2:
            data = data.reshape((-1, 2))
        logger.info(f"Decoded with audioread: {len(data)} samples, {samplerate}Hz, {channels}ch")
        return data, samplerate
    except Exception as e:
        # NoBackendError (no ffmpeg/gstreamer) has an empty message, hence repr
        logger.warning(f"audioread failed, falling back to soundfile: {e!r}")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return sf.read(io.BytesIO(content))


# ---------------------------------------------------------------------------
# Streaming TTS playback
#
# Home Assistant can stream TTS audio while the LLM is still writing the
# answer (TTS streaming, HA 2025.7+). Downloading the whole response before
# playing (requests.get + response.content) makes the user wait until the
# last sentence is synthesized. These helpers start playback as soon as the
# first audio bytes arrive and fall back to the old path if anything fails
# before playback starts.
# ---------------------------------------------------------------------------

class _StreamingNotPossible(Exception):
    """Raised before any audio was played; caller falls back to full download."""


def _sniff_audio_format(head):
    """Return 'wav', 'flac', 'mp3', 'ogg' or None from the first bytes."""
    if head[:4] == b'RIFF' and head[8:12] == b'WAVE':
        return 'wav'
    if head[:4] == b'fLaC':
        return 'flac'
    if head[:4] == b'OggS':
        return 'ogg'
    if _looks_like_mp3(head):
        return 'mp3'
    return None


class _ByteFeeder:
    """Pull-based reader over an iterator of byte chunks (blocking)."""

    _END = object()
    _MAX_CHUNKS = 8192      # 8 MB; long media must not be downloaded into memory at once

    def __init__(self, chunks, cancel_event=None):
        self._buf = bytearray()
        self._eof = False
        self._cancel_event = cancel_event
        # A stalled server would block next() until the read timeout; reading
        # in another thread lets a cancel stop playback right away.
        self._chunks = queue.Queue(self._MAX_CHUNKS)
        self._closed = False
        threading.Thread(target=self._pump, args=(chunks,), daemon=True,
                         name='tts-stream-reader').start()

    def _pump(self, chunks):
        try:
            for chunk in chunks:
                if not self._put(chunk):
                    break
        except Exception as e:
            self._put(e)
        finally:
            self._put(self._END)

    def _put(self, item):
        """Wait for space in the queue; False once nobody reads it anymore."""
        while not (self._closed or (self._cancel_event is not None and self._cancel_event.is_set())):
            try:
                self._chunks.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def close(self):
        self._closed = True

    def _fill(self, n):
        while len(self._buf) < n and not self._eof:
            if self._cancel_event is not None and self._cancel_event.is_set():
                self._eof = True
                break
            try:
                chunk = self._chunks.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is self._END:
                self._eof = True
                break
            if isinstance(chunk, Exception):
                self._eof = True
                raise chunk
            if chunk:
                self._buf += chunk

    def peek(self, n):
        self._fill(n)
        return bytes(self._buf[:n])

    def read(self, n):
        """Block until n bytes are available or the stream ends."""
        self._fill(n)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_available(self, max_bytes, min_bytes=1):
        """Wait for min(max_bytes, min_bytes) bytes (or EOF), then return
        up to max_bytes of whatever is buffered."""
        self._fill(min(max_bytes, max(1, min_bytes)))
        out = bytes(self._buf[:max_bytes])
        del self._buf[:max_bytes]
        return out


def _parse_wav_header(feeder):
    """Consume a PCM WAV header, including HA's placeholder data size."""
    import struct
    riff = feeder.read(12)
    if len(riff) < 12 or riff[:4] != b'RIFF' or riff[8:12] != b'WAVE':
        raise _StreamingNotPossible('not a WAV stream')
    fmt = None
    while True:
        hdr = feeder.read(8)
        if len(hdr) < 8:
            raise _StreamingNotPossible('WAV stream ended before data chunk')
        cid, size = hdr[:4], struct.unpack('<I', hdr[4:])[0]
        if cid == b'data':
            break
        if size > 1024 * 1024:
            raise _StreamingNotPossible('oversized WAV header chunk')
        body = feeder.read(size + (size & 1))
        if cid == b'fmt ':
            tag, ch, rate, _, _, bits = struct.unpack('<HHIIHH', body[:16])
            if tag == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE
                tag = struct.unpack('<H', body[24:26])[0]
            fmt = (tag, ch, rate, bits)
    if fmt is None:
        raise _StreamingNotPossible('WAV stream without fmt chunk')
    tag, ch, rate, bits = fmt
    if tag != 1 or bits != 16 or not ch or not rate:
        raise _StreamingNotPossible(f'unsupported WAV encoding tag={tag} bits={bits}')
    remaining = None if size in (0, 0xFFFFFFFF) else size
    return rate, ch, remaining


def _iter_pcm_blocks(feeder, fmt, target_rate):
    """Yield (int16 numpy block shaped (frames, channels), samplerate, channels)."""
    if fmt == 'wav':
        rate, ch, remaining = _parse_wav_header(feeder)
        frame = ch * 2
        pending = b''
        while remaining != 0:
            max_bytes = 2048 if remaining is None else min(2048, remaining)
            data = feeder.read_available(max_bytes)
            if not data:
                break
            if remaining is not None:
                remaining -= len(data)
            data = pending + data
            usable = len(data) - (len(data) % frame)
            pending = data[usable:]
            if usable:
                block = np.frombuffer(data[:usable], dtype='<i2').reshape(-1, ch)
                yield block, rate, ch
        return

    try:
        import miniaudio
    except ImportError:
        raise _StreamingNotPossible('miniaudio not available for compressed audio')

    formats = {'mp3': miniaudio.FileFormat.MP3,
               'flac': miniaudio.FileFormat.FLAC,
               'ogg': miniaudio.FileFormat.VORBIS}

    class _Source(miniaudio.StreamableSource):
        def read(self, num_bytes):
            # Decoders ask for large reads (64 KB for MP3). Blocking until that
            # much has arrived would delay playback by several sentences, so
            # hand over whatever is buffered; b'' only at the real end.
            # Small requests (headers, metadata) are filled completely because
            # some decoders (FLAC) fail on short reads during init.
            return feeder.read_available(num_bytes, min_bytes=8192)

    ch = 1
    source = _Source()
    stream = miniaudio.stream_any(
        source, source_format=formats[fmt],
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=ch, sample_rate=target_rate, frames_to_read=2048)
    try:
        for frames in stream:
            if len(frames):
                block = np.frombuffer(frames, dtype=np.int16).reshape(-1, ch)
                yield block, target_rate, ch
    finally:
        try:
            source.close()
        except Exception:
            pass


def _play_stream_from_url(full_url, animation_server, output_device_index, logger, cancel_event,
                          volume=None, any_rate=False):
    """Download and play TTS audio at the same time. Returns True on success.

    Raises _StreamingNotPossible if nothing has been played yet, so the caller
    can fall back to the non-streaming path.
    """
    t0 = time.perf_counter()
    try:
        response = requests.get(full_url, stream=True, timeout=(5, 120))
    except Exception as e:
        raise _StreamingNotPossible(f'request failed: {e!r}')
    if response.status_code != 200:
        response.close()
        raise _StreamingNotPossible(f'HTTP {response.status_code}')

    feeder = None
    try:
        try:
            feeder = _ByteFeeder(iter(response.iter_content(chunk_size=1024)), cancel_event)
            head = feeder.peek(12)
        except Exception as e:
            raise _StreamingNotPossible(f'cannot read response stream: {e!r}')
        fmt = _sniff_audio_format(head)
        logger.info(f"Streaming TTS: format={fmt}, first bytes after "
                    f"{time.perf_counter() - t0:.2f}s")
        if fmt is None:
            raise _StreamingNotPossible(f'unknown audio format {head[:4]!r}')

        configured_rate = get_output_sample_rate()
        if configured_rate:
            target_rate = configured_rate
        else:
            try:
                dev = sd.query_devices(output_device_index, 'output')
                target_rate = int(dev['default_samplerate'])
            except Exception:
                target_rate = 48000

        stream = None
        played = False
        try:
            for block, rate, ch in _iter_pcm_blocks(feeder, fmt, target_rate):
                if cancel_event is not None and cancel_event.is_set():
                    return False
                if stream is None:
                    if configured_rate and rate != configured_rate and not any_rate:
                        raise _StreamingNotPossible(
                            f'WAV rate {rate} differs from configured output rate')
                    stream = sd.OutputStream(device=output_device_index,
                                             samplerate=rate, channels=ch,
                                             dtype='int16', latency='low')
                    stream.start()
                    logger.info(f"Streaming TTS: playback started after "
                                f"{time.perf_counter() - t0:.2f}s ({rate} Hz, {ch} ch)")
                played = True
                if animation_server is not None:
                    mono = block[:, 0] if block.ndim > 1 else block
                    _send_fft_to_animation(mono, animation_server)
                stream.write(_apply_volume(block, volume))
        except _StreamingNotPossible:
            if played:
                logger.warning("Streaming TTS failed after playback started", exc_info=True)
                return False
            raise
        except Exception as e:
            if not played:
                raise _StreamingNotPossible(f'decode/playback failed early: {e!r}')
            logger.exception(f"Streaming TTS interrupted: {e!r}")
            return False
        finally:
            if stream is not None:
                try:
                    if cancel_event is not None and cancel_event.is_set():
                        stream.abort()
                    else:
                        stream.stop()
                finally:
                    stream.close()

        if cancel_event is not None and cancel_event.is_set():
            return False
        if not played:
            raise _StreamingNotPossible('stream contained no audio')
        logger.info(f"Streaming TTS: finished after {time.perf_counter() - t0:.2f}s")
        return True
    finally:
        if feeder is not None:
            feeder.close()
        if cancel_event is not None and cancel_event.is_set():
            # close() waits for the reader thread's pending read, which can
            # last until the read timeout when the server stalls.
            threading.Thread(target=response.close, daemon=True).start()
        else:
            response.close()

def _apply_volume(data, volume):
    """Scale samples by volume(), a callable so it can change during playback."""
    gain = 1.0 if volume is None else volume()
    return data if gain == 1.0 else (data * gain).astype(data.dtype)


def play_audio_from_url(url, host, animation_server=None, done_callback=None,
                        output_device_index=None, *, streaming=False, cancel_event=None,
                        volume=None, stream_only=False):
    """
    Play audio from given URL using sounddevice and soundfile.
    Optionally send FFT data to animation server during playback.
    done_callback is called when playback finishes (used by ESPHome satellite mode).
    volume is a callable returning the gain (0-1). stream_only never falls back to a full
    download, which would not end for internet radio.
    """
    logger = setup_logger()
    
    try:
        if not url:
            logger.error("No audio file URL provided")
            return False
        if cancel_event is not None and cancel_event.is_set():
            return False
        import re as _re
        # Home Assistant's TTS proxy paths also look absolute on POSIX.
        is_tts_proxy_url = url.startswith("/api/tts_proxy/")
        is_local = not is_tts_proxy_url and (
            os.path.isabs(url) or _re.match(r'^[A-Za-z]:[/\\]', url)
        )

        if is_local:
            local_path = os.path.normpath(url)
            logger.info(f"Playing local audio file: {local_path}")
            data, samplerate = sf.read(local_path)
        else:
            if url.startswith('/'):
                if host.startswith(('localhost', '127.0.0.1', '192.168.', '10.', '172.')):
                    protocol = "http"
                else:
                    protocol = "https"
                full_url = f"{protocol}://{host}{url}"
            else:
                full_url = url

            if stream_only or (streaming and get_env_bool('HA_TTS_STREAMING', True)):
                stream_device = output_device_index
                if stream_device is None:
                    stream_device = get_output_device_index()
                try:
                    return _play_stream_from_url(
                        full_url, animation_server, stream_device, logger, cancel_event,
                        volume, any_rate=stream_only)
                except _StreamingNotPossible as e:
                    if cancel_event is not None and cancel_event.is_set():
                        return False
                    if stream_only:
                        logger.error(f"Cannot play media: {e}")
                        return False
                    logger.warning(f"Streaming TTS not possible ({e}); "
                                   f"falling back to full download")

            logger.info(f"Downloading audio from: {full_url}")

            response = requests.get(full_url, timeout=10)
            if response.status_code != 200:
                logger.error(f"Audio download error: {response.status_code}")
                return False

            if cancel_event is not None and cancel_event.is_set():
                return False

            logger.info("Reading audio file...")
            data, samplerate = _decode_audio_bytes(response.content, logger)
        explicit_output = output_device_index is not None
        if not explicit_output:
            output_device_index = get_output_device_index()
        output_sample_rate = get_output_sample_rate()
        if output_device_index is not None:
            logger.debug(f"Using output device index: {output_device_index}")
        if output_sample_rate is not None and output_sample_rate != samplerate:
            logger.info(f"Resampling audio from {samplerate}Hz to {output_sample_rate}Hz")
            data = _resample_audio(data, samplerate, output_sample_rate)
            samplerate = output_sample_rate
        if cancel_event is not None:
            return _play_cancellable_audio(
                data, samplerate, animation_server, output_device_index, cancel_event, volume)
        data = _apply_volume(data, volume)
        if explicit_output:
            # A dedicated stream avoids sounddevice.play's process-global stream,
            # which can interrupt another room or a feedback sound.
            channels = 1 if data.ndim == 1 else data.shape[1]
            with sd.OutputStream(device=output_device_index, samplerate=samplerate,
                                 channels=channels, dtype='float32') as output:
                output.write(data.astype(np.float32))
            result = True
        elif animation_server:
            logger.info(f"Playing with FFT analysis (samplerate: {samplerate})...")
            result = _play_with_fft_analysis(
                data,
                samplerate,
                animation_server,
                output_device_index
            )
        else:
            logger.info(f"Standard playback (samplerate: {samplerate})...")
            if output_device_index is not None:
                sd.play(data, samplerate, device=output_device_index)
            else:
                sd.play(data, samplerate)
            sd.wait()
            logger.info("Audio playback completed")
            result = True

        return result

    except Exception as e:
        logger.exception(f"Audio playback error: {str(e)}")
        return False
    finally:
        if done_callback:
            try:
                done_callback()
            except Exception as e:
                logger.error(f"done_callback error: {e}")


def _play_cancellable_audio(data, samplerate, animation_server, device, cancel_event, volume=None):
    """Play on a dedicated stream so cancelling TTS doesn't stop other audio."""
    if cancel_event.is_set():
        return False
    channels = 1 if data.ndim == 1 else data.shape[1]
    block_frames = max(1, samplerate // 50)
    with sd.OutputStream(device=device, samplerate=samplerate, channels=channels,
                         dtype="float32", latency="low") as output:
        for start in range(0, len(data), block_frames):
            if cancel_event.is_set():
                break
            block = data[start:start + block_frames]
            output.write(_apply_volume(block.astype(np.float32), volume))
            if animation_server is not None and not cancel_event.is_set():
                mono = block.mean(axis=1) if block.ndim == 2 else block
                _send_fft_to_animation((np.clip(mono, -1, 1) * 32767).astype(np.int16), animation_server)
        if cancel_event.is_set():
            output.abort()
            return False
    return True

def _play_with_fft_analysis(audio_data, samplerate, animation_server, output_device_index=None):
    """
    Play audio and simultaneously send FFT data to animation server.
    Uses simple sd.play() + sd.wait() for reliable playback.
    """
    logger = setup_logger()

    try:
        chunk_size = 1024  # FFT chunk size

        # Convert stereo to mono for FFT analysis (keep original for playback)
        if len(audio_data.shape) > 1:
            fft_data = np.mean(audio_data, axis=1)
        else:
            fft_data = audio_data

        # Convert FFT data to int16 for animation
        if fft_data.dtype != np.int16:
            if np.abs(fft_data).max() <= 1.0:
                fft_data = (fft_data * 32767).astype(np.int16)
            else:
                fft_data = fft_data.astype(np.int16)

        total_samples = len(fft_data)
        duration = total_samples / samplerate
        logger.info(f"Starting playback with FFT analysis... Duration: {duration:.2f}s")

        # Start FFT analysis in background thread
        stop_fft = threading.Event()

        def fft_thread_func():
            """Send FFT data to animation server during playback."""
            samples_sent = 0
            start_time = time.time()

            while not stop_fft.is_set() and samples_sent < total_samples:
                elapsed = time.time() - start_time
                target_sample = int(elapsed * samplerate)

                if target_sample > samples_sent and samples_sent < total_samples:
                    chunk_end = min(samples_sent + chunk_size, total_samples)
                    chunk_data = fft_data[samples_sent:chunk_end]

                    if len(chunk_data) > 0:
                        _send_fft_to_animation(chunk_data, animation_server)

                    samples_sent = chunk_end

                time.sleep(0.02)  # ~50 FPS for smooth animation

        fft_thread = threading.Thread(target=fft_thread_func, daemon=True)
        fft_thread.start()

        # Play audio using simple sd.play() + sd.wait()
        # This is the most reliable method
        play_kwargs = {}
        if output_device_index is not None:
            play_kwargs['device'] = output_device_index

        sd.play(audio_data, samplerate, **play_kwargs)
        sd.wait()  # Block until playback is complete

        # Stop FFT thread
        stop_fft.set()
        fft_thread.join(timeout=1.0)

        logger.info("FFT analysis playback completed")
        return True

    except Exception as e:
        logger.exception(f"FFT analysis playback error: {str(e)}")
        return False

def _send_fft_to_animation(audio_chunk, animation_server):
    """
    Perform FFT analysis and send data to animation server.
    Called in separate thread.
    """
    try:
        if len(audio_chunk) == 0:
            return
            
        if audio_chunk.dtype != np.int16:
            audio_chunk = audio_chunk.astype(np.int16)
        audio_chunk = (audio_chunk * 0.6).astype(np.int16)
        audio_bytes = audio_chunk.tobytes()
        
        animation_server.send_audio_data(audio_bytes, 16000)
        
    except Exception as e:
        pass

VAD_SAMPLE_RATES = (8000, 16000, 32000)


def get_capture_sample_rate():
    """Microphone sample rate that WebRTC VAD can analyse.

    Unsupported rates fall back to 16 kHz, which HA speech-to-text expects.
    """
    rate = get_env("HA_SAMPLE_RATE", 16000, int)
    if get_env("CONNECTION_MODE", "websocket").lower() == "esphome":
        # The ESPHome voice protocol has no rate field; HA assumes 16 kHz.
        return 16000
    if rate in VAD_SAMPLE_RATES:
        return rate
    setup_logger().warning(f"Sample rate {rate}Hz is not supported by WebRTC VAD, using 16000Hz")
    return 16000


def validate_audio_format(sample_rate, channels=1):
    """Validate audio parameters."""
    if sample_rate not in VAD_SAMPLE_RATES:
        logger = setup_logger()
        logger.warning(f"Unusual sample rate: {sample_rate}Hz")
    
    if channels not in [1, 2]:
        logger = setup_logger()
        logger.warning(f"Unusual channel count: {channels}")
    
    return True

DEFAULT_SOUND_FILES = {
    'activation': 'activation.wav',
    'deactivation': 'deactivation.wav',
    'processing': 'processing.wav',
}

def get_sound_dir():
    """Return path to the bundled 'sound' folder."""
    return os.path.join(os.path.dirname(__file__), 'sound')

def get_sound_file_path(sound_name):
    """
    Resolve the configured file path for a feedback sound role.

    Args:
        sound_name: Sound role ('activation', 'deactivation' or 'processing')
    """
    default = DEFAULT_SOUND_FILES.get(sound_name, f"{sound_name}.wav")
    filename = get_env(f'HA_SOUND_{sound_name.upper()}', default)
    if not filename:
        filename = default
    user_dir = platform_utils.get_user_sound_dir()
    if user_dir is not None:
        user_path = os.path.join(str(user_dir), filename)
        if os.path.exists(user_path):
            return user_path
    return os.path.join(get_sound_dir(), filename)

def play_feedback_sound(sound_name):
    """
    Play feedback sound from 'sound' folder.

    Args:
        sound_name: Sound role ('activation' or 'deactivation'), file
                    configurable via HA_SOUND_ACTIVATION/HA_SOUND_DEACTIVATION
    """
    sound_enabled = get_env('HA_SOUND_FEEDBACK', 'true')
    if sound_enabled.lower() not in ('true', '1', 'yes', 'y', 't'):
        return False

    logger = setup_logger()
    output_device_index = get_output_device_index()
    output_sample_rate = get_output_sample_rate()

    try:
        sound_file = get_sound_file_path(sound_name)

        if not os.path.exists(sound_file):
            logger.warning(f"Sound file not found: {sound_file}")
            return False
        
        def play_thread():
            try:
                data, samplerate = sf.read(sound_file)
                if output_sample_rate is not None and output_sample_rate != samplerate:
                    logger.info(
                        f"Resampling feedback sound from {samplerate}Hz to {output_sample_rate}Hz"
                    )
                    data = _resample_audio(data, samplerate, output_sample_rate)
                    samplerate = output_sample_rate
                if output_device_index is not None:
                    sd.play(data, samplerate, device=output_device_index)
                else:
                    sd.play(data, samplerate)
                
            except Exception as e:
                logger.error(f"Error playing sound {sound_name}: {e}")
        
        thread = threading.Thread(target=play_thread, daemon=True)
        thread.start()
        
        logger.debug(f"Playing sound: {sound_name}")
        return True
        
    except Exception as e:
        logger.error(f"Feedback sound playback error {sound_name}: {e}")
        return False

class ProcessingSoundLoop:
    """
    Loops the configured processing sound while waiting for a response.

    Enabled via HA_PROCESSING_SOUND, file configurable via HA_SOUND_PROCESSING.
    start() is a no-op when disabled or the file is missing; stop() is idempotent.
    """

    def __init__(self):
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def start(self):
        logger = setup_logger()

        enabled = get_env('HA_PROCESSING_SOUND', 'false')
        if enabled.lower() not in ('true', '1', 'yes', 'y', 't'):
            return False

        sound_file = get_sound_file_path('processing')
        if not os.path.exists(sound_file):
            logger.warning(f"Processing sound file not found: {sound_file}")
            return False

        with self._lock:
            if self._thread and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop, args=(sound_file,), daemon=True
            )
            self._thread.start()

        logger.debug("Processing sound loop started")
        return True

    def _loop(self, sound_file):
        logger = setup_logger()
        try:
            data, samplerate = sf.read(sound_file)
            output_sample_rate = get_output_sample_rate()
            output_device_index = get_output_device_index()
            if output_sample_rate is not None and output_sample_rate != samplerate:
                data = _resample_audio(data, samplerate, output_sample_rate)
                samplerate = output_sample_rate
            duration = len(data) / float(samplerate)

            while not self._stop_event.is_set():
                if output_device_index is not None:
                    sd.play(data, samplerate, device=output_device_index)
                else:
                    sd.play(data, samplerate)
                if self._stop_event.wait(duration):
                    sd.stop()
                    break
        except Exception as e:
            logger.error(f"Processing sound loop error: {e}")

    def stop(self):
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread and thread.is_alive():
            thread.join(timeout=1.0)

processing_sound_loop = ProcessingSoundLoop()

def format_duration(seconds):
    """Format duration in seconds to readable string."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    elif seconds < 3600:
        minutes = int(seconds // 60)
        secs = seconds % 60
        return f"{minutes}m {secs:.1f}s"
    else:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = seconds % 60
        return f"{hours}h {minutes}m {secs:.1f}s"

logger = setup_logger()
