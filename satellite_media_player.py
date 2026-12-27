"""Speaker exposed to Home Assistant as an ESPHome media_player entity (#81).

Home Assistant also takes the audio format of spoken replies from this entity.
Asking for WAV lets a streamed reply play without the MP3 decoder's look-ahead (#79).
"""
import logging
import threading
from typing import Callable, Dict, Optional

# pylint: disable=no-name-in-module
from aioesphomeapi.api_pb2 import (  # type: ignore[attr-defined]
    ListEntitiesMediaPlayerResponse,
    MediaPlayerCommandRequest,
    MediaPlayerStateResponse,
)
from aioesphomeapi.model import MediaPlayerCommand, MediaPlayerFormatPurpose, MediaPlayerState

import utils

_LOGGER = logging.getLogger(__name__)

ENTITY_KEY = 1
VOLUME_STEP = 0.05
DUCKED_GAIN = 0.2


class SatelliteMediaPlayer:
    """Plays one media item and, on top of it, one announcement.

    Everything except the playback threads runs on the satellite's event loop. The object
    outlives a Home Assistant connection, so the volume survives a reconnect. Every open
    connection is a listener; playback stops when the last one closes.
    """

    def __init__(self) -> None:
        self.volume = 1.0
        self.muted = False
        self._listeners: Dict[Callable[[], None], Callable[[], bool]] = {}
        self._media_cancel: Optional[threading.Event] = None
        self._announcement_cancel: Optional[threading.Event] = None

    def add_listener(self, on_change: Callable[[], None], voice_active: Callable[[], bool]) -> None:
        self._listeners[on_change] = voice_active

    def remove_listener(self, on_change: Callable[[], None]) -> None:
        self._listeners.pop(on_change, None)
        if not self._listeners:
            self.stop()

    def _notify(self) -> None:
        for on_change in list(self._listeners):
            on_change()

    # Read from the playback threads for every audio block.
    def gain(self) -> float:
        return 0.0 if self.muted else self.volume

    def _media_gain(self) -> float:
        ducked = self._announcement_cancel is not None or any(active() for active in list(self._listeners.values()))
        return self.gain() * (DUCKED_GAIN if ducked else 1.0)

    @property
    def playing(self) -> bool:
        return self._media_cancel is not None or self._announcement_cancel is not None

    def describe(self) -> ListEntitiesMediaPlayerResponse:
        info = ListEntitiesMediaPlayerResponse(
            object_id="media_player", key=ENTITY_KEY, name="Media player")
        rate, channels = utils.get_output_format()
        for purpose, count in ((MediaPlayerFormatPurpose.DEFAULT, channels),
                               (MediaPlayerFormatPurpose.ANNOUNCEMENT, 1)):
            info.supported_formats.add(format="wav", sample_rate=rate, num_channels=count,
                                       purpose=purpose, sample_bytes=2)
        return info

    def state(self) -> MediaPlayerStateResponse:
        return MediaPlayerStateResponse(
            key=ENTITY_KEY,
            state=MediaPlayerState.PLAYING if self.playing else MediaPlayerState.IDLE,
            volume=self.volume,
            muted=self.muted,
        )

    def handle_command(self, msg: MediaPlayerCommandRequest, loop) -> None:
        if msg.key != ENTITY_KEY:
            return
        if msg.has_volume:
            self._set_volume(msg.volume)
        # Home Assistant may send an explicit command next to a URL (enqueue); there is no playlist, so just play it.
        if msg.has_media_url:
            self._play(msg.media_url, msg.has_announcement and msg.announcement, loop)
        elif msg.has_command:
            if msg.command == MediaPlayerCommand.STOP:
                self.stop()
            elif msg.command == MediaPlayerCommand.MUTE:
                self.muted = True
            elif msg.command == MediaPlayerCommand.UNMUTE:
                self.muted = False
            elif msg.command == MediaPlayerCommand.VOLUME_UP:
                self._set_volume(self.volume + VOLUME_STEP)
            elif msg.command == MediaPlayerCommand.VOLUME_DOWN:
                self._set_volume(self.volume - VOLUME_STEP)
        self._notify()

    def stop(self) -> None:
        for cancel in (self._media_cancel, self._announcement_cancel):
            if cancel is not None:
                cancel.set()
        self._media_cancel = self._announcement_cancel = None

    def _set_volume(self, volume: float) -> None:
        self.volume = max(0.0, min(1.0, volume))

    def _play(self, url: str, announcement: bool, loop) -> None:
        slot = "_announcement_cancel" if announcement else "_media_cancel"
        previous = getattr(self, slot)
        if previous is not None:
            previous.set()
        cancel = threading.Event()
        setattr(self, slot, cancel)
        _LOGGER.info("Media player: playing %s", "announcement" if announcement else "media")

        def finished() -> None:
            if getattr(self, slot) is cancel:   # not stopped or replaced meanwhile
                setattr(self, slot, None)
                self._notify()

        def play() -> None:
            try:
                utils.play_audio_from_url(
                    url, utils.get_env("HA_HOST", ""), stream_only=True, cancel_event=cancel,
                    volume=self.gain if announcement else self._media_gain)
            finally:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(finished)

        threading.Thread(target=play, name="satellite-media", daemon=True).start()
