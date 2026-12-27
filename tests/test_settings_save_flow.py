"""Exercise the Save Settings handler through validation, disk write and dialog."""
import asyncio
from contextlib import nullcontext
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import flet as ft
import pytest

from flet_settings import FletSettingsApp
import animation_preview
from room_settings import RoomSettings
from utils import _read_from_env_file


def make_app():
    app = FletSettingsApp()
    app.page = Mock(spec=ft.Page)
    app.animation_port_field = ft.TextField(value='8765')
    with patch('room_settings.configured_room_entries', return_value=[]), \
         patch('room_settings.rooms_enabled', return_value=False):
        app.room_settings = RoomSettings(app.page)
    app.room_settings.enabled.value = True
    return app


def test_invalid_rooms_show_visible_dialog_and_do_not_write():
    app = make_app()
    app.room_settings.add_room()
    with patch.object(app, '_save_env_file') as save:
        asyncio.run(app._save_settings_async(None))
    save.assert_not_called()
    dialog = app.page.open.call_args.args[0]
    assert isinstance(dialog, ft.AlertDialog)
    assert dialog.title.value == 'Validation Error'
    assert 'select a microphone and speaker' in dialog.content.value


def test_preview_uses_unsaved_animation_controls():
    app = make_app()
    app.animation_preview_button = Mock(disabled=False)
    app.animation_theme_dropdown = SimpleNamespace(value='ember')
    app.animation_size_slider = SimpleNamespace(value=65)

    with patch('flet_settings.subprocess.run') as run, patch.object(app, '_save_env_file') as save:
        asyncio.run(app._show_animation_preview(None))

    assert run.call_args.args[0][-4:] == ['--preview-animation', 'ember', '--preview-size', '65']
    assert run.call_args.kwargs['check'] is True
    assert run.call_args.kwargs['env']['GLASSIST_PREVIEW_PROCESS'] == '1'
    assert app.animation_preview_button.disabled is False
    save.assert_not_called()


def test_windows_preview_configures_transparency_before_showing_the_window():
    server = Mock(port=12345, server=None)
    window = MagicMock()
    before_show = window.events.before_show

    def create_window(title, url, **options):
        assert os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] == "00000000"
        assert os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] == "--existing-flag"
        assert options["transparent"] is True
        assert url.endswith("ember.html#animation_port=12345&animation_size=65")
        return window

    with patch.dict(os.environ, {"WEBVIEW2_DEFAULT_BACKGROUND_COLOR": "FF000000",
                                 "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--existing-flag"}), \
         patch("animation_preview.platform.system", return_value="Windows"), \
         patch("animation_preview.AnimationServer", return_value=server), \
         patch("animation_preview.webview.create_window", side_effect=create_window), \
         patch("animation_preview._play_sequence") as play, \
         patch("animation_preview.webview.start", side_effect=lambda callback, **_: callback()) as start:
        animation_preview.play_animation_preview("ember", 65)

    before_show.__iadd__.assert_called_once_with(animation_preview.configure_windows_overlay)
    assert start.call_args.kwargs["gui"] == "edgechromium"
    play.assert_called_once_with(window, server, None)
    server.stop.assert_called_once()


