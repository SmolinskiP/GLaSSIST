"""
Tests for main module (HAAssistApp).
"""
import pytest
import os
import threading
import asyncio
import sys
from unittest.mock import Mock, patch, AsyncMock, MagicMock, mock_open
import main


@pytest.fixture(autouse=True)
def websocket_mode_env():
    """utils loads the developer's .env at import, so pin the mode-dependent settings."""
    with patch.dict('os.environ', {
        'CONNECTION_MODE': 'websocket',
        'HA_ROOMS_ENABLED': 'false'
    }):
        yield


class TestHAAssistApp:
    """Test cases for HAAssistApp class."""
    
    @patch('main.check_linux_dependencies')
    @patch('main.platform.system')
    def test_init_windows(self, mock_system, mock_check_deps):
        """Test app initialization on Windows."""
        mock_system.return_value = "Windows"
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATIONS_ENABLED': 'true'
        }):
            with patch('main.WakeWordDetector') as mock_detector:
                app = main.HAAssistApp()
                
                assert app.is_windows is True
                assert app.is_linux is False
                assert app.animations_enabled is True
                mock_check_deps.assert_not_called()
    
    @patch('main.check_linux_dependencies')
    @patch('main.platform.system')
    def test_init_linux_dependencies_ok(self, mock_system, mock_check_deps):
        """Test app initialization on Linux with dependencies."""
        mock_system.return_value = "Linux"
        mock_check_deps.return_value = True
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATIONS_ENABLED': 'false'
        }):
            with patch('main.WakeWordDetector') as mock_detector:
                app = main.HAAssistApp()
                
                assert app.is_windows is False
                assert app.is_linux is True
                assert app.animations_enabled is False
                mock_check_deps.assert_called_once()
    
    @patch('main.check_linux_dependencies')
    @patch('main.platform.system')
    @patch('sys.exit')
    def test_init_linux_dependencies_missing(self, mock_exit, mock_system, mock_check_deps):
        """Test app initialization on Linux with missing dependencies."""
        mock_system.return_value = "Linux"
        mock_check_deps.return_value = False
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.WakeWordDetector') as mock_detector:
                main.HAAssistApp()
                
                mock_exit.assert_called_once_with(1)
    
    @patch('main.WakeWordDetector')
    def test_setup_wake_word_detector_success(self, mock_detector_class):
        """Test successful wake word detector setup."""
        mock_detector = Mock()
        mock_detector.enabled = True
        mock_detector_class.return_value = mock_detector
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"):
                app = main.HAAssistApp()
                
                assert app.wake_word_detector == mock_detector
                mock_detector_class.assert_called_once_with(
                    callback=app.on_wake_word_detected
                )
    
    @patch('main.WakeWordDetector')
    def test_setup_wake_word_detector_failure(self, mock_detector_class):
        """Test wake word detector setup failure."""
        mock_detector_class.side_effect = Exception("Detector error")
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"):
                app = main.HAAssistApp()
                
                assert app.wake_word_detector is None
    
    def test_on_wake_word_detected_idle(self):
        """Test wake word detection when app is idle."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.animation_server.current_state = "hidden"
                
                with patch.object(app, 'on_voice_command_trigger') as mock_trigger:
                    app.on_wake_word_detected("alexa", 0.7)
                    
                    mock_trigger.assert_called_once()
    
    def test_on_wake_word_detected_busy(self):
        """Test wake word detection when app is busy."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.animation_server.current_state = "listening"
                
                with patch.object(app, 'on_voice_command_trigger') as mock_trigger:
                    app.on_wake_word_detected("alexa", 0.7)
                    
                    mock_trigger.assert_not_called()
    
    def test_on_wake_word_detected_esphome(self):
        """Test wake word detection in ESPHome mode wakes the satellite."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'CONNECTION_MODE': 'esphome'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):

                app = main.HAAssistApp()
                app.satellite_server = Mock()
                app.animation_server = Mock()

                with patch.object(app, 'on_voice_command_trigger') as mock_trigger:
                    app.on_wake_word_detected("alexa", 0.7)

                    app.satellite_server.wakeup.assert_called_once()
                    mock_trigger.assert_not_called()

    @patch('main.check_linux_dependencies', return_value=True)
    @patch('main.platform.system')
    def test_create_tray_icon_linux(self, mock_system, mock_check_deps):
        """Test tray icon creation on Linux without AppIndicator (skipped)."""
        mock_system.return_value = "Linux"

        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.WakeWordDetector'):
                app = main.HAAssistApp()
                
                app.create_tray_icon()
                
                # Should not create tray icon on Linux
                assert app.tray_icon is None
    
    @patch('main.platform.system')
    @patch('main.get_icon_path')
    @patch('main.pystray.Icon')
    def test_create_tray_icon_windows_success(self, mock_icon, mock_get_icon, mock_system):
        """Test successful tray icon creation on Windows."""
        mock_system.return_value = "Windows"
        mock_get_icon.return_value = "/path/to/icon.ico"
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.WakeWordDetector'), \
                 patch('os.path.exists', return_value=True), \
                 patch('PIL.Image.open') as mock_image:
                
                app = main.HAAssistApp()
                app.create_tray_icon()
                
                mock_icon.assert_called_once()
                assert app.tray_icon is not None
    
    @patch('main.platform.system')
    @patch('main.get_icon_path')
    @patch('main.pystray.Icon')
    def test_create_tray_icon_fallback(self, mock_icon, mock_get_icon, mock_system):
        """Test tray icon creation with fallback icon."""
        mock_system.return_value = "Windows"
        mock_get_icon.return_value = "/nonexistent/icon.ico"
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.WakeWordDetector'), \
                 patch('os.path.exists', return_value=False), \
                 patch.object(main.HAAssistApp, '_create_fallback_icon') as mock_fallback:
                
                app = main.HAAssistApp()
                app.create_tray_icon()
                
                mock_fallback.assert_called_once()
                mock_icon.assert_called_once()
    
    def test_show_wake_word_status_enabled_running(self):
        """Test wake word status display when enabled and running."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                
                # Mock detector info
                app.wake_word_detector.get_model_info.return_value = {
                    'enabled': True,
                    'is_running': True,
                    'selected_models': ['alexa', 'jarvis'],
                    'detection_threshold': 0.5,
                    'vad_threshold': 0.3,
                    'noise_suppression': False,
                    'available_models': ['alexa', 'jarvis', 'hal']
                }
                
                with patch('builtins.print') as mock_print:
                    app._show_wake_word_status()
                    
                    # Should show success animation
                    app.animation_server.show_success.assert_called_once()
                    # Should print status
                    assert mock_print.call_count > 5
    
    def test_show_wake_word_status_disabled(self):
        """Test wake word status display when disabled."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                
                # Mock detector info
                app.wake_word_detector.get_model_info.return_value = {
                    'enabled': False,
                    'is_running': False,
                    'selected_models': [],
                    'detection_threshold': 0.5,
                    'vad_threshold': 0.3,
                    'noise_suppression': False,
                    'available_models': []
                }
                
                app._show_wake_word_status()
                
                # Should show error animation
                app.animation_server.show_error.assert_called_once()
    
    def test_toggle_wake_word_detection_pause(self):
        """Test pausing wake word detection."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                app.wake_word_detector.enabled = True
                app.wake_word_detector.is_running = True
                
                with patch.object(app, 'stop_wake_word_detection') as mock_stop, \
                     patch.object(app, '_refresh_tray_menu') as mock_refresh:
                    
                    app._toggle_wake_word_detection()
                    
                    mock_stop.assert_called_once()
                    mock_refresh.assert_called_once()
                    app.animation_server.show_error.assert_called_once()
    
    def test_toggle_wake_word_detection_resume(self):
        """Test resuming wake word detection."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                app.wake_word_detector.enabled = True
                app.wake_word_detector.is_running = False
                
                with patch.object(app, 'start_wake_word_detection', return_value=True) as mock_start, \
                     patch.object(app, '_refresh_tray_menu') as mock_refresh:
                    
                    app._toggle_wake_word_detection()
                    
                    mock_start.assert_called_once()
                    mock_refresh.assert_called_once()
                    app.animation_server.show_success.assert_called_once()
    
    def test_toggle_wake_word_detection_disabled(self):
        """Test toggle when wake word detection is disabled."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                app.wake_word_detector.enabled = False
                
                app._toggle_wake_word_detection()
                
                # Should show error about disabled detection
                app.animation_server.show_error.assert_called_once()
    
    def test_restart_wake_word_success(self):
        """Test successful wake word restart."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                app.wake_word_detector.reload_models.return_value = True
                
                with patch.object(app, 'stop_wake_word_detection') as mock_stop, \
                     patch.object(app, '_refresh_tray_menu') as mock_refresh:
                    
                    app._restart_wake_word()
                    
                    mock_stop.assert_called_once()
                    app.wake_word_detector.reload_models.assert_called_once()
                    mock_refresh.assert_called_once()
                    app.animation_server.show_success.assert_called_once()
    
    def test_restart_wake_word_failure(self):
        """Test failed wake word restart."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.wake_word_detector = Mock()
                app.wake_word_detector.reload_models.return_value = False
                
                with patch.object(app, 'stop_wake_word_detection') as mock_stop, \
                     patch.object(app, '_refresh_tray_menu') as mock_refresh:
                    
                    app._restart_wake_word()
                    
                    mock_stop.assert_called_once()
                    app.wake_word_detector.reload_models.assert_called_once()
                    mock_refresh.assert_called_once()
                    app.animation_server.show_error.assert_called_once()
    
    @pytest.mark.parametrize("configured_port, expected_port", [("4820", 4820), ("65536", 8765)])
    def test_setup_animation_server_enabled(self, configured_port, expected_port):
        """Test animation server setup when enabled."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATIONS_ENABLED': 'true',
            'ANIMATION_PORT': configured_port,
        }), patch('utils._read_from_env_file', return_value=None):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch('animation_server.AnimationServer') as mock_server:
                
                mock_server_instance = Mock()
                mock_server.return_value = mock_server_instance
                
                app = main.HAAssistApp()
                app.setup_animation_server()
                
                mock_server.assert_called_once_with(
                    port=expected_port, overlay_enabled=True, wallpaper_theme=None,
                )
                mock_server_instance.set_voice_command_callback.assert_called_once()
                mock_server_instance.start.assert_called_once()
                assert app.animation_server == mock_server_instance
                mock_server_instance.set_window_visibility_callback.assert_called_once_with(
                    app._sync_windows_overlay_visibility,
                )

    @patch('main.check_linux_dependencies', return_value=True)
    def test_setup_animation_server_linux_visibility_callback(self, mock_check_deps):
        """Test animation server gets the window visibility callback on Linux."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATIONS_ENABLED': 'true'
        }):
            with patch('main.platform.system', return_value="Linux"), \
                 patch('main.WakeWordDetector'), \
                 patch('animation_server.AnimationServer') as mock_server:

                app = main.HAAssistApp()
                app.setup_animation_server()

                mock_server.return_value.set_window_visibility_callback.assert_called_once()

    def test_setup_animation_server_disabled(self):
        """Test animation server setup when disabled."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATIONS_ENABLED': 'false'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch('main.DummyAnimationServer') as mock_dummy:
                
                mock_dummy_instance = Mock()
                mock_dummy.return_value = mock_dummy_instance
                
                app = main.HAAssistApp()
                app.setup_animation_server()
                
                mock_dummy.assert_called_once()
                mock_dummy_instance.set_voice_command_callback.assert_called_once()
                mock_dummy_instance.start.assert_called_once()
                assert app.animation_server == mock_dummy_instance
    
    @patch('main.SatelliteServer')
    @patch('main.threading.Thread')
    @patch('main.WakeWordDetector')
    def test_start_esphome_without_animations(self, mock_detector, mock_thread, mock_satellite):
        with patch.dict('os.environ', {
            'CONNECTION_MODE': 'esphome',
            'HA_ANIMATIONS_ENABLED': 'false',
        }), patch('main.platform.system', return_value="Windows"):
            app = main.HAAssistApp()
            app.setup_animation_server()
            app._start_esphome_mode()

        assert isinstance(app.animation_server, main.DummyAnimationServer)
        assert app.animation_server.current_state == "connecting"
        assert app.satellite_server is mock_satellite.return_value
        assert mock_thread.return_value.start.call_count == 2

    @pytest.mark.parametrize(('theme', 'filename'), [
        ('classic', 'index.html'), ('invalid', 'index.html'),
        ('ognisko', 'campfire.html'), ('pustka', 'void.html'),
        *((theme, f'{theme}.html') for theme in main.utils.ANIMATION_THEMES if theme != 'classic'),
    ])
    @patch('main.webview.create_window')
    def test_setup_webview_success(self, mock_create_window, theme, filename):
        """Load the selected overlay without changing the window configuration."""
        mock_window = MagicMock()
        mock_create_window.return_value = mock_window
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_ANIMATION_THEME': theme,
            'HA_ANIMATION_SIZE': '100',
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock(port=4820)
                result = app.setup_webview()
                
                assert result is True
                assert app.window == mock_window
                mock_create_window.assert_called_once()
                assert mock_create_window.call_args.args[1].endswith(f"{filename}#animation_port=4820")
                assert mock_create_window.call_args.kwargs["transparent"] is True
                assert mock_create_window.call_args.kwargs["hidden"] is True
                assert mock_create_window.call_args.kwargs["focus"] is False

    @pytest.mark.parametrize("theme", ["classic", "hud"])
    @patch('main.webview.create_window')
    def test_setup_webview_scales_the_animation(self, mock_create_window, theme):
        app = main.HAAssistApp.__new__(main.HAAssistApp)
        app.animation_server = Mock(port=4820)
        app.is_windows = True
        window = mock_create_window.return_value
        loaded_event = window.events.loaded
        with patch.dict('os.environ', {'HA_ANIMATION_THEME': theme, 'HA_ANIMATION_SIZE': '70'}):
            assert app.setup_webview()

        url = mock_create_window.call_args.args[1]
        if theme == 'hud':
            assert url.endswith('hud.html#animation_port=4820&animation_size=70')
        else:
            assert url.endswith('index.html#animation_port=4820')
            callback = loaded_event.__iadd__.call_args_list[0].args[0]
            callback(window)
            window.load_css.assert_called_once_with('#canvas { transform: scale(0.7); }')

    def test_windows_overlay_visibility_handles_changes_before_load_and_after_idle(self):
        app = main.HAAssistApp.__new__(main.HAAssistApp)
        app.animation_server = Mock(current_state="listening")
        app.window = Mock()
        app.window.events.loaded.is_set.return_value = False
        with patch("main.set_windows_overlay_visible") as show:
            app._sync_windows_overlay_visibility(True)
            show.assert_not_called()
            app._sync_windows_overlay_visibility()
            assert show.call_args.args[1]() is True
            app.window.events.loaded.is_set.return_value = True
            app.animation_server.current_state = "hidden"
            app._sync_windows_overlay_visibility(False)
            assert show.call_args.args[1]() is False
    
    @patch('main.webview.create_window')
    def test_setup_webview_missing_frontend(self, mock_create_window):
        """Test webview setup with missing frontend file."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch('os.path.exists', return_value=False):
                
                app = main.HAAssistApp()
                result = app.setup_webview()
                
                assert result is False
                mock_create_window.assert_not_called()
    
    def test_activation_hotkey_fires_once_per_press(self):
        mock_keyboard = Mock(KEY_DOWN="down", KEY_UP="up")
        mock_keyboard.parse_hotkey_combinations.return_value = (((29, 42, 34), (29, 54, 34)),)

        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_HOTKEY': 'ctrl+shift+g'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch('utils._read_from_env_file', return_value=None), \
                 patch.dict(sys.modules, {'keyboard': mock_keyboard}):

                app = main.HAAssistApp()
                app.on_activation_hotkey = Mock()
                assert app.setup_hotkey()

                mock_keyboard.parse_hotkey_combinations.assert_called_once_with('ctrl+shift+g')
                mock_keyboard.add_hotkey.assert_called_once_with('escape', app.hide_interface)
                on_key = mock_keyboard.hook.call_args.args[0]
                for event_type, scan_code in [
                    ('down', 34), ('up', 34),
                    ('down', 29), ('down', 42), ('down', 34), ('down', 34), ('down', 34),
                ]:
                    on_key(Mock(event_type=event_type, scan_code=scan_code))
                app.on_activation_hotkey.assert_called_once()

                on_key(Mock(event_type='up', scan_code=34))
                on_key(Mock(event_type='down', scan_code=34))
                assert app.on_activation_hotkey.call_count == 2

    def test_setup_hotkey_import_error(self):
        """Test hotkey setup with import error."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch.dict(sys.modules, {'keyboard': None}):

                app = main.HAAssistApp()
                result = app.setup_hotkey()

                assert result is False

    def test_setup_hotkey_exception(self):
        """Test hotkey setup with exception."""
        mock_keyboard = Mock()
        mock_keyboard.parse_hotkey_combinations.side_effect = ValueError("Hotkey error")

        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'), \
                 patch.dict(sys.modules, {'keyboard': mock_keyboard}):

                app = main.HAAssistApp()
                result = app.setup_hotkey()

                assert result is False

    @patch('main.asyncio')
    @patch('main.threading.Thread')
    def test_on_voice_command_trigger_idle(self, mock_thread, mock_asyncio):
        """Test voice command trigger when idle."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.animation_server.current_state = "hidden"
                
                mock_thread_instance = Mock()
                mock_thread.return_value = mock_thread_instance
                
                app.on_voice_command_trigger()
                
                mock_thread.assert_called_once()
                assert mock_thread.call_args.kwargs['daemon'] is True
                mock_thread_instance.start.assert_called_once()

    def test_on_voice_command_trigger_esphome(self):
        """Test voice command trigger in ESPHome mode starts a satellite conversation."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'CONNECTION_MODE': 'esphome'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):

                app = main.HAAssistApp()
                app.satellite_server = Mock()

                with patch('main.threading.Thread') as mock_thread:
                    app.on_voice_command_trigger()

                    app.satellite_server.start_conversation.assert_called_once()
                    mock_thread.assert_not_called()

    def test_second_hotkey_cancels_websocket_task(self):
        started = threading.Event()
        stopped = threading.Event()

        async def run(cancel_event):
            started.set()
            try:
                await asyncio.Future()
            finally:
                if cancel_event.is_set():
                    stopped.set()

        with patch('main.platform.system', return_value="Windows"), patch('main.WakeWordDetector'):
            app = main.HAAssistApp()
        app.animation_server = Mock(current_state="hidden")
        app.process_voice_command = AsyncMock(side_effect=run)
        app.on_activation_hotkey()
        assert started.wait(2)
        app.on_activation_hotkey()
        assert stopped.wait(2)
        app.process_voice_command.assert_awaited_once()

    def test_on_voice_command_trigger_busy(self):
        """Test voice command trigger when busy."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.animation_server.current_state = "listening"
                
                with patch('main.threading.Thread') as mock_thread:
                    app.on_voice_command_trigger()
                    
                    mock_thread.assert_not_called()
    
    def test_only_one_settings_window_and_no_reopen_during_shutdown(self):
        with patch('main.WakeWordDetector'), patch('flet_settings.show_flet_settings') as show:
            app = main.HAAssistApp()
            app.open_settings()
            app.open_settings()
            app.cleanup()
            app.open_settings()
            show.assert_called_once_with(None, on_saved=app.reload_settings)
            show.return_value.close.assert_called_once_with(timeout=3.0)

    def test_open_settings_raises_the_open_window_or_replaces_a_browser_fallback(self):
        with patch('main.WakeWordDetector'), patch('flet_settings.show_flet_settings') as show:
            app = main.HAAssistApp()
            app.open_settings()
            show.return_value.bring_to_front.return_value = False
            app.open_settings()
            assert show.call_count == 2
            show.return_value.bring_to_front.assert_called_once_with()

    def test_reload_does_not_retry_a_hotkey_that_cannot_be_registered(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'keyboard', None)
        with patch('main.WakeWordDetector'), patch('main.i18n.init_from_env'):
            app = main.HAAssistApp()
            assert not app.setup_hotkey()
            assert 'Activation Hotkey' not in app.reload_settings()
            monkeypatch.setenv('HA_HOTKEY', 'ctrl+alt+j')
            assert 'Activation Hotkey' in app.reload_settings()

    def test_reload_applies_hotkey_threshold_and_response_but_preserves_pending_changes(self, monkeypatch):
        keyboard = Mock()
        keyboard.parse_hotkey_combinations.return_value = (((29, 42, 34),),)
        old, new = Mock(), Mock()
        keyboard.hook.side_effect = [old, new]
        monkeypatch.setitem(sys.modules, 'keyboard', keyboard)
        monkeypatch.setenv('HA_WAKE_WORD_ENABLED', 'true')
        monkeypatch.setenv('HA_MICROPHONE_INDEX', '3')
        monkeypatch.setenv('HA_HOTKEY', 'ctrl+shift+h')
        with patch('main.WakeWordDetector'), patch('main.i18n.init_from_env'):
            app = main.HAAssistApp()
            app.ha_client = Mock()
            app.conversation_manager = Mock()
            assert app.setup_hotkey()
            monkeypatch.setenv('HA_HOTKEY', 'ctrl+shift+g')
            monkeypatch.setenv('HA_MICROPHONE_INDEX', '7')
            monkeypatch.setenv('HA_RESPONSE_TEXT_ENABLED', 'false')
            monkeypatch.setenv('HA_WAKE_WORD_THRESHOLD', '0.68')
            assert app.reload_settings() == ['Microphone']
            assert not app.response_text_enabled
            app.wake_word_detector.update_threshold.assert_called_once_with(0.68)
            app.wake_word_detector.stop_detection.assert_not_called()
            assert app.reload_settings() == ['Microphone']
            monkeypatch.setenv('HA_MICROPHONE_INDEX', '3')
            assert app.reload_settings() == []
            old.assert_called_once_with()
            new.assert_not_called()
            keyboard.add_hotkey.assert_called_once_with('escape', app.hide_interface)

    def test_reload_overlay_uses_running_port_and_removes_classic_scaling(self, monkeypatch):
        monkeypatch.setenv('HA_ANIMATION_THEME', 'classic')
        monkeypatch.setenv('HA_ANIMATION_SIZE', '75')
        with patch('main.WakeWordDetector'), patch('main.webview.create_window') as create:
            app = main.HAAssistApp()
            app.animation_server = Mock(port=4820)
            assert app.setup_webview()
            callback = app._scale_canvas
            loaded = create.return_value.events.loaded
            monkeypatch.setenv('ANIMATION_PORT', '9876')
            monkeypatch.setenv('HA_ANIMATION_THEME', 'ember')
            app._reload_overlay()
            loaded.__isub__.assert_called_once_with(callback)
            monkeypatch.setenv('HA_ANIMATION_SIZE', '65')
            app._reload_overlay()
            app._reload_overlay()
            assert app.window.load_url.call_count == 2
            assert app.window.load_url.call_args.args[0].endswith('ember.html?size=65#animation_port=4820&animation_size=65')

    def test_cleanup_success(self):
        """Test successful cleanup."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                app.audio_manager = Mock()
                
                with patch.object(app, 'stop_wake_word_detection') as mock_stop:
                    app.cleanup()
                    
                    mock_stop.assert_called_once()
                    app.animation_server.stop.assert_called_once()
                    app.audio_manager.close_audio.assert_called_once()
    
    def test_cleanup_duplicate_call(self):
        """Test cleanup with duplicate call."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('main.platform.system', return_value="Windows"), \
                 patch('main.WakeWordDetector'):
                
                app = main.HAAssistApp()
                app.animation_server = Mock()
                
                with patch.object(app, 'stop_wake_word_detection') as mock_stop:
                    # First cleanup
                    app.cleanup()
                    
                    # Second cleanup should be skipped
                    app.cleanup()
                    
                    mock_stop.assert_called_once()
                    app.animation_server.stop.assert_called_once()


