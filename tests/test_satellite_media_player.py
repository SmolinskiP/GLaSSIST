"""media_player entity of the ESPHome satellite (#81) and WAV replies (#79)."""
import asyncio
import os
import struct
import threading
from unittest.mock import Mock, patch

import numpy as np
from aioesphomeapi import APIClient
from aioesphomeapi.api_pb2 import ListEntitiesRequest, MediaPlayerCommandRequest, SubscribeStatesRequest
from aioesphomeapi.model import MediaPlayerCommand, MediaPlayerFormatPurpose, MediaPlayerInfo, MediaPlayerState

import utils
from multi_room import ConversationGate, room_protocol_factory
from satellite_media_player import DUCKED_GAIN, ENTITY_KEY, SatelliteMediaPlayer
from satellite_protocol import SatelliteServer


async def wait_for(condition):
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError('condition not met')


async def test_home_assistant_client_controls_the_player():
    """Drives the real server with the client library Home Assistant uses."""
    calls = []

    def play(url, host, *, cancel_event, volume, stream_only):
        calls.append((url, volume(), stream_only))
        if url.endswith('alarm.wav'):
            cancel_event.wait(5)
        return not cancel_event.is_set()

    with patch('satellite_protocol.find_local_ipv4', return_value=None), \
         patch('satellite_media_player.utils.get_output_format', return_value=(48000, 2)), \
         patch('satellite_media_player.utils.play_audio_from_url', side_effect=play):
        server = SatelliteServer('test', None, Mock(), Mock(), port=0, mac_address='02:00:00:00:00:01')
        await server.start()
        client = APIClient('127.0.0.1', server._server.sockets[0].getsockname()[1], None)
        try:
            await client.connect(login=True)
            entities, _ = await client.list_entities_services()
            player, = [e for e in entities if isinstance(e, MediaPlayerInfo)]
            assert {(f.format, f.sample_rate, f.num_channels, f.purpose, f.sample_bytes)
                    for f in player.supported_formats} == {
                ('wav', 48000, 2, MediaPlayerFormatPurpose.DEFAULT, 2),
                ('wav', 48000, 1, MediaPlayerFormatPurpose.ANNOUNCEMENT, 2)}

            states = []
            client.subscribe_states(states.append)
            await wait_for(lambda: states)
            assert (states[-1].state, states[-1].volume) == (MediaPlayerState.IDLE, 1.0)

            client.media_player_command(player.key, volume=0.5)
            await wait_for(lambda: states[-1].volume == 0.5)
            client.media_player_command(player.key, media_url='http://ha/alarm.wav')
            await wait_for(lambda: calls and states[-1].state == MediaPlayerState.PLAYING)
            assert calls == [('http://ha/alarm.wav', 0.5, True)]

            # An announcement plays over the alarm and ends without stopping it.
            client.media_player_command(player.key, media_url='http://ha/tts.wav', announcement=True)
            await wait_for(lambda: len(calls) == 2 and server._media_player._announcement_cancel is None)
            assert states[-1].state == MediaPlayerState.PLAYING

            client.media_player_command(player.key, command=MediaPlayerCommand.STOP)
            await wait_for(lambda: states[-1].state == MediaPlayerState.IDLE)
        finally:
            await client.disconnect()
            await server.stop()
    assert server._media_player.volume == 0.5     # kept for the next connection


def test_media_is_ducked_and_muted_while_playing():
    player = SatelliteMediaPlayer()
    loop = Mock()
    states = []
    player.add_listener(lambda: states.append(player.state()), lambda: voice[0])
    voice = [False]
    player.handle_command(MediaPlayerCommandRequest(key=ENTITY_KEY, has_volume=True, volume=0.5), loop)
    assert states[-1].volume == 0.5
    assert player._media_gain() == 0.5
    voice[0] = True
    assert player._media_gain() == 0.5 * DUCKED_GAIN
    assert player.gain() == 0.5
    player.handle_command(MediaPlayerCommandRequest(
        key=ENTITY_KEY, has_command=True, command=MediaPlayerCommand.MUTE), loop)
    assert player._media_gain() == player.gain() == 0
    count = len(states)
    player.handle_command(MediaPlayerCommandRequest(key=7, has_volume=True, volume=1), loop)
    assert len(states) == count and player.volume == 0.5


def test_a_second_connection_does_not_stop_the_media():
    player, first, second = SatelliteMediaPlayer(), Mock(), Mock()
    player.add_listener(first, lambda: False)
    player.add_listener(second, lambda: False)
    cancel = player._media_cancel = threading.Event()
    player.remove_listener(second)
    assert player.playing and not cancel.is_set()
    player._notify()
    first.assert_called_once()
    second.assert_not_called()
    player.remove_listener(first)
    assert cancel.is_set() and not player.playing


def test_rooms_have_no_media_player():
    protocol = room_protocol_factory(ConversationGate())(
        device_name='room', mac_address='02:00:00:00:00:01',
        animation_server=Mock(), on_tts_url=Mock(), on_tts_finished=Mock())
    assert len(list(protocol.handle_message(ListEntitiesRequest()))) == 1
    assert not list(protocol.handle_message(SubscribeStatesRequest()))


def _endless_wav(samples):
    """WAV as ffmpeg writes it to a pipe: a LIST chunk and unknown sizes."""
    listing = b'INFOISFT\x04\x00\x00\x00Lavf'
    return (b'RIFF\xff\xff\xff\xffWAVE' + b'fmt ' + struct.pack('<IHHIIHH', 16, 1, 1, 16000, 32000, 2, 16)
            + b'LIST' + struct.pack('<I', len(listing)) + listing + b'data\xff\xff\xff\xff' + samples.tobytes())


def test_streamed_wav_plays_completely_before_more_audio_arrives():
    """The first sentence must not wait for the rest of the reply (#79)."""
    first = np.full(16000, 1000, dtype=np.int16)
    more, played = threading.Event(), []

    def chunks():
        payload = _endless_wav(first)
        for start in range(0, len(payload), 1024):
            yield payload[start:start + 1024]
        assert more.wait(5), 'first sentence was held back'
        yield first.tobytes()

    def write(block):
        played.append(block.copy())
        if sum(map(len, played)) >= len(first):
            more.set()

    response = Mock(status_code=200)
    response.iter_content.return_value = chunks()
    with patch('utils.requests.get', return_value=response), patch('utils.sd') as sd, \
         patch('utils.get_output_sample_rate', return_value=None):
        sd.OutputStream.return_value.write.side_effect = write
        assert utils.play_audio_from_url('http://ha/x.wav', '', stream_only=True,
                                         cancel_event=threading.Event(), volume=lambda: 0.5)
    audio = np.concatenate(played)
    assert len(audio) == 2 * len(first)
    assert (audio == 500).all()


def test_media_never_falls_back_to_a_full_download():
    response = Mock(status_code=200)
    response.iter_content.return_value = iter([b'not audio at all'])
    with patch('utils.requests.get', return_value=response) as get, patch('utils.sd'), \
         patch.dict(os.environ, {'HA_TTS_STREAMING': 'false'}):
        assert not utils.play_audio_from_url('http://ha/x', '', stream_only=True)
    get.assert_called_once()


def test_long_media_is_not_buffered_whole():
    taken = []

    def chunks():
        for index in range(100):
            taken.append(index)
            yield b'x' * 10

    with patch.object(utils._ByteFeeder, '_MAX_CHUNKS', 5):
        feeder = utils._ByteFeeder(chunks())
        assert feeder.read(10) == b'x' * 10
        threading.Event().wait(0.2)
        assert len(taken) <= 8
        feeder.close()