@pytest.mark.parametrize('disk_failure', [False, True])
@pytest.mark.parametrize(('output', 'window_enabled', 'wallpaper_enabled'), [
    ('none', 'false', 'false'),
    ('window', 'true', 'false'),
    ('wallpaper', 'false', 'true'),
    ('both', 'true', 'true'),
])
def test_save_button_writes_rooms_or_reports_disk_error(
    tmp_path, disk_failure, output, window_enabled, wallpaper_enabled,
):
    app = make_app()
    app.on_saved = Mock(return_value=['Rooms (beta)'])
    room = {'id': 'salon', 'name': 'Pokój', 'input_device': 1, 'output_device': 2, 'port': 6053}
    app.room_settings.add_room(room)
    text_fields = {
        'connection_mode_dropdown': 'websocket', 'host_field': '', 'token_field': '',
        'microphone_dropdown': '-1', 'output_device_dropdown': '-1', 'pipeline_dropdown': '',
        'hotkey_dropdown': 'ctrl+shift+h', 'activation_sound_dropdown': 'activation.wav',
        'processing_sound_start_dropdown': 'stt_end',
        'deactivation_sound_dropdown': 'deactivation.wav', 'processing_sound_dropdown': 'processing.wav',
        'sample_rate_dropdown': '16000', 'output_sample_rate_dropdown': '-1',
        'frame_duration_dropdown': '30', 'media_player_entities_field': '',
        'timer_sound_field': '', 'device_name_field': 'GLaSSIST', 'esphome_port_field': '6053',
        'language_dropdown': 'pl', 'animation_theme_dropdown': 'hud',
        'animation_output_dropdown': output,
    }
    for name, value in text_fields.items():
        setattr(app, name, SimpleNamespace(value=value))
    for name in ('wake_word_enabled', 'sound_feedback_switch', 'processing_sound_switch',
                 'debug_switch', 'response_text_switch',
                 'noise_suppression_switch', 'continue_on_question_switch', 'save_detections_switch'):
        setattr(app, name, ft.Switch(value=False))
    app.tts_streaming_switch = ft.Switch(value=False)
    app.wake_word_interrupt_switch = ft.Switch(value=True)
    app.mic_on_demand_switch = ft.Switch(value=True)
    app.noise_gate_switch = ft.Switch(value=True)
    for name, value in {'silence_slider': 0.8, 'vad_slider': 3, 'wake_threshold_slider': 0.5,
                        'vad_threshold_slider': 0.3, 'target_volume_slider': 0.3,
                        'conversation_timeout_slider': 300, 'no_speech_slider': 5, 'noise_gate_slider': 8, 'animation_size_slider': 65}.items():
        setattr(app, name, SimpleNamespace(value=value))
    app.save_detections_switch.value = True
    app.selected_models_column = ft.Column()
    asyncio.run(app._populate_wake_word_models('hey_jarvis'))
    env = tmp_path / '.env'
    disk = patch('flet_settings.os.replace', side_effect=OSError('disk failure')) if disk_failure else nullcontext()
    with patch('flet_settings.platform_utils.get_env_file_path', return_value=env), \
         patch.dict('sys.modules', {'openwakeword': Mock()}), disk:
        asyncio.run(app._save_settings_async(None))
        if not disk_failure:
            with patch('utils._read_from_env_file', side_effect=_read_from_env_file):
                reopened = FletSettingsApp()._load_current_settings()
    if disk_failure:
        app.on_saved.assert_not_called()
        assert not env.exists()
        dialog = app.page.open.call_args.args[0]
        assert dialog.title.value == 'Save Error'
        assert 'disk failure' in dialog.content.value
        return
    values = dict(line.split('=', 1) for line in env.read_text(encoding='utf-8').splitlines()
                  if line and not line.startswith('#'))
    assert values['CONNECTION_MODE'] == 'esphome'
    assert values['HA_ROOMS_ENABLED'] == 'true'
    assert values['HA_WAKE_WORD_ENABLED'] == 'true'
    assert reopened['HA_PROCESSING_SOUND_START'] == 'stt_end'
    assert reopened['HA_TTS_STREAMING'] is False
    assert reopened['HA_WAKE_WORD_INTERRUPT'] is True
    assert reopened['HA_NO_SPEECH_TIMEOUT'] == 5
    assert reopened['HA_NOISE_GATE_ENABLED'] is True
    assert reopened['HA_NOISE_GATE_THRESHOLD_DB'] == 8
    assert values['HA_NOISE_GATE_HOLD_MS'] == '600'
    assert json.loads(values['HA_ROOMS']) == [room]
    assert values['HA_LANGUAGE'] == 'pl'
    assert values['HA_ANIMATION_THEME'] == reopened['HA_ANIMATION_THEME'] == 'hud'
    assert values['HA_ANIMATIONS_ENABLED'] == window_enabled
    assert values['HA_WALLPAPER_ENABLED'] == wallpaper_enabled
    assert reopened['ANIMATION_OUTPUT'] == output
    assert values['HA_ANIMATION_SIZE'] == '65'
    assert reopened['HA_ANIMATION_SIZE'] == 65
    assert values['HA_WAKE_WORD_SAVE_DETECTIONS'] == 'true'
    assert values['HA_MIC_ON_DEMAND'] == 'true'
    dialog = app.page.open.call_args.args[0]
    assert dialog.title.value == 'Settings Saved'
    app.on_saved.assert_called_once_with()
    assert 'Restart' in dialog.content.value and 'Rooms (beta)' in dialog.content.value


