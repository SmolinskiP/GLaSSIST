"""Opening the microphone only during conversations (#72)."""
from unittest.mock import Mock, patch

import pytest

import audio
import utils
from tests.test_media_ducking import make_protocol


@pytest.mark.parametrize('on_demand, wake_word, expected', [
    ('true', 'false', True),
    ('true', 'true', False),
    ('false', 'false', False),
])
def test_on_demand_only_without_wake_word(on_demand, wake_word, expected):
    with patch.dict('os.environ', {'HA_MIC_ON_DEMAND': on_demand, 'HA_WAKE_WORD_ENABLED': wake_word}), \
         patch('utils._read_from_env_file', return_value=None):
        assert utils.get_mic_on_demand() is expected


@patch('pyaudio.PyAudio')
def test_stream_opens_and_closes_without_restarting_pyaudio(mock_pyaudio):
    pa = mock_pyaudio.return_value
    pa.get_device_count.return_value = 1
    pa.get_device_info_by_index.return_value = {'name': 'Mic', 'maxInputChannels': 1}
    pa.get_default_input_device_info.return_value = {'index': 0}
    manager = audio.AudioManager()

    assert manager.init_audio(open_stream=False) is True
    assert manager.stream is None
    pa.open.assert_not_called()

    assert manager.open_stream() is True
    assert manager.open_stream() is True
    pa.open.assert_called_once()

    stream = manager.stream
    manager.close_stream()
    stream.close.assert_called_once()
    assert manager.stream is None
    assert manager.audio is pa
    pa.terminate.assert_not_called()


def test_satellite_needs_mic_for_the_whole_conversation():
    protocol = make_protocol()
    protocol._continue_on_question = False
    assert not protocol.mic_needed

    protocol.start_conversation()
    assert protocol.mic_needed

    # The reply plays after RUN_END; only a follow-up keeps the microphone.
    protocol._pipeline_active = False
    protocol._playback_cancel = Mock()
    assert not protocol.mic_needed
    protocol._continue_conversation = True
    assert protocol.mic_needed

    # HA_CONTINUE_ON_QUESTION decides only after the reply, so keep the microphone through it.
    protocol._continue_conversation = False
    protocol._continue_on_question = True
    assert protocol.mic_needed

    protocol.cancel_interaction()
    assert not protocol.mic_needed
