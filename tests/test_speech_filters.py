"""Noise gate (#77), no-speech timeout (#80) and the cancel sound (#78) in ESPHome mode."""
import asyncio
from unittest.mock import Mock, patch

import numpy as np
import pytest
from aioesphomeapi.model import VoiceAssistantEventType as Event

from speech_filters import NoiseGate, SpeechStartDetector
from tests.test_media_ducking import make_protocol

RATE = 16000
CHUNK = 480


def noise(seconds, db):
    samples = np.random.default_rng(1).normal(0, 32768 * 10 ** (db / 20), int(RATE * seconds))
    return samples.clip(-32768, 32767).astype(np.int16)


def run_gate(gate, *parts, chunk=CHUNK):
    """Return, for each part, the fraction of it that was silenced."""
    result = []
    for part in parts:
        data = [part[i:i + chunk].tobytes() for i in range(0, len(part), chunk)]
        out = [gate.process(piece) for piece in data]
        assert [len(piece) for piece in out] == [len(piece) for piece in data]
        result.append(sum(not any(piece) for piece in out) / len(out))
    return result


@pytest.mark.parametrize('chunk', [160, 480, 1280])
def test_background_after_the_voice_becomes_silence(chunk):
    gate = NoiseGate(RATE, threshold_db=10, hold_ms=600)
    before, voice, after, again = run_gate(
        gate, noise(1, -45), noise(2, -29), noise(2, -45), noise(1, -31), chunk=chunk)
    assert before == voice == 0
    assert 0.55 < after < 0.75      # 2 s minus the hold time
    assert again < 0.1              # opens again right away


def test_short_pauses_and_a_similar_background_are_kept():
    gate = NoiseGate(RATE, threshold_db=10, hold_ms=600)
    assert run_gate(gate, noise(1, -30), noise(0.5, -60), noise(1, -30), noise(1, -36)) == [0, 0, 0, 0]


def test_a_bang_or_the_activation_sound_does_not_mute_the_voice():
    gate = NoiseGate(RATE, threshold_db=10, hold_ms=600, skip_seconds=1)
    beep, voice, _, voice_after_bang = run_gate(
        gate, noise(1, -10), noise(3, -30), noise(0.15, -5), noise(3, -30))
    assert beep == voice == voice_after_bang == 0


def test_speech_start_needs_sustained_speech():
    detector = SpeechStartDetector(RATE, 3, skip_seconds=1)
    detector._vad = Mock()
    detector._vad.is_speech.return_value = True
    detector.process(bytes(RATE * 2))           # activation sound
    detector._vad.is_speech.assert_not_called()
    detector.process(bytes(CHUNK * 2))
    assert not detector.detected
    for _ in range(10):
        detector.process(bytes(CHUNK * 2))
    assert detector.detected


async def run_silent_interaction(events=(), speech=False, timeout='0.05'):
    protocol = make_protocol()
    protocol._loop = asyncio.get_running_loop()
    protocol._feedback_enabled = True
    with patch.dict('os.environ', {'HA_NO_SPEECH_TIMEOUT': timeout}), \
         patch('utils._read_from_env_file', return_value=None), \
         patch('satellite_protocol.media_ducker'), \
         patch('satellite_protocol.utils.play_feedback_sound') as sound:
        protocol.start_conversation()
        for event in (Event.VOICE_ASSISTANT_RUN_START, Event.VOICE_ASSISTANT_STT_START, *events):
            protocol._handle_voice_event(event, {})
        if speech:
            protocol._speech_start.detected = True
        await asyncio.sleep(0.15)
    return protocol, [call.args[0] for call in sound.call_args_list]


async def test_silence_ends_the_interaction_with_a_sound():
    protocol, sounds = await run_silent_interaction()
    assert not protocol.pipeline_active and not protocol.is_streaming_audio
    assert sounds == ['activation', 'deactivation']


@pytest.mark.parametrize('options', [
    {'events': (Event.VOICE_ASSISTANT_STT_VAD_START,)},
    {'speech': True},           # speech-to-text that does its own speech detection
    {'timeout': '0'},
])
async def test_interaction_continues(options):
    protocol, sounds = await run_silent_interaction(**options)
    assert protocol.pipeline_active and protocol.is_streaming_audio
    assert sounds == ['activation']


@pytest.mark.parametrize('feedback, skipped', [(True, RATE * 2), (False, 0)])
def test_only_the_activation_sound_is_skipped(feedback, skipped):
    protocol = make_protocol()
    protocol._feedback_enabled = feedback
    with patch.dict('os.environ', {'HA_NO_SPEECH_TIMEOUT': '5', 'HA_SOUND_FEEDBACK': 'true'}), \
         patch('utils._read_from_env_file', return_value=None):
        protocol._prepare_audio_filters()
    assert protocol._speech_start._skip == skipped


@pytest.mark.parametrize('restart, expected', [(False, ['deactivation']), (True, ['activation'])])
def test_cancel_sound_only_when_listening_ends(restart, expected):
    protocol = make_protocol()
    protocol._feedback_enabled = True
    protocol._pipeline_active = True
    with patch('satellite_protocol.media_ducker'), \
         patch('satellite_protocol.utils.play_feedback_sound') as sound:
        protocol.cancel_interaction(restart=restart)
    assert [call.args[0] for call in sound.call_args_list] == expected