def test_esphome_controls_follow_mode_and_parent_switches():
    app = make_app()
    app.connection_mode_dropdown = ft.Dropdown(value="websocket")
    app.host_field = ft.TextField(value='')
    app.token_field = ft.TextField(value='')
    with patch('utils._read_from_env_file', return_value=None), \
         patch.dict('os.environ', {'HA_TTS_STREAMING': 'false', 'HA_WAKE_WORD_INTERRUPT': 'true',
                                   'HA_PROCESSING_SOUND_START': 'stt_end',
                                   'HA_PROCESSING_SOUND': 'false', 'HA_WAKE_WORD_ENABLED': 'false'}), \
         patch.object(app, '_refresh_microphones_async', AsyncMock()), \
         patch.object(app, '_refresh_output_devices_async', AsyncMock()):
        settings = app._load_current_settings()
        asyncio.run(app._create_audio_tab(settings))
        asyncio.run(app._create_wake_word_tab(settings))

    assert app.processing_sound_start_dropdown.disabled
    assert app.tts_streaming_switch.disabled
    assert app.no_speech_slider.disabled and app.noise_gate_switch.disabled
    assert app.wake_word_interrupt_switch.disabled
    assert not app.mic_on_demand_switch.disabled

    app.connection_mode_dropdown.value = "esphome"
    app._on_esphome_audio_setting_changed(None)
    assert not app.tts_streaming_switch.disabled
    assert not app.no_speech_slider.disabled and not app.noise_gate_switch.disabled
    assert app.noise_gate_slider.disabled
    assert app.processing_sound_start_dropdown.disabled
    assert app.wake_word_interrupt_switch.disabled

    app.processing_sound_switch.value = True
    app.wake_word_enabled.value = True
    asyncio.run(app._on_wake_word_toggle(None))
    assert not app.processing_sound_start_dropdown.disabled
    assert not app.wake_word_interrupt_switch.disabled
    assert app.mic_on_demand_switch.disabled
    assert app.processing_sound_start_dropdown.value == 'stt_end'
    assert app.tts_streaming_switch.value is False
    assert app.wake_word_interrupt_switch.value is True


def test_dialog_closes_and_runs_callback():
    # Test the same reporting path used by validation and failed writes.
    app = make_app()
    asyncio.run(app._show_dialog('Save Error', 'Cannot write settings'))
    dialog = app.page.open.call_args.args[0]
    assert dialog.content.value == 'Cannot write settings'
    callback = Mock()
    app._close_dialog(dialog, callback)
    app.page.close.assert_called_once_with(dialog)
    callback.assert_called_once()


def test_save_keeps_entries_the_dialog_does_not_manage(tmp_path):
    from collections import defaultdict
    env = tmp_path / '.env'
    env.write_text('HA_PROMPT_SERVER_PORT=9000\n'
                   'WINDOW_WIDTH = 600\n'
                   '# my note\n'
                   'HA_PIPELINE_ID=old-pipeline\n'
                   'HA_HOTKEY=ctrl+alt+x\n', encoding='utf-8')
    settings = defaultdict(str, CONNECTION_MODE='esphome', HA_HOTKEY='ctrl+shift+g')
    with patch('flet_settings.platform_utils.get_env_file_path', return_value=env), \
         patch('flet_settings.utils.get_env', return_value=''):
        assert FletSettingsApp._save_env_file(None, settings)['success']
    content = env.read_text(encoding='utf-8')
    assert 'HA_PROMPT_SERVER_PORT=9000\n' in content
    assert 'WINDOW_WIDTH = 600\n' in content
    # Keys the dialog writes itself are not duplicated or resurrected.
    assert content.count('HA_HOTKEY=') == 1 and 'HA_HOTKEY=ctrl+shift+g' in content
    assert 'old-pipeline' not in content
    with patch('utils.platform_utils.get_env_file_path', return_value=env), \
         patch('utils._read_from_env_file', side_effect=_read_from_env_file), \
         patch.dict(os.environ, {'HA_PIPELINE_ID': 'old-pipeline', 'HA_TIMER_SOUND': 'old.wav'}):
        import utils
        assert utils.get_env('HA_PIPELINE_ID') == utils.get_env('HA_TIMER_SOUND') == ''


def test_close_while_settings_start():
    app = FletSettingsApp()
    app._create_ui = AsyncMock()
    page = Mock(spec=ft.Page)
    assert app.close()
    asyncio.run(app.main(page))
    page.window.destroy.assert_called_once_with()
    app._create_ui.assert_not_awaited()


def test_close_during_background_work():
    app = FletSettingsApp()
    page = Mock(spec=ft.Page, executor=None)
    waiting = threading.Event()
    release = threading.Event()
    destroyed = threading.Event()

    def work():
        waiting.set()
        release.wait(5)

    async def create_ui(_):
        await app._run_worker(work, 6)

    app._create_ui = create_ui
    page.window.destroy.side_effect = destroyed.set
    app._thread = threading.Thread(target=lambda: asyncio.run(app.main(page)))
    app._thread.start()
    try:
        assert waiting.wait(2)
        assert not app.close(timeout=0)
        assert destroyed.wait(1)
        assert page.window.destroy.call_count == 1
    finally:
        release.set()
        app._thread.join(2)
    assert app.close() and not app.is_alive()


def test_pipeline_survives_slow_or_failed_discovery(monkeypatch):
    monkeypatch.setenv('HA_PIPELINE_ID', 'existing')
    app = make_app()
    asyncio.run(app._create_connection_tab(app._load_current_settings()))
    assert app.pipeline_dropdown.value == 'existing'
    assert [option.key for option in app.pipeline_dropdown.options] == ['', 'existing']
    app.pipeline_dropdown.value = ''
    app.pipelines_data = [{'name': 'Sample', 'id': 'existing'}]
    asyncio.run(app._update_pipeline_dropdown())
    assert app.pipeline_dropdown.value == ''
