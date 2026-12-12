"""
Audio handling module - recording and processing audio.
"""
import time
import asyncio
import pyaudio
import numpy as np
import utils
from vad import VoiceActivityDetector

logger = utils.setup_logger()

class AudioManager:
    """Audio management class - recording and processing audio."""
    
    def __init__(self):
        """Initialize audio manager."""
        self.sample_rate = utils.get_capture_sample_rate()
        self.channels = utils.get_env("HA_CHANNELS", 1, int)
        
        # Use same logic as VAD to determine chunk size
        frame_duration_ms = utils.get_env("HA_FRAME_DURATION_MS", 30, int)
        if frame_duration_ms not in (10, 20, 30):
            frame_duration_ms = 30
        self.chunk_size = int(self.sample_rate * frame_duration_ms / 1000)
        
        self.format = pyaudio.paInt16
        self.audio = None
        self.stream = None
        self.vad = VoiceActivityDetector()
        
        utils.validate_audio_format(self.sample_rate, self.channels)
        
        logger.info(f"AudioManager initialized: {self.sample_rate}Hz, {self.channels} channel(s), chunk {self.chunk_size}")
    
    def get_available_microphones(self):
        """Zwraca listę dostępnych mikrofonów."""
        microphones = []
        
        if not self.audio:
            return microphones
        
        for i in range(self.audio.get_device_count()):
            try:
                device_info = self.audio.get_device_info_by_index(i)
                if device_info.get('maxInputChannels', 0) > 0:
                    # Safely handle microphone name with Cyrillic/Unicode characters
                    try:
                        mic_name = utils.normalize_audio_device_name(device_info['name'])
                        
                        # Validate that name is displayable
                        if not mic_name or len(mic_name) == 0 or not mic_name.isprintable():
                            mic_name = f"Microphone {i}"
                            
                    except Exception as name_error:
                        logger.debug(f"Error processing mic name for device {i}: {name_error}")
                        mic_name = f"Microphone {i}"
                    
                    microphones.append({
                        'index': i,
                        'name': mic_name,
                        'channels': device_info['maxInputChannels'],
                        'sample_rate': device_info.get('defaultSampleRate', 'unknown')
                    })
            except Exception as e:
                logger.debug(f"Error checking device {i}: {e}")
                continue
        
        return microphones

    def init_audio(self, open_stream=True):
        """Initialize PyAudio and, unless the microphone opens on demand, its stream."""
        try:
            self.audio = pyaudio.PyAudio()
        except Exception as e:
            logger.exception(f"Audio initialization error: {e}")
            return False
        return self.open_stream() if open_stream else True

    def open_stream(self):
        """Open the microphone stream if it isn't open yet."""
        if self.stream:
            return True
        try:
            mic_device_index = self._find_best_microphone()
            
            if mic_device_index is None:
                logger.error("No microphone found")
                raise Exception("No microphone found")
            
            self.stream = self.audio.open(
                format=self.format,
                channels=self.channels,
                rate=self.sample_rate,
                input=True,
                frames_per_buffer=self.chunk_size,
                input_device_index=mic_device_index
            )
            
            logger.info(f"Audio stream initialized: {self.sample_rate} Hz, {self.channels} channel(s), chunk {self.chunk_size}")
            return True
            
        except Exception as e:
            logger.exception(f"Audio initialization error: {e}")
            return False
    
    def _find_best_microphone(self):
        """Find microphone based on configuration or auto-detect."""
        # Sprawdź czy użytkownik wybrał konkretny mikrofon
        mic_index = utils.get_env("HA_MICROPHONE_INDEX", -1, int)
        
        if mic_index >= 0:
            # Użyj konkretnego mikrofonu
            try:
                device_info = self.audio.get_device_info_by_index(mic_index)
                if device_info.get('maxInputChannels', 0) > 0:
                    logger.info(f"Using selected microphone: {device_info['name']}")
                    return mic_index
                else:
                    logger.warning(f"Selected microphone {mic_index} has no input channels")
            except Exception as e:
                logger.warning(f"Selected microphone {mic_index} not available: {e}")
        
        # Fallback do automatycznego wyboru (oryginalny kod)
        return self._auto_find_microphone()

    def _auto_find_microphone(self):
        """Original automatic microphone detection."""
        default_device = None
        best_device = None
        
        try:
            default_index = self.audio.get_default_input_device_info()['index']
        except Exception as e:
            logger.debug(f"No default input device: {e}")
            default_index = None
        
        for i in range(self.audio.get_device_count()):
            try:
                device_info = self.audio.get_device_info_by_index(i)
                logger.debug(f"Audio device {i}: {device_info['name']} - input channels: {device_info.get('maxInputChannels', 0)}")
                
                if device_info.get('maxInputChannels', 0) > 0:
                    if i == default_index:
                        default_device = i
                        logger.info(f"Found default microphone: {device_info['name']}")
                    
                    if best_device is None:
                        best_device = i
                        logger.info(f"Found microphone: {device_info['name']}")
                        
            except Exception as e:
                logger.debug(f"Error checking device {i}: {e}")
                continue
        
        return default_device if default_device is not None else best_device
    
    def close_stream(self):
        """Close the microphone stream, keeping PyAudio for the next open_stream()."""
        if self.stream:
            try:
                self.stream.stop_stream()
                self.stream.close()
                logger.info("Audio stream closed")
            except Exception as e:
                logger.error(f"Audio stream closing error: {e}")
            self.stream = None

    def close_audio(self):
        """Close audio stream and PyAudio."""
        self.close_stream()

        if self.audio:
            try:
                self.audio.terminate()
                logger.info("PyAudio terminated")
            except Exception as e:
                logger.error(f"PyAudio termination error: {e}")
            self.audio = None
    
    def _flush_input_buffer(self):
        """Discard mic audio the OS buffered while we weren't recording.

        The input stream is opened once and left running, but in WebSocket mode
        nothing drains it between activations, so PortAudio accumulates a backlog.
        Reading it would replay 1-2s of stale audio (captured before the trigger)
        and stay that far behind real time, cutting off the end of the utterance.
        Flushing here starts recording at the live edge. See issue #49.
        """
        if not self.stream:
            return
        try:
            flushed_frames = 0
            available = self.stream.get_read_available()
            while available >= self.chunk_size:
                self.stream.read(self.chunk_size, exception_on_overflow=False)
                flushed_frames += self.chunk_size
                available = self.stream.get_read_available()
            if flushed_frames:
                logger.info(
                    f"Flushed {flushed_frames / self.sample_rate * 1000:.0f} ms "
                    f"of stale mic buffer before recording"
                )
        except Exception as e:
            logger.warning(f"Could not flush input buffer: {e}")

    def read_chunk(self):
        """Read one chunk as mono PCM, the only layout VAD and HA STT accept."""
        data = self.stream.read(self.chunk_size, exception_on_overflow=False)
        if self.channels > 1:
            frames = np.frombuffer(data, dtype='<i2').reshape(-1, self.channels)
            data = frames.mean(axis=1).astype('<i2').tobytes()
        return data

    async def record_audio(self, on_chunk_callback, on_end_callback=None):
        """
        Record audio with voice activity detection.

        Args:
            on_chunk_callback: Function called for each audio chunk
            on_end_callback: Optional function called at end of recording
        """
        if not self.stream:
            logger.error("Audio stream not initialized")
            return False

        logger.info("Starting recording with VAD detection")

        self.vad.reload_settings()
        self.vad.reset()
        self._flush_input_buffer()
        
        start_time = time.time()
        chunks_processed = 0
        
        try:
            waiting_for_speech = True
            speech_active = False
            
            while True:
                await asyncio.sleep(0)
                try:
                    data = self.read_chunk()
                    chunks_processed += 1
                    
                except Exception as e:
                    logger.error(f"Audio read error: {e}")
                    break
                
                process_chunk, is_end = self.vad.process_audio(data)
                
                if waiting_for_speech:
                    if process_chunk:
                        waiting_for_speech = False
                        speech_active = True
                        logger.info("Started speech processing")
                
                if speech_active:
                    if process_chunk:
                        try:
                            await on_chunk_callback(data)
                        except Exception as e:
                            logger.error(f"Audio chunk callback error: {e}")
                    
                    if is_end:
                        speech_active = False
                        duration = time.time() - start_time
                        logger.info(f"Recording completed after {utils.format_duration(duration)}, processed {chunks_processed} chunks")
                        
                        if on_end_callback:
                            try:
                                await on_end_callback()
                            except Exception as e:
                                logger.error(f"Audio end callback error: {e}")
                        break
        
        except Exception as e:
            logger.exception(f"Error during recording: {str(e)}")
            return False
        
        logger.info("Recording completed")
        return True
    
    def get_audio_level(self, audio_data):
        """Calculate volume level for given audio chunk."""
        try:
            audio_array = np.frombuffer(audio_data, dtype=np.int16)
            
            # Calculate RMS (Root Mean Square)
            rms = np.sqrt(np.mean(audio_array.astype(np.float64)**2))
            
            # Normalize to 0-1 range
            # Maximum value for 16-bit audio is 32767
            level = min(rms / 32767.0, 1.0)
            
            return level
            
        except Exception as e:
            logger.error(f"Audio level calculation error: {e}")
            return 0.0
    
    def is_audio_stream_active(self):
        """Check if audio stream is active."""
        return self.stream is not None and self.stream.is_active()
    
    def get_device_info(self):
        """Return information about currently used audio device."""
        if not self.audio or not self.stream:
            return None
        
        try:
            device_index = self.stream._input_device_index
            return self.audio.get_device_info_by_index(device_index)
        except Exception as e:
            logger.error(f"Error getting device info: {e}")
            return None
    
    async def record_audio_async(self, timeout=10, silence_threshold=0.3, min_audio_length=1.0):
        """
        Record audio for conversation response with timeout.
        
        Args:
            timeout: Maximum recording time in seconds
            silence_threshold: VAD sensitivity (0.0-1.0)
            min_audio_length: Minimum audio length in seconds
            
        Returns:
            bytes: Recorded audio data or None if failed
        """
        if not self.stream:
            logger.error("Audio stream not initialized for conversation recording")
            return None
        
        logger.info(f"Starting conversation audio recording (timeout: {timeout}s)")
        
        # Reset VAD with custom threshold if provided
        self.vad.reload_settings()
        original_threshold = self.vad.silence_threshold_sec
        if silence_threshold != original_threshold:
            self.vad.silence_threshold_sec = silence_threshold
        
        self.vad.reset()
        self._flush_input_buffer()

        start_time = time.time()
        audio_chunks = []
        chunks_processed = 0
        waiting_for_speech = True
        speech_active = False
        
        try:
            while True:
                # Check timeout
                if time.time() - start_time > timeout:
                    logger.info(f"Recording timeout after {timeout}s")
                    break
                
                try:
                    # Read audio chunk
                    data = self.read_chunk()
                    chunks_processed += 1
                    
                except Exception as e:
                    logger.error(f"Audio read error during conversation: {e}")
                    break
                
                # Process with VAD
                process_chunk, is_end = self.vad.process_audio(data)
                
                if waiting_for_speech:
                    if process_chunk:
                        waiting_for_speech = False
                        speech_active = True
                        logger.info("🗣️ Detected speech start in conversation")
                        audio_chunks.append(data)  # Include the triggering chunk
                    else:
                        # Still waiting - show we're listening
                        if chunks_processed % 50 == 0:  # Every ~1.5 seconds
                            logger.debug(f"Still waiting for speech... ({chunks_processed} chunks)")
                
                elif speech_active:
                    if process_chunk:
                        audio_chunks.append(data)
                        logger.debug(f"Recording speech chunk {len(audio_chunks)}")
                    
                    if is_end:
                        # Check if we have enough audio
                        total_duration = len(audio_chunks) * self.chunk_size / self.sample_rate
                        if total_duration >= min_audio_length:
                            logger.info(f"✅ Speech ended, captured {total_duration:.1f}s of audio")
                            break
                        else:
                            logger.info(f"⚠️ Speech too short ({total_duration:.1f}s < {min_audio_length}s), continuing...")
                            # Reset to wait for more speech
                            speech_active = False
                            waiting_for_speech = True
                
        except Exception as e:
            logger.error(f"Error during conversation recording: {e}")
            return None
        
        finally:
            # Restore original VAD threshold
            self.vad.silence_threshold_sec = original_threshold
        
        # Combine all audio chunks
        if audio_chunks:
            total_audio = b''.join(audio_chunks)
            duration = len(audio_chunks) * self.chunk_size / self.sample_rate
            logger.info(f"Conversation recording completed: {len(total_audio)} bytes, {duration:.1f}s")
            return total_audio
        else:
            logger.warning("No audio captured during conversation recording")
            return None