class TestValidateConfiguration:
    """Test cases for configuration validation."""
    
    def test_validate_configuration_valid(self):
        """Test configuration validation with valid config."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'valid_token',
            'HA_SAMPLE_RATE': '16000',
            'HA_FRAME_DURATION_MS': '30',
            'HA_VAD_MODE': '3',
            'HA_SOUND_FEEDBACK': 'true'
        }):
            with patch('os.path.exists', return_value=True), \
                 patch('main.validate_wake_word_config', return_value=[]):
                
                issues = main.validate_configuration()
                
                assert len(issues) == 0
    
    def test_validate_configuration_missing_required(self):
        """Test configuration validation with missing required fields."""
        with patch.dict('os.environ', {}, clear=True):
            with patch('main.validate_wake_word_config', return_value=[]):
                issues = main.validate_configuration()
                
                assert len(issues) >= 2  # Missing HOST and TOKEN
                assert any("HA_HOST" in issue for issue in issues)
                assert any("HA_TOKEN" in issue for issue in issues)
    
    def test_validate_configuration_invalid_values(self):
        """Test configuration validation with invalid values."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_SAMPLE_RATE': '12000',  # Invalid sample rate
            'HA_FRAME_DURATION_MS': '25',  # Invalid frame duration
            'HA_VAD_MODE': '5',  # Invalid VAD mode
            'ANIMATION_PORT': '99999'  # Invalid port
        }):
            with patch('main.validate_wake_word_config', return_value=[]):
                issues = main.validate_configuration()
                
                assert len(issues) >= 3
                assert any("sample rate" in issue for issue in issues)
                assert any("frame duration" in issue for issue in issues)
                assert any("VAD mode" in issue for issue in issues)
    
    def test_validate_configuration_missing_sound_files(self):
        """Test configuration validation with missing sound files."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_SOUND_FEEDBACK': 'true'
        }):
            with patch('os.path.exists', return_value=False), \
                 patch('main.validate_wake_word_config', return_value=[]):
                
                issues = main.validate_configuration()
                
                assert len(issues) >= 2  # Missing sound files
                assert any("activation.wav" in issue for issue in issues)
                assert any("deactivation.wav" in issue for issue in issues)
    
    def test_validate_configuration_esphome_skips_host_and_token(self):
        """Test ESPHome mode does not require HA_HOST and HA_TOKEN."""
        with patch.dict('os.environ', {
            'CONNECTION_MODE': 'esphome',
            'HA_HOST': '',
            'HA_TOKEN': '',
            'HA_SOUND_FEEDBACK': 'false'
        }), patch('main.rooms_enabled', return_value=False),              patch('main.validate_wake_word_config', return_value=[]):
            issues = main.validate_configuration()
            
            assert not any("HA_HOST" in issue or "HA_TOKEN" in issue for issue in issues)
    
    def test_validate_configuration_rooms_require_esphome(self):
        """Test multi-room is flagged outside ESPHome mode."""
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token',
            'HA_SOUND_FEEDBACK': 'false'
        }), patch('main.rooms_enabled', return_value=True),              patch('main.validate_wake_word_config', return_value=[]):
            issues = main.validate_configuration()
            
            assert any("Multi-room" in issue for issue in issues)


class TestMain:
    """Test cases for main function."""
    
    @pytest.fixture(autouse=True)
    def isolate_process(self):
        """Keep argparse away from pytest's argv and main() from exiting the process."""
        with patch.object(sys, 'argv', ['main.py']),              patch('main.os._exit') as mock_exit:
            self.mock_exit = mock_exit
            yield
    
    @patch('main.HAAssistApp')
    @patch('main.validate_configuration')
    @patch('builtins.print')
    def test_main_success(self, mock_print, mock_validate, mock_app):
        """Test successful main function execution."""
        mock_validate.return_value = []
        mock_app_instance = Mock()
        mock_app.return_value = mock_app_instance
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('os.path.exists', return_value=True), \
                 patch('main.open', mock_open(read_data='HA_HOST=localhost:8123\nHA_TOKEN=test_token')), \
                 patch('pyaudio.PyAudio') as mock_pyaudio:
                
                mock_audio = Mock()
                mock_pyaudio.return_value = mock_audio
                
                main.main()
                
                mock_app.assert_called_once_with(open_settings_on_start=False)
                mock_app_instance.run.assert_called_once()
                self.mock_exit.assert_called_once_with(0)
    
    @patch('main.HAAssistApp')
    @patch('main.validate_configuration', return_value=[])
    @patch('builtins.print')
    def test_main_settings_flag(self, mock_print, mock_validate, mock_app):
        """Test --settings flag is passed to the app."""
        with patch.object(sys, 'argv', ['main.py', '--settings']),              patch('os.path.exists', return_value=False),              patch('pyaudio.PyAudio'):
            main.main()
            
            mock_app.assert_called_once_with(open_settings_on_start=True)
    
    @patch('main.HAAssistApp')
    @patch('main.validate_configuration')
    @patch('builtins.print')
    def test_main_with_config_issues(self, mock_print, mock_validate, mock_app):
        """Test main function with configuration issues."""
        mock_validate.return_value = ["Missing HA_HOST", "Invalid VAD mode"]
        mock_app_instance = Mock()
        mock_app.return_value = mock_app_instance
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('os.path.exists', return_value=False), \
                 patch('pyaudio.PyAudio') as mock_pyaudio:
                
                mock_audio = Mock()
                mock_pyaudio.return_value = mock_audio
                
                main.main()
                
                # Should still run but print warnings
                mock_app.assert_called_once()
                mock_app_instance.run.assert_called_once()
                
                # Should print configuration issues
                printed_text = ' '.join(str(call) for call in mock_print.call_args_list)
                assert "CONFIGURATION ISSUES FOUND" in printed_text
    
    @patch('main.HAAssistApp')
    @patch('main.validate_configuration', return_value=[])
    @patch('builtins.print')
    def test_main_audio_init_warning(self, mock_print, mock_validate, mock_app):
        """Test main function with audio initialization warning."""
        mock_app_instance = Mock()
        mock_app.return_value = mock_app_instance
        
        with patch.dict('os.environ', {
            'HA_HOST': 'localhost:8123',
            'HA_TOKEN': 'test_token'
        }):
            with patch('os.path.exists', return_value=False), \
                 patch('pyaudio.PyAudio') as mock_pyaudio:
                
                mock_pyaudio.side_effect = Exception("Audio error")
                
                main.main()
                
                # Should still run but print audio warning
                mock_app.assert_called_once()
                mock_app_instance.run.assert_called_once()
                
                # Should print audio warning
                printed_text = ' '.join(str(call) for call in mock_print.call_args_list)
                assert "Audio initialization warning" in printed_text
    
    @patch('main.HAAssistApp')
    @patch('main.validate_configuration', return_value=[])
    @patch('builtins.print')  
    def test_main_env_file_handling(self, mock_print, mock_validate, mock_app):
        """Test main function environment file handling."""
        mock_app_instance = Mock()
        mock_app.return_value = mock_app_instance
        
        env_content = """HA_HOST=localhost:8123
HA_TOKEN=very_long_secret_token_that_should_be_hidden
HA_SAMPLE_RATE=16000
DEBUG=true"""
        
        with patch('os.path.exists', return_value=True), \
             patch('main.open', mock_open(read_data=env_content)), \
             patch('pyaudio.PyAudio') as mock_pyaudio:
            
            mock_audio = Mock()
            mock_pyaudio.return_value = mock_audio
            
            main.main()
            
            # Should hide token in output
            printed_text = ' '.join(str(call) for call in mock_print.call_args_list)
            assert "***HIDDEN***" in printed_text
            assert "very_long_secret_token" not in printed_text
