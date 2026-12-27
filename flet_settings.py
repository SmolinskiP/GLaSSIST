"""
Flet-based settings dialog for GLaSSIST Desktop
Replaces the problematic Tkinter-based settings
"""
import flet as ft
import asyncio
import os
import re
import threading
import webbrowser
import subprocess
import sys
import platform as platform_module
import utils
import platform_utils
from client import HomeAssistantClient
from audio import AudioManager
from version import __version__
import update_checker

import i18n

logger = utils.setup_logger()

# Translate the settings UI according to HA_LANGUAGE (see i18n.py, locales/)
i18n.init_from_env()
i18n.patch_flet(ft)

# Written only when set, so an emptied field must not bring back the old value.
_OPTIONAL_ENV_KEYS = {'HA_ROOMS_ENABLED', 'HA_ROOMS', 'HA_ROOMS_CONFIG'}

def _preserved_env_lines(env_path, env_content):
    """Keep entries the dialog does not manage, e.g. ones added by hand."""
    key_pattern = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=')
    written = {match.group(1) for line in env_content.splitlines()
               if (match := key_pattern.match(line))}
    try:
        with open(env_path, encoding='utf-8-sig') as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return ''
    except UnicodeDecodeError:
        logger.warning(f"Could not read {env_path} as UTF-8; entries added by hand are not kept")
        return ''
    kept = [line for line in lines
            if (match := key_pattern.match(line))
            and match.group(1) not in written
            and match.group(1) not in _OPTIONAL_ENV_KEYS]
    if not kept:
        return ''
    return "\n# === OTHER ===\n" + "\n".join(kept) + "\n"


class FletSettingsApp:
    def __init__(self, animation_server=None, on_saved=None):
        self.animation_server = animation_server
        self.on_saved = on_saved
        self._thread = None
        self._loop = None
        self._closing = threading.Event()
        self._web_fallback = False
        self.pipelines_data = []
        self.test_client = None
        self.mic_mapping = {}
        self.output_device_mapping = {}
        
    async def main(self, page: ft.Page):
        """Main Flet application entry point"""
        self.page = page
        self._loop = asyncio.get_running_loop()
        if self._closing.is_set():
            self._destroy_window()
            return

        page.title = i18n.t("GLaSSIST Settings")
        page.theme_mode = ft.ThemeMode.SYSTEM
        page.window_width = 1400
        page.window_height = 1000
        page.window_resizable = True
        
        # Try different fullscreen approaches
        try:
            page.window_maximized = True
        except:
            try:
                page.window_full_screen = True
            except:
                pass
        
        # Center window manually (window_center() not available in older Flet versions)
        try:
            page.window_center()
        except (AttributeError, TypeError):
            # Fallback for older Flet versions
            pass
        
        # Set app icon if available
        icon_path = os.path.join(os.path.dirname(__file__), 'img', 'icon.ico')
        if os.path.exists(icon_path):
            try:
                page.window_icon = icon_path
                logger.info(f"Settings window icon set: {icon_path}")
            except Exception as e:
                logger.debug(f"Could not set window icon: {e}")
        
        # Also try setting window icon via different property names
        try:
            page.window_icon_path = icon_path
        except:
            pass
        
        # Handle keyboard shortcuts
        def on_keyboard(e):
            if e.key == "Escape":
                logger.info("Escape pressed - closing settings")
                page.window.close()
        
        page.on_keyboard_event = on_keyboard
        
        # Load current settings
        current_settings = self._load_current_settings()
        
        # Create main layout
        await self._create_ui(current_settings)

    async def _run_worker(self, work, timeout):
        """Keep Flet responsive to close requests while waiting on devices or HA."""
        future = asyncio.get_running_loop().run_in_executor(self.page.executor, work)
        return await asyncio.wait_for(future, timeout)
        
    def _load_current_settings(self):
        """Load current settings from environment"""
        return {
            'HA_HOST': utils.get_env('HA_HOST', 'localhost:8123'),
            'HA_TOKEN': utils.get_env('HA_TOKEN', ''),
            'HA_PIPELINE_ID': utils.get_env('HA_PIPELINE_ID', ''),
            'HA_HOTKEY': utils.get_env('HA_HOTKEY', 'ctrl+shift+h'),
            'HA_VAD_MODE': utils.get_env('HA_VAD_MODE', 3, int),
            'HA_SILENCE_THRESHOLD_SEC': utils.get_env('HA_SILENCE_THRESHOLD_SEC', 0.8, float),
            'HA_SOUND_FEEDBACK': utils.get_env('HA_SOUND_FEEDBACK', 'true'),
            'HA_PROCESSING_SOUND': utils.get_env('HA_PROCESSING_SOUND', 'false'),
            'HA_PROCESSING_SOUND_START': utils.get_env('HA_PROCESSING_SOUND_START', 'stt_vad_end').lower(),
            'HA_TTS_STREAMING': utils.get_env_bool('HA_TTS_STREAMING', True),
            'HA_NO_SPEECH_TIMEOUT': utils.get_env('HA_NO_SPEECH_TIMEOUT', 0, float),
            'HA_NOISE_GATE_ENABLED': utils.get_env_bool('HA_NOISE_GATE_ENABLED', False),
            'HA_NOISE_GATE_THRESHOLD_DB': utils.get_env('HA_NOISE_GATE_THRESHOLD_DB', 10, float),
            'HA_SOUND_ACTIVATION': utils.get_env('HA_SOUND_ACTIVATION', 'activation.wav'),
            'HA_SOUND_DEACTIVATION': utils.get_env('HA_SOUND_DEACTIVATION', 'deactivation.wav'),
            'HA_SOUND_PROCESSING': utils.get_env('HA_SOUND_PROCESSING', 'processing.wav'),
            'HA_MICROPHONE_INDEX': utils.get_env('HA_MICROPHONE_INDEX', -1, int),
            'HA_OUTPUT_DEVICE_INDEX': utils.get_env('HA_OUTPUT_DEVICE_INDEX', -1, int),
            'HA_OUTPUT_SAMPLE_RATE': utils.get_env('HA_OUTPUT_SAMPLE_RATE', '-1'),
            'DEBUG': utils.get_env('DEBUG', 'false'),
            'ANIMATION_OUTPUT': utils.get_animation_output(),
            'HA_ANIMATION_THEME': utils.get_animation_theme(),
            'HA_ANIMATION_SIZE': utils.get_animation_size(),
            'HA_RESPONSE_TEXT_ENABLED': utils.get_env('HA_RESPONSE_TEXT_ENABLED', 'true'),
            'HA_LANGUAGE': i18n.normalize(utils.get_env('HA_LANGUAGE', 'en')),
            'HA_SAMPLE_RATE': str(utils.get_capture_sample_rate()),
            'HA_FRAME_DURATION_MS': utils.get_env('HA_FRAME_DURATION_MS', '30'),
            'ANIMATION_PORT': utils.get_env('ANIMATION_PORT', '8765'),
            'HA_WAKE_WORD_ENABLED': utils.get_env('HA_WAKE_WORD_ENABLED', 'false'),
            'HA_WAKE_WORD_INTERRUPT': utils.get_env_bool('HA_WAKE_WORD_INTERRUPT', False),
            'HA_MIC_ON_DEMAND': utils.get_env_bool('HA_MIC_ON_DEMAND', False),
            'HA_WAKE_WORD_MODELS': utils.get_env('HA_WAKE_WORD_MODELS', 'alexa'),
            'HA_WAKE_WORD_THRESHOLD': utils.get_env('HA_WAKE_WORD_THRESHOLD', 0.5, float),
            'HA_WAKE_WORD_VAD_THRESHOLD': utils.get_env('HA_WAKE_WORD_VAD_THRESHOLD', 0.3, float),
            'HA_WAKE_WORD_NOISE_SUPPRESSION': utils.get_env('HA_WAKE_WORD_NOISE_SUPPRESSION', 'false'),
            'HA_WAKE_WORD_SAVE_DETECTIONS': utils.get_env_bool('HA_WAKE_WORD_SAVE_DETECTIONS', False),
            'HA_MEDIA_PLAYER_ENTITIES': utils.get_env('HA_MEDIA_PLAYER_ENTITIES', ''),
            'HA_MEDIA_PLAYER_TARGET_VOLUME': utils.get_env('HA_MEDIA_PLAYER_TARGET_VOLUME', 0.3, float),
            'HA_TIMER_SOUND': utils.get_env('HA_TIMER_SOUND', ''),
            'HA_CONTINUE_ON_QUESTION': utils.get_env('HA_CONTINUE_ON_QUESTION', 'false'),
            'HA_CONVERSATION_TIMEOUT': utils.get_env('HA_CONVERSATION_TIMEOUT', 300, int),
            'CONNECTION_MODE': utils.get_env('CONNECTION_MODE', 'websocket'),
            'DEVICE_NAME': utils.get_env('DEVICE_NAME', 'GLaSSIST'),
            'ESPHOME_PORT': utils.get_env('ESPHOME_PORT', '6053'),
        }
    
    def _list_sound_files(self):
        """List audio files from the bundled and (in Flatpak) user 'sound' folders"""
        files = set()
        dirs = [utils.get_sound_dir()]
        user_dir = platform_utils.get_user_sound_dir()
        if user_dir is not None:
            dirs.append(str(user_dir))
        for d in dirs:
            try:
                files.update(
                    f for f in os.listdir(d)
                    if f.lower().endswith(('.wav', '.mp3', '.flac', '.ogg'))
                )
            except OSError:
                pass
        return sorted(files)

    async def _create_ui(self, current_settings):
        """Create the main UI"""
        # Title with icon
        title = ft.Container(
            content=ft.Column([
                ft.Row([
                    ft.Icon(ft.Icons.SETTINGS, size=32, color=ft.Colors.BLUE_600),
                    ft.Text(
                        "GLaSSIST Desktop Settings",
                        size=28,
                        weight=ft.FontWeight.BOLD,
                        color=ft.Colors.BLUE_800
                    )
                ], alignment=ft.MainAxisAlignment.CENTER, spacing=10),
                ft.Text(
                    "🎤 Voice Assistant Configuration",
                    size=14,
                    color=ft.Colors.GREY_600,
                    text_align=ft.TextAlign.CENTER
                )
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.only(bottom=20)
        )
        
        # Create tabs with scrollable content
        tabs = ft.Tabs(
            selected_index=0,
            animation_duration=300,
            expand=1,
            scrollable=True,
            tabs=[
                ft.Tab(
                    text="Connection",
                    icon=ft.Icons.WIFI,
                    content=await self._create_connection_tab(current_settings)
                ),
                ft.Tab(
                    text="Audio & VAD", 
                    icon=ft.Icons.MIC,
                    content=await self._create_audio_tab(current_settings)
                ),
                ft.Tab(text="Rooms (beta)", icon=ft.Icons.HOME,
                       content=await self._create_rooms_tab()),
                ft.Tab(
                    text="Wake Word",
                    icon=ft.Icons.RECORD_VOICE_OVER,
                    content=await self._create_wake_word_tab(current_settings)
                ),
                ft.Tab(
                    text="Media Players",
                    icon=ft.Icons.VOLUME_UP,
                    content=await self._create_media_players_tab(current_settings)
                ),
                ft.Tab(
                    text="Advanced",
                    icon=ft.Icons.SETTINGS_APPLICATIONS,
                    content=await self._create_advanced_tab(current_settings)
                ),
                ft.Tab(
                    text="Changelog",
                    icon=ft.Icons.HISTORY,
                    content=self._create_changelog_tab()
                ),
                ft.Tab(
                    text="About & Help",
                    icon=ft.Icons.INFO_OUTLINE,
                    content=await self._create_about_tab()
                )
            ]
        )
        
        # Action buttons
        button_row = ft.Row([
            ft.FilledTonalButton(
                "Test Connection", 
                icon=ft.Icons.WIFI_FIND,
                on_click=self._test_connection_async
            ),
            ft.FilledButton(
                "Save Settings",
                icon=ft.Icons.SAVE,
                on_click=self._save_settings_async
            )
        ], 
        alignment=ft.MainAxisAlignment.END,
        spacing=10
        )
        
        # Top version bar (always visible, above the tabs)
        self.update_status_text = ft.Text("Checking for updates…", size=12, color=ft.Colors.GREY_500)
        self.update_link_button = ft.OutlinedButton(
            "⬇️ Update",
            icon=ft.Icons.SYSTEM_UPDATE,
            visible=False,
            style=ft.ButtonStyle(color=ft.Colors.CYAN_400),
            on_click=lambda _: webbrowser.open(update_checker.LATEST_RELEASE_URL),
        )
        version_bar = ft.Container(
            content=ft.Row([
                ft.Row([
                    ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.GREY_500),
                    ft.Text(f"GLaSSIST v{__version__}", size=13, weight=ft.FontWeight.W_500,
                           color=ft.Colors.GREY_400),
                ], spacing=6),
                ft.Row([self.update_status_text, self.update_link_button],
                       spacing=12, alignment=ft.MainAxisAlignment.END),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            padding=ft.padding.symmetric(horizontal=30, vertical=8),
        )

        # Main layout with scroll - fixed version bar on top, fixed buttons at bottom
        main_container = ft.Column([
            version_bar,
            ft.Container(
                content=ft.Column([
                    title,
                    ft.Divider(height=2),
                    tabs,
                ],
                spacing=10,
                scroll=ft.ScrollMode.AUTO
                ),
                padding=ft.padding.only(left=30, right=30, top=10),
                expand=True
            ),
            ft.Container(
                content=ft.Column([
                    ft.Divider(height=2),
                    button_row
                ]),
                padding=ft.padding.only(left=30, right=30, bottom=30)
            )
        ], expand=True)
        
        self.page.overlay.append(self.timer_sound_picker)
        self.page.add(main_container)

        # Kick off the background update check now that the version bar exists
        self._start_update_check()
        self._start_changelog_load()
        
        # Auto-refresh wake word models after all UI is created
        try:
            await self._refresh_wake_word_models()
            logger.info("Wake word models refreshed on startup")
        except Exception as e:
            logger.debug(f"Could not refresh models on startup: {e}")
    
    async def _create_rooms_tab(self):
        from room_settings import RoomSettings
        self.room_settings = RoomSettings(self.page)
        def on_enabled(event):
            if self.room_settings.enabled.value:
                self.connection_mode_dropdown.value = 'esphome'
                self.wake_word_enabled.value = True
            self._on_esphome_audio_setting_changed(event)
        self.room_settings.enabled.on_change = on_enabled
        await self.room_settings.refresh_devices()
        return self.room_settings.content

    async def _create_connection_tab(self, current_settings):
        """Create connection settings tab"""
        # Connection mode selector
        self.connection_mode_dropdown = ft.Dropdown(
            label="Connection Mode",
            value=current_settings.get('CONNECTION_MODE', 'websocket'),
            options=[
                ft.dropdown.Option("websocket", "WebSocket — GLaSSIST connects to HA"),
                ft.dropdown.Option("esphome", "ESPHome Satellite — HA connects to GLaSSIST"),
            ],
            on_change=self._on_esphome_audio_setting_changed,
            expand=True,
        )

        # ESPHome fields
        self.device_name_field = ft.TextField(
            label="Device Name",
            value=current_settings.get('DEVICE_NAME', 'GLaSSIST'),
            prefix_icon=ft.Icons.DEVICES,
            helper_text="Name shown in Home Assistant device list",
            expand=True,
        )
        self.esphome_port_field = ft.TextField(
            label="ESPHome Port",
            value=current_settings.get('ESPHOME_PORT', '6053'),
            prefix_icon=ft.Icons.SETTINGS_ETHERNET,
            helper_text="TCP port HA connects to (default: 6053)",
            expand=True,
        )

        # Input fields
        self.host_field = ft.TextField(
            label="Home Assistant Server Address",
            value=current_settings['HA_HOST'],
            prefix_icon=ft.Icons.HOME,
            helper_text="e.g., homeassistant.local:8123 or 192.168.1.100:8123",
            expand=True
        )
        
        self.token_field = ft.TextField(
            label="Long-Lived Access Token",
            value=current_settings['HA_TOKEN'],
            password=True,
            can_reveal_password=True,
            prefix_icon=ft.Icons.KEY,
            helper_text="Generate in Home Assistant: Profile → Long-Lived Access Tokens",
            expand=True
        )
        
        # Status display
        self.connection_status = ft.Text(
            "Click 'Test Connection' to verify settings",
            size=14,
            color=ft.Colors.GREY_600
        )
        
        # Pipeline dropdown  
        pipeline_id = current_settings['HA_PIPELINE_ID']
        options = [ft.dropdown.Option(key="", text="(default)")]
        if pipeline_id:
            options.append(ft.dropdown.Option(key=pipeline_id, text=pipeline_id))
        self.pipeline_dropdown = ft.Dropdown(
            label="Assist Pipeline",
            helper_text="Test connection first to load available pipelines",
            options=options,
            value=pipeline_id,
            expand=True
        )
        
        return ft.Container(
            content=ft.Column([
                # Connection mode card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🔌 Connection Mode", size=18, weight=ft.FontWeight.BOLD),
                            ft.Text(
                                "WebSocket: GLaSSIST connects to HA (standard mode).\n"
                                "ESPHome Satellite: HA discovers GLaSSIST as a smart speaker device — enables timers, conversation mode.",
                                color=ft.Colors.GREY_700,
                                size=13,
                            ),
                            ft.Container(height=8),
                            self.connection_mode_dropdown,
                        ]),
                        padding=20,
                    ),
                    elevation=2,
                ),

                # WebSocket connection settings card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🔗 WebSocket Settings", size=18, weight=ft.FontWeight.BOLD),
                            self.host_field,
                            self.token_field,
                            ft.Container(height=10),
                            ft.Row([
                                ft.ElevatedButton(
                                    "Test Connection",
                                    icon=ft.Icons.WIFI_FIND,
                                    on_click=self._test_connection_async
                                ),
                                ft.Container(expand=True),
                                self.connection_status
                            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Pipeline selection card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎯 Pipeline Selection", size=18, weight=ft.FontWeight.BOLD),
                            ft.Text(
                                "Pipeline determines how the assistant processes your voice commands. "
                                "Different pipelines may use different STT/TTS engines or languages.",
                                color=ft.Colors.GREY_700,
                                size=13
                            ),
                            ft.Container(height=10),
                            ft.Row([
                                self.pipeline_dropdown,
                                ft.ElevatedButton(
                                    "Refresh",
                                    icon=ft.Icons.REFRESH,
                                    on_click=self._refresh_pipelines_async
                                )
                            ], spacing=10)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),

                # ESPHome satellite card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("📡 ESPHome Satellite Settings", size=18, weight=ft.FontWeight.BOLD),
                            ft.Text(
                                "Used only when Connection Mode is set to ESPHome Satellite. "
                                "Home Assistant will discover this device automatically via mDNS.",
                                color=ft.Colors.GREY_700,
                                size=13,
                            ),
                            ft.Container(height=10),
                            self.device_name_field,
                            self.esphome_port_field,
                        ]),
                        padding=20,
                    ),
                    elevation=2,
                ),
            ]),
            padding=10
        )

    async def _create_audio_tab(self, current_settings):
        """Create audio settings tab"""
        # Hotkey dropdown
        self.hotkey_dropdown = ft.Dropdown(
            label="Activation Hotkey",
            value=current_settings['HA_HOTKEY'],
            options=[
                ft.dropdown.Option("ctrl+shift+h"),
                ft.dropdown.Option("ctrl+shift+g"), 
                ft.dropdown.Option("ctrl+alt+h"),
                ft.dropdown.Option("alt+space"),
                ft.dropdown.Option("ctrl+shift+space"),
            ],
            expand=True
        )
        
        # Sound feedback switch
        self.sound_feedback_switch = ft.Switch(
            label="Play activation/deactivation sounds",
            value=current_settings['HA_SOUND_FEEDBACK'] == 'true',
            active_color=ft.Colors.GREEN_600
        )

        # Processing sound switch
        self.processing_sound_switch = ft.Switch(
            label="Play processing sound while waiting for response",
            value=current_settings['HA_PROCESSING_SOUND'] == 'true',
            active_color=ft.Colors.ORANGE_600,
            on_change=self._on_esphome_audio_setting_changed,
        )
        self.processing_sound_start_dropdown = ft.Dropdown(
            label="Processing sound starts",
            value="stt_end" if current_settings["HA_PROCESSING_SOUND_START"] == "stt_end" else "stt_vad_end",
            options=[
                ft.dropdown.Option("stt_vad_end", "When you stop speaking"),
                ft.dropdown.Option("stt_end", "After speech is recognized"),
            ],
            helper_text="ESPHome only. Enable the processing sound to choose when it starts.",
        )
        self.tts_streaming_switch = ft.Switch(
            label="Play streamed replies as they arrive (ESPHome)",
            tooltip="Requires a Home Assistant pipeline that streams speech.",
            value=current_settings["HA_TTS_STREAMING"],
            active_color=ft.Colors.PURPLE_400,
        )

        # Feedback sound file dropdowns
        def _sound_dropdown(label, current_file):
            files = self._list_sound_files()
            if current_file and current_file not in files:
                files.append(current_file)
            return ft.Dropdown(
                label=label,
                value=current_file,
                options=[ft.dropdown.Option(f) for f in files],
                expand=True,
            )

        self.activation_sound_dropdown = _sound_dropdown(
            "Activation sound", current_settings['HA_SOUND_ACTIVATION'])
        self.deactivation_sound_dropdown = _sound_dropdown(
            "Deactivation sound", current_settings['HA_SOUND_DEACTIVATION'])
        self.processing_sound_dropdown = _sound_dropdown(
            "Processing sound", current_settings['HA_SOUND_PROCESSING'])

        # Timer sound file picker
        self.timer_sound_field = ft.TextField(
            label="Timer sound file",
            value=current_settings.get('HA_TIMER_SOUND', ''),
            hint_text="Leave empty to use the default beep",
            expand=True,
            read_only=True,
        )

        def _pick_timer_sound_result(e: ft.FilePickerResultEvent):
            if e.files:
                self.timer_sound_field.value = e.files[0].path
                self.timer_sound_field.update()

        self.timer_sound_picker = ft.FilePicker(on_result=_pick_timer_sound_result)

        def _clear_timer_sound(e):
            self.timer_sound_field.value = ""
            self.timer_sound_field.update()

        # Continue conversation on question mark
        self.continue_on_question_switch = ft.Switch(
            label="Continue conversation when response ends with '?'",
            value=current_settings.get('HA_CONTINUE_ON_QUESTION', 'false') == 'true',
            active_color=ft.Colors.PURPLE_400,
        )

        # Conversation timeout slider (how long the next command keeps the previous context)
        self.conversation_timeout_slider = ft.Slider(
            min=0, max=600, divisions=40,
            value=current_settings['HA_CONVERSATION_TIMEOUT'],
            label="Timeout: {value}s",
            on_change=self._on_conversation_timeout_change,
            active_color=ft.Colors.PURPLE_400
        )
        self.conversation_timeout_value_text = ft.Text(
            self._format_conversation_timeout(current_settings['HA_CONVERSATION_TIMEOUT']), size=14)

        # VAD sensitivity slider
        self.vad_slider = ft.Slider(
            min=0, max=3, divisions=3,
            value=current_settings['HA_VAD_MODE'],
            label="VAD Mode: {value}",
            on_change=self._on_vad_change,
            active_color=ft.Colors.BLUE_600
        )
        
        self.vad_value_text = ft.Text(f"Current: {current_settings['HA_VAD_MODE']}", size=14)
        
        # Silence threshold slider  
        self.silence_slider = ft.Slider(
            min=0.3, max=3.0, divisions=27,
            value=current_settings['HA_SILENCE_THRESHOLD_SEC'],
            label="Silence: {value}s", 
            on_change=self._on_silence_change,
            active_color=ft.Colors.ORANGE_600
        )
        
        self.silence_value_text = ft.Text(f"Current: {current_settings['HA_SILENCE_THRESHOLD_SEC']:.1f}s", size=14)
        
        self.no_speech_slider = ft.Slider(
            min=0, max=15, divisions=15,
            value=max(0, min(15, current_settings['HA_NO_SPEECH_TIMEOUT'])),
            label="{value}s",
            on_change=self._on_no_speech_change,
            active_color=ft.Colors.ORANGE_600
        )
        self.no_speech_value_text = ft.Text(
            self._format_no_speech_timeout(current_settings['HA_NO_SPEECH_TIMEOUT']), size=14)
        self.noise_gate_switch = ft.Switch(
            label="Ignore sounds much quieter than your voice (ESPHome)",
            tooltip="Helps when a TV in the background keeps Home Assistant listening.",
            value=current_settings['HA_NOISE_GATE_ENABLED'],
            active_color=ft.Colors.ORANGE_600,
            on_change=self._on_esphome_audio_setting_changed,
        )
        self.noise_gate_slider = ft.Slider(
            min=4, max=20, divisions=16,
            value=max(4, min(20, current_settings['HA_NOISE_GATE_THRESHOLD_DB'])),
            label="{value} dB",
            on_change=self._on_noise_gate_change,
            active_color=ft.Colors.ORANGE_600
        )
        self.noise_gate_value_text = ft.Text(f"Current: {self.noise_gate_slider.value:.0f} dB", size=14)

        # Microphone dropdown
        self.microphone_dropdown = ft.Dropdown(
            label="Microphone Device",
            helper_text="Select specific microphone or use automatic detection",
            options=[ft.dropdown.Option("(automatic)", -1)],
            value=-1,
            expand=True
        )
        
        # Load microphones asynchronously
        await self._refresh_microphones_async()

        # Output device dropdown
        self.output_device_dropdown = ft.Dropdown(
            label="Output Device",
            helper_text="Select specific output device or use automatic selection",
            options=[ft.dropdown.Option("(automatic)", -1)],
            value=-1,
            expand=True
        )

        # Load output devices asynchronously
        await self._refresh_output_devices_async()
        
        
        # Auto-refresh pipelines if we have connection details
        host = self.host_field.value.strip()
        token = self.token_field.value.strip()
        if host and token:
            try:
                # Try to load pipelines in background
                asyncio.create_task(self._auto_load_pipelines(host, token))
            except Exception as e:
                logger.debug(f"Could not auto-load pipelines: {e}")
        
        return ft.Container(
            content=ft.Column([
                # Activation card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎤 Activation Settings", size=18, weight=ft.FontWeight.BOLD),
                            self.hotkey_dropdown,
                            ft.Container(height=10),
                            self.sound_feedback_switch,
                            self.processing_sound_switch,
                            self.processing_sound_start_dropdown,
                            self.tts_streaming_switch,
                            ft.Text(
                                "Sound files are loaded from the 'sound' folder — "
                                "drop your own files there and select them below",
                                color=ft.Colors.GREY_600, size=12
                            ),
                            ft.Container(height=8),
                            self.activation_sound_dropdown,
                            ft.Container(height=8),
                            self.deactivation_sound_dropdown,
                            ft.Container(height=8),
                            self.processing_sound_dropdown,
                            ft.Container(height=8),
                            ft.Row([
                                self.timer_sound_field,
                                ft.IconButton(
                                    icon=ft.Icons.FOLDER_OPEN,
                                    tooltip="Browse for timer sound file",
                                    on_click=lambda _: self.timer_sound_picker.pick_files(
                                        dialog_title="Select timer sound",
                                        allowed_extensions=["wav", "mp3", "flac", "ogg"],
                                    ),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.CLEAR,
                                    tooltip="Reset to default beep",
                                    on_click=_clear_timer_sound,
                                ),
                            ]),
                            ft.Text(
                                "Custom sound played when a timer finishes. Leave empty for the default beep.",
                                color=ft.Colors.GREY_600, size=12
                            ),
                            ft.Divider(),
                            self.continue_on_question_switch,
                            ft.Text(
                                "Works in both WebSocket and ESPHome mode. Workaround for integrations that don't "
                                "send continue_conversation=1 (e.g. Claude/Anthropic).",
                                color=ft.Colors.GREY_600, size=12
                            ),
                            ft.Container(height=15),
                            ft.Text("Conversation memory timeout:", size=14, weight=ft.FontWeight.W_500),
                            self.conversation_timeout_slider,
                            self.conversation_timeout_value_text,
                            ft.Text(
                                "How long a new command keeps the previous conversation's context "
                                "(so follow-ups like 'turn it off again' work). 0 = off, each command starts fresh. "
                                "Only useful with an LLM conversation agent.",
                                color=ft.Colors.GREY_600, size=12
                            ),
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),

                # Voice detection card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🔊 Voice Activity Detection (VAD)", size=18, weight=ft.FontWeight.BOLD),
                            ft.Container(height=10),
                            ft.Text("Voice detection sensitivity:", size=14, weight=ft.FontWeight.W_500),
                            self.vad_slider,
                            self.vad_value_text,
                            ft.Text("0 = least sensitive (quiet environments), 3 = most sensitive (noisy environments)", 
                                   size=12, color=ft.Colors.GREY_600),
                            ft.Container(height=15),
                            ft.Text("Silence threshold (recording end delay):", size=14, weight=ft.FontWeight.W_500),
                            self.silence_slider,
                            self.silence_value_text,
                            ft.Text("How long to wait for silence before ending recording",
                                   size=12, color=ft.Colors.GREY_600),
                            ft.Container(height=15),
                            ft.Text("Stop listening if nobody speaks (ESPHome):", size=14, weight=ft.FontWeight.W_500),
                            self.no_speech_slider,
                            self.no_speech_value_text,
                            ft.Container(height=15),
                            self.noise_gate_switch,
                            self.noise_gate_slider,
                            self.noise_gate_value_text,
                            ft.Text("How much quieter than your voice a sound must be to be ignored",
                                   size=12, color=ft.Colors.GREY_600)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Microphone card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎙️ Microphone Selection", size=18, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                self.microphone_dropdown,
                                ft.ElevatedButton(
                                    "Refresh",
                                    icon=ft.Icons.REFRESH,
                                    on_click=lambda _: asyncio.create_task(self._refresh_microphones_async())
                                )
                            ], spacing=10),
                            ft.Text(
                                "Select 'automatic' to use system default microphone",
                                size=12, color=ft.Colors.GREY_600
                            )
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),

                # Output device card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("Audio Output Selection", size=18, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                self.output_device_dropdown,
                                ft.ElevatedButton(
                                    "Refresh",
                                    icon=ft.Icons.REFRESH,
                                    on_click=lambda _: asyncio.create_task(self._refresh_output_devices_async())
                                )
                            ], spacing=10),
                            ft.Text(
                                "Select 'automatic' to use system default output device",
                                size=12, color=ft.Colors.GREY_600
                            )
                        ]),
                        padding=20
                    ),
                    elevation=2
                )
            ]),
            padding=10
        )
    
    async def _create_wake_word_tab(self, current_settings):
        """Create wake word settings tab"""
        # Wake word enable switch
        self.wake_word_enabled = ft.Switch(
            label="Enable wake word detection",
            value=current_settings['HA_WAKE_WORD_ENABLED'] == 'true',
            on_change=self._on_wake_word_toggle,
            active_color=ft.Colors.GREEN_600
        )
        self.wake_word_interrupt_switch = ft.Switch(
            label="Let the wake word interrupt replies (ESPHome)",
            tooltip="Works best with a microphone that cancels speaker echo.",
            value=current_settings["HA_WAKE_WORD_INTERRUPT"],
            active_color=ft.Colors.GREEN_600,
        )
        self.mic_on_demand_switch = ft.Switch(
            label="Open the microphone only during conversations",
            tooltip="Only with wake word detection off. The microphone takes a moment to open after activation.",
            value=current_settings["HA_MIC_ON_DEMAND"],
            active_color=ft.Colors.GREEN_600,
        )

        # Check openWakeWord status
        try:
            import openwakeword
            status_text = "✅ openWakeWord installed and ready"
            status_color = ft.Colors.GREEN_600
        except ImportError:
            status_text = "❌ openWakeWord not installed - run: pip install openwakeword"
            status_color = ft.Colors.RED_600
        
        # Models management
        self.available_models_dropdown = ft.Dropdown(
            label="Available Models",
            options=[
                ft.dropdown.Option("alexa"),
                ft.dropdown.Option("hey_jarvis"),
                ft.dropdown.Option("hey_mycroft"),
                ft.dropdown.Option("timers"),
                ft.dropdown.Option("weather"),
            ],
            value="alexa",
            expand=True
        )
        
        # Selected models list
        self.selected_models_column = ft.Column(spacing=5, scroll=ft.ScrollMode.AUTO, height=200)
        
        # Threshold sliders
        self.wake_threshold_slider = ft.Slider(
            min=0.1, max=1.0, divisions=90,
            value=current_settings['HA_WAKE_WORD_THRESHOLD'],
            label="Detection: {value}",
            on_change=self._on_wake_threshold_change,
            active_color=ft.Colors.PURPLE_600
        )
        
        self.wake_threshold_text = ft.Text(f"Current: {current_settings['HA_WAKE_WORD_THRESHOLD']:.2f}", size=14)
        
        self.vad_threshold_slider = ft.Slider(
            min=0.0, max=1.0, divisions=100,
            value=current_settings['HA_WAKE_WORD_VAD_THRESHOLD'],
            label="VAD: {value}",
            on_change=self._on_wake_vad_change,
            active_color=ft.Colors.CYAN_600
        )
        
        self.vad_threshold_text = ft.Text(f"Current: {current_settings['HA_WAKE_WORD_VAD_THRESHOLD']:.2f}", size=14)
        
        # Noise suppression
        self.noise_suppression_switch = ft.Switch(
            label="Enable noise suppression",
            value=current_settings['HA_WAKE_WORD_NOISE_SUPPRESSION'] == 'true',
            active_color=ft.Colors.INDIGO_600
        )

        # Keep a short clip of every detection, to teach the model what fools it (reduces false triggers)
        self.save_detections_switch = ft.Switch(
            label="Save a 3-second audio clip of every detection",
            tooltip="Kept only on this computer (Model Management → Open Detection Clips Folder). "
                    "Restart GLaSSIST to apply.",
            value=current_settings['HA_WAKE_WORD_SAVE_DETECTIONS'],
            active_color=ft.Colors.ORANGE_700
        )

        # Populate selected models
        await self._populate_wake_word_models(current_settings['HA_WAKE_WORD_MODELS'])
        
        # Enable/disable controls based on initial state
        await self._toggle_wake_word_controls()
        
        return ft.Container(
            content=ft.Column([
                # Activation card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎤 Wake Word Activation", size=18, weight=ft.FontWeight.BOLD),
                            self.wake_word_enabled,
                            self.wake_word_interrupt_switch,
                            self.mic_on_demand_switch,
                            ft.Text(
                                "Allows voice activation using words like 'Alexa', 'Hey Jarvis', etc.",
                                color=ft.Colors.GREY_600, size=12
                            ),
                            ft.Container(height=10),
                            ft.Text(status_text, size=14, color=status_color, weight=ft.FontWeight.BOLD)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Model configuration card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("📋 Model Configuration", size=18, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                self.available_models_dropdown,
                                ft.ElevatedButton(
                                    "Add Model",
                                    icon=ft.Icons.ADD,
                                    on_click=self._add_wake_word_model
                                )
                            ], spacing=10),
                            ft.Container(height=10),
                            ft.Text("Selected Models:", size=14, weight=ft.FontWeight.W_500),
                            ft.Container(
                                content=self.selected_models_column,
                                border=ft.border.all(1, ft.Colors.GREY_300),
                                border_radius=8,
                                padding=10
                            )
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Detection settings card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎯 Detection Settings", size=18, weight=ft.FontWeight.BOLD),
                            ft.Container(height=10),
                            ft.Text("Detection threshold:", size=14, weight=ft.FontWeight.W_500),
                            self.wake_threshold_slider,
                            self.wake_threshold_text,
                            ft.Text("Higher = less sensitive (fewer false positives, but may miss quiet words)",
                                   size=12, color=ft.Colors.GREY_600),
                            ft.Container(height=15),
                            ft.Text("Voice activity threshold:", size=14, weight=ft.FontWeight.W_500),
                            self.vad_threshold_slider,
                            self.vad_threshold_text,
                            ft.Text("Helps reduce false activations from non-speech sounds (0.0 = disabled)",
                                   size=12, color=ft.Colors.GREY_600),
                            ft.Container(height=15),
                            self.noise_suppression_switch,
                            self.save_detections_switch,
                            ft.Text("When it is on, every detection keeps ~3 seconds of the audio that triggered it "
                                    "(only on this computer, off by default). Delete the clips where you really said "
                                    "the word; the rest are the sounds that fool the model, useful to retrain it.",
                                    size=12, color=ft.Colors.GREY_600)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Management card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("📦 Model Management", size=18, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                ft.ElevatedButton(
                                    "Open Models Folder",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    on_click=self._open_models_folder
                                ),
                                ft.ElevatedButton(
                                    "Open Detection Clips Folder",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    on_click=self._open_detections_folder
                                )
                            ], spacing=10, wrap=True),
                            ft.Container(height=10),
                            ft.Text(
                                "💡 Tips: Start with 'alexa' model - it's most reliable. "
                                "Higher thresholds = fewer false activations. "
                                "Test different settings for your environment.",
                                size=12, color=ft.Colors.BLUE_700,
                                text_align=ft.TextAlign.LEFT
                            )
                        ]),
                        padding=20
                    ),
                    elevation=2
                )
            ]),
            padding=10
        )
    
    async def _create_media_players_tab(self, current_settings):
        """Create media players volume management tab"""
        # Media player entities selection
        self.media_player_entities_field = ft.TextField(
            label="Media Player Entities (comma-separated)",
            value=current_settings['HA_MEDIA_PLAYER_ENTITIES'],
            helper_text="e.g., media_player.living_room,media_player.bedroom",
            prefix_icon=ft.Icons.SPEAKER,
            expand=True,
            multiline=True,
            min_lines=2,
            max_lines=4
        )
        
        # Available media players list
        self.available_players_column = ft.Column(spacing=5, scroll=ft.ScrollMode.AUTO, height=350)
        
        # Target volume slider
        self.target_volume_slider = ft.Slider(
            min=0.0, max=1.0, divisions=100,
            value=current_settings['HA_MEDIA_PLAYER_TARGET_VOLUME'],
            label="Volume: {value}%",
            on_change=self._on_target_volume_change,
            active_color=ft.Colors.GREEN_600
        )
        
        self.target_volume_text = ft.Text(f"Target: {int(current_settings['HA_MEDIA_PLAYER_TARGET_VOLUME'] * 100)}%", size=14)
        
        # Load available media players if we have connection
        await self._refresh_media_players_async()
        
        return ft.Container(
            content=ft.Column([
                # Configuration card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🔊 Volume Management Configuration", size=18, weight=ft.FontWeight.BOLD),
                            ft.Text(
                                "GLaSSIST can automatically adjust media player volumes during voice interactions. "
                                "Select media players below or enter entity IDs manually.",
                                color=ft.Colors.GREY_700,
                                size=13
                            ),
                            ft.Text(
                                "ESPHome mode: requires the Home Assistant address and access token "
                                "(Connection tab → WebSocket Settings).",
                                color=ft.Colors.ORANGE_400,
                                size=13
                            ),
                            ft.Container(height=10),
                            ft.Text("Target volume during voice interaction:", size=14, weight=ft.FontWeight.W_500),
                            self.target_volume_slider,
                            self.target_volume_text,
                            ft.Text("Volume will be temporarily set to this level, then restored after interaction",
                                   size=12, color=ft.Colors.GREY_600)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Manual entry card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("📝 Manual Entity Configuration", size=18, weight=ft.FontWeight.BOLD),
                            self.media_player_entities_field,
                            ft.Text("Enter entity IDs separated by commas. Use the list below to find available entities.",
                                   size=12, color=ft.Colors.GREY_600)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Available players card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎵 Available Media Players", size=18, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                ft.ElevatedButton(
                                    "Refresh List",
                                    icon=ft.Icons.REFRESH,
                                    on_click=lambda _: asyncio.create_task(self._refresh_media_players_async())
                                ),
                                ft.ElevatedButton(
                                    "Add All",
                                    icon=ft.Icons.ADD_CIRCLE,
                                    on_click=self._add_all_media_players
                                ),
                                ft.ElevatedButton(
                                    "Clear All",
                                    icon=ft.Icons.CLEAR,
                                    on_click=self._clear_media_players
                                )
                            ], spacing=10),
                            ft.Container(height=10),
                            ft.Text("Click entities to add them to your configuration:", size=14, weight=ft.FontWeight.W_500),
                            ft.Container(
                                content=self.available_players_column,
                                border=ft.border.all(1, ft.Colors.GREY_300),
                                border_radius=8,
                                padding=10
                            )
                        ]),
                        padding=20
                    ),
                    elevation=2
                )
            ]),
            padding=10
        )
    
    async def _create_advanced_tab(self, current_settings):
        """Create advanced settings tab"""
        # Interface settings
        self.animation_output_dropdown = ft.Dropdown(
            label="Animation output",
            value=current_settings['ANIMATION_OUTPUT'],
            options=[ft.dropdown.Option(key=key, text=label)
                     for key, (label, _, _) in utils.ANIMATION_OUTPUTS.items()],
        )

        self.animation_theme_dropdown = ft.Dropdown(
            label="Animation theme",
            value=current_settings['HA_ANIMATION_THEME'],
            options=[ft.dropdown.Option(key=key, text=label)
                     for key, label in utils.ANIMATION_THEMES.items()],
        )
        self.animation_size_value = ft.Text(
            f"{current_settings['HA_ANIMATION_SIZE']}%", width=48, text_align=ft.TextAlign.RIGHT,
        )

        def show_animation_size(event):
            self.animation_size_value.value = f"{round(event.control.value)}%"
            self.animation_size_value.update()

        self.animation_size_slider = ft.Slider(
            min=utils.ANIMATION_SIZE_MIN,
            max=utils.ANIMATION_SIZE_MAX,
            divisions=(utils.ANIMATION_SIZE_MAX - utils.ANIMATION_SIZE_MIN) // 5,
            value=current_settings['HA_ANIMATION_SIZE'],
            label="{value}%",
            on_change=show_animation_size,
            expand=True,
        )
        self.animation_preview_button = ft.OutlinedButton(
            "Show animation",
            icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
            on_click=self._show_animation_preview,
        )
        
        self.response_text_switch = ft.Switch(
            label="Show response text on screen",
            value=current_settings['HA_RESPONSE_TEXT_ENABLED'] == 'true', 
            active_color=ft.Colors.BLUE_600
        )
        
        # Interface language
        self.language_dropdown = ft.Dropdown(
            label="Language",
            value=current_settings['HA_LANGUAGE'],
            options=[ft.dropdown.Option(key=code, text=name) for code, name in i18n.LANGUAGES.items()],
            expand=True
        )

        # Debug mode
        self.debug_switch = ft.Switch(
            label="Debug mode (detailed logs)",
            value=current_settings['DEBUG'] == 'true',
            tooltip="Save logs to glasssist.log: 2 MB per file, up to 3 backups. Restart to apply.",
            active_color=ft.Colors.ORANGE_600
        )
        
        # Audio settings
        self.sample_rate_dropdown = ft.Dropdown(
            label="Sample Rate (Hz)",
            value=current_settings['HA_SAMPLE_RATE'],
            options=[
                ft.dropdown.Option("8000"),
                ft.dropdown.Option("16000"),
            ],
            expand=True
        )

        self.output_sample_rate_dropdown = ft.Dropdown(
            label="Output Sample Rate (Hz)",
            value=current_settings['HA_OUTPUT_SAMPLE_RATE'],
            options=[
                ft.dropdown.Option(text="(automatic)", key="-1"),
                ft.dropdown.Option("24000"),
                ft.dropdown.Option("44100"),
                ft.dropdown.Option("48000"),
            ],
            expand=True
        )
        
        self.frame_duration_dropdown = ft.Dropdown(
            label="VAD Frame Duration (ms)",
            value=current_settings['HA_FRAME_DURATION_MS'],
            options=[
                ft.dropdown.Option("10"),
                ft.dropdown.Option("20"),
                ft.dropdown.Option("30"),
            ],
            expand=True
        )
        
        # Network settings
        self.animation_port_field = ft.TextField(
            label="Animation Server Port",
            value=current_settings['ANIMATION_PORT'],
            helper_text="Port for WebSocket animation server (1024-65535)",
            prefix_icon=ft.Icons.ROUTER
        )
        
        return ft.Container(
            content=ft.Column([
                # Interface card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🎨 Interface & Performance", size=18, weight=ft.FontWeight.BOLD),
                            self.language_dropdown,
                            ft.Container(height=10),
                            self.animation_output_dropdown,
                            self.animation_theme_dropdown,
                            ft.Text("Animation size"),
                            ft.Row([self.animation_size_slider, self.animation_size_value]),
                            ft.Text("100% is the standard size for the selected theme.",
                                    color=ft.Colors.GREY_600, size=12),
                            self.animation_preview_button,
                            ft.Container(height=10),
                            self.response_text_switch,
                            ft.Text("Display assistant responses as animated text overlay.",
                                   color=ft.Colors.GREY_600, size=12)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Debug card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🐛 Debugging", size=18, weight=ft.FontWeight.BOLD),
                            self.debug_switch,
                            ft.Text("Enables detailed logging to help diagnose issues",
                                   color=ft.Colors.GREY_600, size=12)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Advanced audio card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🔧 Advanced Audio Settings", size=18, weight=ft.FontWeight.BOLD),
                            ft.Text("⚠️ Only change these if you know what you're doing!",
                                   color=ft.Colors.ORANGE_600, size=14, weight=ft.FontWeight.BOLD),
                            ft.Row([
                                self.sample_rate_dropdown,
                                self.output_sample_rate_dropdown,
                                self.frame_duration_dropdown
                            ], spacing=20),
                            ft.Text("Output sample rate affects playback only (TTS and feedback sounds).",
                                   color=ft.Colors.GREY_600, size=12),
                            ft.Text("Default: 16000 Hz, 30ms frame duration works best for most setups",
                                   color=ft.Colors.GREY_600, size=12)
                        ]),
                        padding=20
                    ),
                    elevation=2
                ),
                
                # Network card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🌐 Network Settings", size=18, weight=ft.FontWeight.BOLD),
                            self.animation_port_field,
                            ft.Text("WebSocket port for browser-based animations. Change if port conflicts occur.",
                                   color=ft.Colors.GREY_600, size=12)
                        ]),
                        padding=20
                    ),
                    elevation=2
                )
            ]),
            padding=10
        )
    
    async def _create_about_tab(self):
        """Create about & help tab"""
        return ft.Container(
            content=ft.Column([
                ft.Container(height=20),

                # Creator card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("👨‍💻 Created by", size=18, weight=ft.FontWeight.BOLD,
                                   text_align=ft.TextAlign.CENTER),
                            ft.Text("Patryk Smoliński", size=24, weight=ft.FontWeight.BOLD,
                                   text_align=ft.TextAlign.CENTER, color=ft.Colors.BLUE_600),
                            ft.Container(height=15),
                            ft.ElevatedButton(
                                "🔗 Visit GitHub Profile",
                                icon=ft.Icons.OPEN_IN_NEW,
                                on_click=lambda _: webbrowser.open("https://github.com/SmolinskiP")
                            )
                        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                        padding=30
                    ),
                    elevation=2
                ),

                # Help card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("🛟 Help & Feedback", size=18, weight=ft.FontWeight.BOLD,
                                   text_align=ft.TextAlign.CENTER),
                            ft.Text("Something not working or have an idea? Open an issue on GitHub or write to me.",
                                   size=16, text_align=ft.TextAlign.CENTER, color=ft.Colors.GREY_700),
                            ft.Container(height=15),
                            ft.Row([
                                ft.ElevatedButton(
                                    "🐞 Report an issue",
                                    icon=ft.Icons.BUG_REPORT,
                                    on_click=lambda _: webbrowser.open("https://github.com/SmolinskiP/GLaSSIST/issues")
                                ),
                                ft.ElevatedButton(
                                    "smolinski.patryk@mensa.org.pl",
                                    icon=ft.Icons.EMAIL,
                                    on_click=lambda _: webbrowser.open("mailto:smolinski.patryk@mensa.org.pl?subject=GLaSSIST")
                                ),
                            ], alignment=ft.MainAxisAlignment.CENTER, wrap=True),
                        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                        padding=30
                    ),
                    elevation=2
                ),

                # Support card
                ft.Card(
                    content=ft.Container(
                        content=ft.Column([
                            ft.Text("☕ Support the Project", size=18, weight=ft.FontWeight.BOLD,
                                   text_align=ft.TextAlign.CENTER),
                            ft.Text("Like my work? Buy me a coffee!", size=16,
                                   text_align=ft.TextAlign.CENTER, color=ft.Colors.GREY_700),
                            ft.Container(height=15),
                            ft.ElevatedButton(
                                "☕ Buy me a coffee",
                                icon=ft.Icons.FAVORITE,
                                style=ft.ButtonStyle(bgcolor=ft.Colors.ORANGE_600),
                                on_click=lambda _: webbrowser.open("https://buymeacoffee.com/smolinskip")
                            )
                        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                        padding=30
                    ),
                    elevation=2
                ),
            ], 
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=20,
            scroll=ft.ScrollMode.AUTO),
            padding=20
        )
    
    def _create_changelog_tab(self):
        """Create changelog tab; release notes are loaded from GitHub in the background"""
        self.changelog_column = ft.Column(
            [ft.Text("Loading changes from GitHub…", color=ft.Colors.GREY_500)],
            spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
        return ft.Container(content=self.changelog_column, padding=20)

    def _start_changelog_load(self):
        """Fetch release notes from GitHub without blocking the settings window."""
        if not utils.get_env_bool("HA_UPDATE_CHECK", True):
            self.changelog_column.controls = [
                ft.Text("Update check is disabled (HA_UPDATE_CHECK=false).", color=ft.Colors.GREY_500),
                ft.TextButton(
                    "View all releases on GitHub", icon=ft.Icons.OPEN_IN_NEW,
                    on_click=lambda _: webbrowser.open(update_checker.RELEASES_URL)),
            ]
            self.page.update()
            return

        def worker():
            releases = update_checker.get_releases()
            controls = []
            if releases:
                for release in releases:
                    current = release['tag'].lstrip('v') == __version__
                    controls += [
                        ft.Text(release['name'], size=18, weight=ft.FontWeight.BOLD),
                        ft.Text(f"{release['date']}{i18n.t(' · installed version') if current else ''}",
                                size=12, color=ft.Colors.CYAN_400 if current else ft.Colors.GREY_500),
                        ft.Markdown(release['notes'], selectable=True,
                                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                                    on_tap_link=lambda e: webbrowser.open(e.data)),
                        ft.Divider(),
                    ]
            else:
                controls.append(ft.Text("Could not load the changelog from GitHub.", color=ft.Colors.GREY_500))
            controls.append(ft.TextButton(
                "View all releases on GitHub", icon=ft.Icons.OPEN_IN_NEW,
                on_click=lambda _: webbrowser.open(update_checker.RELEASES_URL)))
            self.changelog_column.controls = controls
            try:
                self.page.update()
            except Exception:
                pass  # Page may be closed; ignore

        threading.Thread(target=worker, daemon=True).start()

    def _start_update_check(self):
        """Run the GitHub update check in the background and update the top version bar."""
        if not utils.get_env_bool("HA_UPDATE_CHECK", True):
            self.update_status_text.value = "Update check disabled"
            self.page.update()
            return

        def worker():
            try:
                latest = update_checker.check_for_update()
            except Exception as e:
                logger.info(f"Update check failed: {e}")
                latest = None

            if latest:
                self.update_status_text.value = "Update available"
                self.update_status_text.color = ft.Colors.CYAN_400
                self.update_link_button.text = i18n.t(f"⬇️ Update to {latest}")
                self.update_link_button.visible = True
            else:
                self.update_status_text.value = "✓ Latest version"
                self.update_status_text.color = ft.Colors.GREY_500
                self.update_link_button.visible = False

            try:
                self.page.update()
            except Exception:
                pass  # Page may be closed; ignore

        threading.Thread(target=worker, daemon=True).start()

    # Event handlers
    def _on_vad_change(self, e):
        self.vad_value_text.value = f"Current: {int(e.control.value)}"
        self.page.update()
    
    def _on_silence_change(self, e):
        self.silence_value_text.value = f"Current: {e.control.value:.1f}s"
        self.page.update()

    def _format_no_speech_timeout(self, value):
        return f"Current: {value:.0f}s" if value > 0 else "Current: Off (Home Assistant decides)"

    def _on_no_speech_change(self, e):
        self.no_speech_value_text.value = self._format_no_speech_timeout(e.control.value)
        self.page.update()

    def _on_noise_gate_change(self, e):
        self.noise_gate_value_text.value = f"Current: {e.control.value:.0f} dB"
        self.page.update()

    def _format_conversation_timeout(self, value):
        value = int(value)
        if value <= 0:
            return "Current: Off (each command starts fresh)"
        return f"Current: {value}s"

    def _on_conversation_timeout_change(self, e):
        self.conversation_timeout_value_text.value = self._format_conversation_timeout(e.control.value)
        self.page.update()

    def _on_wake_threshold_change(self, e):
        self.wake_threshold_text.value = f"Current: {e.control.value:.2f}"
        self.page.update()
    
    def _on_wake_vad_change(self, e):
        self.vad_threshold_text.value = f"Current: {e.control.value:.2f}"
        self.page.update()
    
    def _on_target_volume_change(self, e):
        volume_percent = int(e.control.value * 100)
        self.target_volume_text.value = f"Target: {volume_percent}%"
        self.page.update()
    
    async def _on_wake_word_toggle(self, e):
        await self._toggle_wake_word_controls()

    def _on_esphome_audio_setting_changed(self, e):
        self._sync_esphome_controls()
        self.page.update()

    def _sync_esphome_controls(self):
        esphome = self.connection_mode_dropdown.value == "esphome"
        self.processing_sound_start_dropdown.disabled = not (esphome and self.processing_sound_switch.value)
        self.tts_streaming_switch.disabled = not esphome
        self.no_speech_slider.disabled = not esphome
        self.noise_gate_switch.disabled = not esphome
        self.noise_gate_slider.disabled = not (esphome and self.noise_gate_switch.value)
        self.wake_word_interrupt_switch.disabled = not (esphome and self.wake_word_enabled.value)
        
    async def _toggle_wake_word_controls(self):
        """Enable/disable wake word controls based on main switch"""
        enabled = self.wake_word_enabled.value
        
        # List of controls to toggle
        controls = [
            self.available_models_dropdown,
            self.wake_threshold_slider,
            self.vad_threshold_slider,
            self.noise_suppression_switch,
            self.save_detections_switch
        ]
        
        for control in controls:
            control.disabled = not enabled
        self.mic_on_demand_switch.disabled = enabled

        # Also disable the selected models
        for control in self.selected_models_column.controls:
            if hasattr(control, 'trailing') and hasattr(control.trailing, 'disabled'):
                control.trailing.disabled = not enabled

        self._sync_esphome_controls()
        self.page.update()
    
    # Async operations
    async def _test_connection_async(self, e):
        """Test connection to Home Assistant"""
        self.connection_status.value = "Testing connection..."
        self.connection_status.color = ft.Colors.ORANGE_600
        self.page.update()
        
        try:
            host = self.host_field.value.strip()
            token = self.token_field.value.strip()
            
            if not host or not token:
                self.connection_status.value = "❌ Please enter both host and token"
                self.connection_status.color = ft.Colors.RED_600
                self.page.update()
                return
            
            # Test connection in thread to avoid blocking UI
            def test_connection():
                try:
                    test_client = HomeAssistantClient()
                    test_client.host = host
                    test_client.token = token
                    
                    # Run in new event loop
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    
                    try:
                        success, message = loop.run_until_complete(test_client.test_connection())
                        
                        if success:
                            # Try to get pipelines
                            try:
                                pipelines = test_client.get_available_pipelines()
                                return True, message, pipelines
                            except Exception:
                                return True, message, []
                        else:
                            return False, message, []
                    finally:
                        loop.close()
                        
                except Exception as ex:
                    return False, str(ex), []
            
            success, message, pipelines = await self._run_worker(test_connection, 30)
            
            if success:
                self.connection_status.value = f"✅ {message}"
                self.connection_status.color = ft.Colors.GREEN_600
                
                if self.animation_server:
                    self.animation_server.show_success("Connection successful", duration=3.0)
                
                # Update pipelines
                if pipelines:
                    self.pipelines_data = pipelines
                    await self._update_pipeline_dropdown()
                    
            else:
                self.connection_status.value = f"❌ {message}"
                self.connection_status.color = ft.Colors.RED_600
                
                if self.animation_server:
                    self.animation_server.show_error(f"Connection failed", duration=5.0)
                
        except asyncio.TimeoutError:
            self.connection_status.value = "❌ Connection timeout (30s)"
            self.connection_status.color = ft.Colors.RED_600
        except Exception as ex:
            self.connection_status.value = f"❌ Error: {str(ex)}"
            self.connection_status.color = ft.Colors.RED_600
            logger.error(f"Connection test failed: {ex}")
        
        self.page.update()
    
    async def _refresh_pipelines_async(self, e):
        """Refresh pipelines list"""
        # First test connection to get fresh pipeline data
        await self._test_connection_async(e)
    
    async def _update_pipeline_dropdown(self):
        """Update pipeline dropdown with fresh data"""
        options = [ft.dropdown.Option(text="(default)", key="")]
        
        for pipeline in self.pipelines_data:
            name = pipeline.get("name", "Unnamed")
            pipeline_id = pipeline.get("id", "")
            is_preferred = pipeline.get("is_preferred", False)
            
            star = " ⭐" if is_preferred else ""
            display_name = f"{name}{star}"
            
            options.append(ft.dropdown.Option(text=display_name, key=pipeline_id))
        
        self.pipeline_dropdown.options = options
        
        # Set current value if it exists
        current_pipeline_id = self.pipeline_dropdown.value
        if current_pipeline_id:
            # Find matching option
            for option in options:
                if option.key == current_pipeline_id:
                    self.pipeline_dropdown.value = current_pipeline_id
                    break
            else:
                # Current pipeline not found, add it
                self.pipeline_dropdown.options.append(
                    ft.dropdown.Option(key=current_pipeline_id, text=f"⚠️ Unknown: {current_pipeline_id}")
                )
                self.pipeline_dropdown.value = current_pipeline_id
        
        self.page.update()
        logger.info(f"Updated pipeline list: {len(self.pipelines_data)} available")
    
    async def _refresh_microphones_async(self):
        """Refresh microphone list"""
        try:
            def get_mics():
                temp_audio = AudioManager()
                temp_audio.init_audio(open_stream=False)
                mics = temp_audio.get_available_microphones()
                temp_audio.close_audio()
                return mics
            
            microphones = await self._run_worker(get_mics, 10)
            
            options = [ft.dropdown.Option(text="(automatic)", key=-1)]
            self.mic_mapping = {"(automatic)": -1}
            
            for mic in microphones:
                # Handle special characters in microphone names
                try:
                    mic_name = utils.normalize_audio_device_name(mic['name'])
                    
                    if not mic_name or len(mic_name) == 0:
                        mic_name = f"Microphone {mic['index']}"
                        
                except Exception as e:
                    logger.debug(f"Error processing mic name: {e}")
                    mic_name = f"Microphone {mic['index']}"
                
                display_name = f"{mic_name} (ID: {mic['index']})"
                options.append(ft.dropdown.Option(text=display_name, key=mic['index']))
                self.mic_mapping[display_name] = mic['index']
            
            self.microphone_dropdown.options = options
            
            # Set current selection
            current_mic_index = utils.get_env("HA_MICROPHONE_INDEX", -1, int)
            if current_mic_index == -1:
                self.microphone_dropdown.value = -1
            else:
                # Find matching microphone
                found = False
                for option in options:
                    if option.key == current_mic_index:
                        self.microphone_dropdown.value = current_mic_index
                        found = True
                        break
                
                if not found:
                    # Add unknown microphone
                    options.append(ft.dropdown.Option(f"⚠️ Unknown: {current_mic_index}", current_mic_index))
                    self.microphone_dropdown.value = current_mic_index
            
            self.page.update()
            logger.info(f"Loaded {len(microphones)} microphones")
            
        except Exception as e:
            logger.error(f"Failed to refresh microphones: {e}")
            self.microphone_dropdown.options = [ft.dropdown.Option("(automatic)", -1), 
                                               ft.dropdown.Option("Error loading microphones", -2)]
            self.microphone_dropdown.value = -1
            self.page.update()
    
    async def _refresh_output_devices_async(self):
        """Refresh output device list"""
        try:
            output_devices = await self._run_worker(utils.get_available_output_devices, 10)
            
            options = [ft.dropdown.Option(text="(automatic)", key=-1)]
            self.output_device_mapping = {"(automatic)": -1}
            
            for device in output_devices:
                try:
                    device_name = utils.normalize_audio_device_name(device['name'])
                    if not device_name:
                        device_name = f"Output {device['index']}"
                except Exception as e:
                    logger.debug(f"Error processing output device name: {e}")
                    device_name = f"Output {device['index']}"
                
                display_name = f"{device_name} (ID: {device['index']})"
                options.append(ft.dropdown.Option(text=display_name, key=device['index']))
                self.output_device_mapping[display_name] = device['index']
            
            self.output_device_dropdown.options = options
            
            current_output_index = utils.get_env("HA_OUTPUT_DEVICE_INDEX", -1, int)
            if current_output_index == -1:
                self.output_device_dropdown.value = -1
            else:
                found = False
                for option in options:
                    if option.key == current_output_index:
                        self.output_device_dropdown.value = current_output_index
                        found = True
                        break
                
                if not found:
                    options.append(
                        ft.dropdown.Option(f"⚠️ Unknown: {current_output_index}", current_output_index)
                    )
                    self.output_device_dropdown.value = current_output_index
            
            self.page.update()
            logger.info(f"Loaded {len(output_devices)} output devices")
            
        except Exception as e:
            logger.error(f"Failed to refresh output devices: {e}")
            self.output_device_dropdown.options = [
                ft.dropdown.Option("(automatic)", -1),
                ft.dropdown.Option("Error loading output devices", -2)
            ]
            self.output_device_dropdown.value = -1
            self.page.update()

    async def _populate_wake_word_models(self, models_string):
        """Populate selected wake word models"""
        if isinstance(models_string, str):
            models = [m.strip() for m in models_string.split(',') if m.strip()]
        else:
            models = models_string if models_string else []
        
        self.selected_models_column.controls.clear()
        
        for model in models:
            model_tile = ft.Container(
                content=ft.Row([
                    ft.Icon(ft.Icons.MIC, size=20, color=ft.Colors.BLUE_600),
                    ft.Text(model, expand=True, size=14, color=ft.Colors.BLACK),
                    ft.IconButton(
                        ft.Icons.DELETE,
                        icon_color=ft.Colors.RED_600,
                        tooltip="Remove model",
                        on_click=lambda e, m=model: self._remove_model_by_name(m)
                    )
                ]),
                padding=10,
                border_radius=8,
                bgcolor=ft.Colors.BLUE_50,
                border=ft.border.all(1, ft.Colors.BLUE_200)
            )
            self.selected_models_column.controls.append(model_tile)
        
        if not models:
            self.selected_models_column.controls.append(
                ft.Text("No models selected", color=ft.Colors.GREY_500, italic=True)
            )
        
        self.page.update()
    
    def _add_wake_word_model(self, e):
        """Add wake word model to selected list"""
        model = self.available_models_dropdown.value
        if not model:
            return
            
        # Check if already exists
        for control in self.selected_models_column.controls:
            if hasattr(control, 'content') and hasattr(control.content, 'controls'):
                row = control.content
                if len(row.controls) > 1 and hasattr(row.controls[1], 'value'):
                    if row.controls[1].value == model:
                        return  # Already exists
        
        # Remove "no models" message if present
        if (len(self.selected_models_column.controls) == 1 and 
            isinstance(self.selected_models_column.controls[0], ft.Text)):
            self.selected_models_column.controls.clear()
        
        # Add new model
        model_tile = ft.Container(
            content=ft.Row([
                ft.Icon(ft.Icons.MIC, size=20, color=ft.Colors.BLUE_600),
                ft.Text(model, expand=True, size=14, color=ft.Colors.BLACK),
                ft.IconButton(
                    ft.Icons.DELETE,
                    icon_color=ft.Colors.RED_600,
                    tooltip="Remove model",
                    on_click=lambda _, m=model: self._remove_model_by_name(m)
                )
            ]),
            padding=10,
            border_radius=8,
            bgcolor=ft.Colors.BLUE_50,
            border=ft.border.all(1, ft.Colors.BLUE_200)
        )
        
        self.selected_models_column.controls.append(model_tile)
        self.page.update()
        
        logger.info(f"Added wake word model: {model}")
    
    def _remove_model_by_name(self, model_name):
        """Remove model by name"""
        self.selected_models_column.controls = [
            control for control in self.selected_models_column.controls 
            if not (hasattr(control, 'content') and 
                   hasattr(control.content, 'controls') and
                   len(control.content.controls) > 1 and
                   hasattr(control.content.controls[1], 'value') and
                   control.content.controls[1].value == model_name)
        ]
        
        # Add "no models" message if empty
        if not self.selected_models_column.controls:
            self.selected_models_column.controls.append(
                ft.Text("No models selected", color=ft.Colors.GREY_500, italic=True)
            )
        
        self.page.update()
        logger.info(f"Removed wake word model: {model_name}")
    
    async def _refresh_media_players_async(self):
        """Refresh available media players list"""
        try:
            host = getattr(self, 'host_field', None)
            token = getattr(self, 'token_field', None)
            
            if not host or not token or not host.value.strip() or not token.value.strip():
                self.available_players_column.controls.clear()
                self.available_players_column.controls.append(
                    ft.Text("Enter connection details and test connection first", 
                           color=ft.Colors.GREY_500, italic=True)
                )
                self.page.update()
                return
            
            def get_media_players():
                test_client = HomeAssistantClient()
                test_client.host = host.value.strip()
                test_client.token = token.value.strip()
                
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                try:
                    # Connect and get media players
                    success = loop.run_until_complete(test_client.connect())
                    if success:
                        media_players = loop.run_until_complete(test_client.get_media_player_entities())
                        return True, media_players
                    return False, []
                finally:
                    loop.run_until_complete(test_client.close())
                    loop.close()
            
            success, media_players = await self._run_worker(get_media_players, 15)
            
            self.available_players_column.controls.clear()
            
            if success and media_players:
                for player in media_players:
                    entity_id = player['entity_id']
                    friendly_name = player['friendly_name']
                    current_volume = player['current_volume']
                    
                    volume_text = f"Volume: {int(current_volume * 100)}%" if current_volume is not None else "Volume: N/A"
                    
                    player_tile = ft.Container(
                        content=ft.Row([
                            ft.Icon(ft.Icons.SPEAKER, size=20, color=ft.Colors.BLUE_600),
                            ft.Column([
                                ft.Text(friendly_name, size=14, weight=ft.FontWeight.W_500, color=ft.Colors.BLACK),
                                ft.Text(entity_id, size=12, weight=ft.FontWeight.W_500, color=ft.Colors.BLUE_800),
                                ft.Text(volume_text, size=11, color=ft.Colors.GREY_700)
                            ], spacing=2, expand=True),
                            ft.IconButton(
                                ft.Icons.ADD,
                                icon_color=ft.Colors.GREEN_600,
                                tooltip="Add to configuration",
                                on_click=lambda e, eid=entity_id: self._add_media_player_entity(eid)
                            )
                        ]),
                        padding=10,
                        border_radius=8,
                        bgcolor=ft.Colors.BLUE_50,
                        border=ft.border.all(1, ft.Colors.BLUE_200)
                    )
                    self.available_players_column.controls.append(player_tile)
                
                logger.info(f"Loaded {len(media_players)} media players")
            else:
                self.available_players_column.controls.append(
                    ft.Text("No media players found or connection failed", 
                           color=ft.Colors.ORANGE_600, italic=True)
                )
            
            self.page.update()
            
        except Exception as e:
            logger.error(f"Failed to refresh media players: {e}")
            self.available_players_column.controls.clear()
            self.available_players_column.controls.append(
                ft.Text(f"Error loading media players: {str(e)}", 
                       color=ft.Colors.RED_600, italic=True)
            )
            self.page.update()
    
    def _add_media_player_entity(self, entity_id):
        """Add media player entity to the configuration field"""
        current_entities = self.media_player_entities_field.value.strip()
        entity_list = [e.strip() for e in current_entities.split(',') if e.strip()]
        
        if entity_id not in entity_list:
            entity_list.append(entity_id)
            self.media_player_entities_field.value = ','.join(entity_list)
            self.page.update()
            logger.info(f"Added media player entity: {entity_id}")
    
    def _add_all_media_players(self, e):
        """Add all available media players to configuration"""
        entity_ids = []
        for control in self.available_players_column.controls:
            if hasattr(control, 'content') and hasattr(control.content, 'controls'):
                row = control.content
                if len(row.controls) > 1 and hasattr(row.controls[1], 'controls'):
                    column = row.controls[1]
                    if len(column.controls) > 1:
                        entity_text = column.controls[1].value  # entity_id text
                        if entity_text.startswith('media_player.'):
                            entity_ids.append(entity_text)
        
        if entity_ids:
            self.media_player_entities_field.value = ','.join(entity_ids)
            self.page.update()
            logger.info(f"Added all media players: {len(entity_ids)} entities")
    
    def _clear_media_players(self, e):
        """Clear all media player entities"""
        self.media_player_entities_field.value = ""
        self.page.update()
        logger.info("Cleared all media player entities")
    
    async def _refresh_wake_word_models(self):
        """Refresh available wake word models list"""
        try:
            models_dir = os.path.join(os.path.dirname(__file__), 'models')
            default_models = ["alexa", "hey_jarvis", "hey_mycroft", "timers", "weather"]
            available_models = default_models.copy()
            
            # Add custom models from models directory
            if os.path.exists(models_dir):
                for filename in os.listdir(models_dir):
                    if filename.endswith(('.onnx', '.tflite')):
                        model_name = os.path.splitext(filename)[0]
                        if model_name not in available_models:
                            available_models.append(model_name)
            
            # Update dropdown options
            options = []
            for model in available_models:
                options.append(ft.dropdown.Option(text=model, key=model))
            
            self.available_models_dropdown.options = options
            if available_models:
                self.available_models_dropdown.value = available_models[0]
            
            # Force UI update
            if hasattr(self, 'page') and self.page:
                self.page.update()
            
            logger.info(f"Refreshed wake word models: {len(available_models)} models available")
            
        except Exception as e:
            logger.error(f"Failed to refresh wake word models: {e}")
    
    async def _auto_load_pipelines(self, host, token):
        """Auto-load pipelines in background"""
        try:
            def load_pipelines():
                test_client = HomeAssistantClient()
                test_client.host = host
                test_client.token = token
                
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                try:
                    success, _ = loop.run_until_complete(test_client.test_connection())
                    if success:
                        pipelines = test_client.get_available_pipelines()
                        return True, pipelines
                    return False, []
                finally:
                    loop.close()
            
            success, pipelines = await self._run_worker(load_pipelines, 10)
            
            if success and pipelines:
                self.pipelines_data = pipelines
                await self._update_pipeline_dropdown()
                logger.info(f"Auto-loaded {len(pipelines)} pipelines")
                
        except Exception as e:
            logger.debug(f"Auto-load pipelines failed: {e}")
    
    async def _download_models_async(self, e):
        """Download default openWakeWord models"""
        logger.info("🔥 DOWNLOAD MODELS CLICKED!")
        try:
            import openwakeword
        except ImportError:
            await self._show_dialog("Error", 
                "openWakeWord not installed!\n\nInstall with: pip install openwakeword")
            return
        
        # Show progress
        progress_dialog = ft.AlertDialog(
            title=ft.Text("Downloading Models"),
            content=ft.Column([
                ft.Text("Downloading default wake word models..."),
                ft.ProgressRing()
            ], height=100, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            modal=True
        )
        
        self.page.open(progress_dialog)
        
        try:
            def download():
                import openwakeword.utils
                openwakeword.utils.download_models()
                return True
            
            success = await self._run_worker(download, 120)
            
            progress_dialog.open = False
            self.page.update()
            
            if success:
                await self._show_dialog("Success", 
                    "Default wake word models downloaded successfully!\n\n"
                    "Available models:\n• alexa\n• hey_jarvis\n• hey_mycroft\n• timers\n• weather")
                
                if self.animation_server:
                    self.animation_server.show_success("Models downloaded", duration=3.0)
                
                # Refresh models list after download
                await self._refresh_wake_word_models()
            
        except asyncio.TimeoutError:
            progress_dialog.open = False
            self.page.update()
            await self._show_dialog("Error", "Download timeout. Please try again.")
        except Exception as ex:
            progress_dialog.open = False
            self.page.update()
            await self._show_dialog("Error", f"Failed to download models: {str(ex)}")
            logger.error(f"Model download failed: {ex}")
    
    def _open_models_folder(self, e):
        """Open models folder"""
        self._open_folder(os.path.join(os.path.dirname(__file__), 'models'), "models")

    def _open_detections_folder(self, e):
        import detection_clips
        self._open_folder(detection_clips.default_folder(), "detection clips")

    def _open_folder(self, folder, name):
        try:
            if not os.path.exists(folder):
                os.makedirs(folder)
            
            # Cross-platform folder opening
            if platform_module.system() == "Windows":
                os.startfile(folder)
            elif platform_module.system() == "Darwin":  # macOS
                subprocess.run(["open", folder])
            else:  # Linux
                subprocess.run(["xdg-open", folder])
                
            logger.info(f"Opened {name} folder: {folder}")
            
        except Exception as ex:
            asyncio.create_task(self._show_dialog("Error", f"Failed to open {name} folder: {str(ex)}"))
            logger.error(f"Failed to open {name} folder: {ex}")
    
    async def _test_wake_word_async(self, e):
        """Test wake word detection"""
        if not self.wake_word_enabled.value:
            await self._show_dialog("Wake Word Disabled", "Enable wake word detection first!")
            return
        
        try:
            import openwakeword
        except ImportError:
            await self._show_dialog("Error", "openWakeWord not installed!\n\nInstall with: pip install openwakeword")
            return
        
        # Get selected models
        selected_models = []
        for control in self.selected_models_column.controls:
            if (hasattr(control, 'content') and hasattr(control.content, 'controls') and
                len(control.content.controls) > 1 and hasattr(control.content.controls[1], 'value')):
                selected_models.append(control.content.controls[1].value)
        
        if not selected_models:
            await self._show_dialog("No Models", "Please select at least one wake word model first!")
            return
        
        # Show test dialog
        test_dialog = ft.AlertDialog(
            title=ft.Text("🎤 Wake Word Detection Test"),
            content=ft.Column([
                ft.Text(f"Selected models: {', '.join(selected_models)}", size=14),
                ft.Text(f"Detection threshold: {self.wake_threshold_slider.value:.2f}", size=14),
                ft.Container(height=10),
                ft.Text("This is a simulation. For real testing, save settings and restart GLaSSIST.", 
                       color=ft.Colors.BLUE_600, size=12),
                ft.Container(height=10),
                ft.Text("🔴 Click 'Start Test' and say one of your wake words!", 
                       color=ft.Colors.RED_600, weight=ft.FontWeight.BOLD)
            ], height=150),
            actions=[
                ft.TextButton("Start Test", on_click=lambda _: self._simulate_test(test_dialog)),
                ft.TextButton("Close", on_click=lambda _: self._close_dialog(test_dialog))
            ],
            modal=True
        )
        
        self.page.open(test_dialog)
    
    def _simulate_test(self, dialog):
        """Simulate wake word test"""
        # Update dialog content to show "listening"
        dialog.content = ft.Column([
            ft.Text("🔴 Listening for wake words...", color=ft.Colors.RED_600, 
                   weight=ft.FontWeight.BOLD, size=16),
            ft.Text("Say one of your selected wake words!", size=14),
            ft.Container(height=10),
            ft.ProgressRing()
        ], height=120, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        
        dialog.actions = [ft.TextButton("Stop Test", on_click=lambda _: self._close_dialog(dialog))]
        self.page.update()
        
        # After 5 seconds, show completion
        def complete_test():
            import time
            time.sleep(5)
            
            # Update to completion state
            dialog.content = ft.Column([
                ft.Text("✅ Test completed!", color=ft.Colors.GREEN_600, 
                       weight=ft.FontWeight.BOLD, size=16),
                ft.Text("For real wake word testing, save your settings and say your wake word.", 
                       size=14, color=ft.Colors.BLUE_600),
                ft.Container(height=10),
                ft.Text("💡 Tip: Adjust thresholds if you get too many false positives or missed detections.",
                       size=12, color=ft.Colors.GREY_600)
            ], height=120, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
            
            dialog.actions = [ft.TextButton("Close", on_click=lambda _: self._close_dialog(dialog))]
            self.page.update()
        
        threading.Thread(target=complete_test, daemon=True).start()
    
    async def _save_settings_async(self, e):
        """Save all settings to .env file"""
        logger.info("🔥 SAVE SETTINGS CLICKED!")
        try:
            # Validate required fields
            try:
                room_values = self.room_settings.settings(int(self.animation_port_field.value))
            except (ValueError, TypeError) as exc:
                await self._show_dialog("Validation Error", str(exc))
                return
            room_mode = room_values['HA_ROOMS_ENABLED'] == 'true'
            if room_mode:
                self.connection_mode_dropdown.value = 'esphome'
                self.wake_word_enabled.value = True
            websocket_mode = self.connection_mode_dropdown.value == 'websocket'
            if websocket_mode and not self.host_field.value.strip():
                await self._show_dialog("Validation Error", "Home Assistant server address is required!")
                return
                
            if websocket_mode and not self.token_field.value.strip():
                await self._show_dialog("Validation Error", "Access token is required!")
                return
            
            # Keep the selected models when saving with detection switched off.
            selected_models = []
            for control in self.selected_models_column.controls:
                if (hasattr(control, 'content') and hasattr(control.content, 'controls') and
                    len(control.content.controls) > 1 and hasattr(control.content.controls[1], 'value')):
                    selected_models.append(control.content.controls[1].value)
            if self.wake_word_enabled.value:
                if not selected_models:
                    await self._show_dialog("Validation Error", "Select at least one wake word model when wake word detection is enabled!")
                    return
                
                try:
                    import openwakeword
                except ImportError:
                    await self._show_dialog("Validation Error", 
                        "openWakeWord not installed!\n\nInstall with: pip install openwakeword\nor disable wake word detection.")
                    return
            elif not selected_models:
                selected_models = ['alexa']  # Default fallback
            
            # Validate animation port
            try:
                port = int(self.animation_port_field.value)
                if port < 1024 or port > 65535:
                    await self._show_dialog("Validation Error", "Animation port must be between 1024-65535!")
                    return
            except ValueError:
                await self._show_dialog("Validation Error", "Animation port must be a number!")
                return
            
            # Get selected microphone index
            selected_mic_index = self.microphone_dropdown.value
            if selected_mic_index is None:
                selected_mic_index = -1

            # Get selected output device index
            selected_output_index = self.output_device_dropdown.value
            if selected_output_index is None:
                selected_output_index = -1
            
            # Get selected pipeline ID  
            selected_pipeline_id = self.pipeline_dropdown.value
            if selected_pipeline_id is None:
                selected_pipeline_id = ""
            
            # Debug - log what we're saving
            logger.info(f"Saving settings:")
            logger.info(f"  Host: {self.host_field.value}")
            logger.info(f"  Pipeline ID: {selected_pipeline_id}")
            logger.info(f"  Microphone: {selected_mic_index}")
            logger.info(f"  Output device: {selected_output_index}")
            logger.info(f"  Wake word enabled: {self.wake_word_enabled.value}")
            
            # Prepare settings dictionary
            _, show_window, share_wallpaper = utils.ANIMATION_OUTPUTS[
                self.animation_output_dropdown.value or "window"
            ]
            new_settings = {
                'HA_HOST': self.host_field.value.strip(),
                'HA_TOKEN': self.token_field.value.strip(),
                'HA_PIPELINE_ID': selected_pipeline_id,
                'HA_HOTKEY': self.hotkey_dropdown.value,
                'HA_SILENCE_THRESHOLD_SEC': str(round(self.silence_slider.value, 1)),
                'HA_VAD_MODE': str(int(self.vad_slider.value)),
                'HA_MICROPHONE_INDEX': str(selected_mic_index),
                'HA_OUTPUT_DEVICE_INDEX': str(selected_output_index),
                'HA_SOUND_FEEDBACK': 'true' if self.sound_feedback_switch.value else 'false',
                'HA_PROCESSING_SOUND': 'true' if self.processing_sound_switch.value else 'false',
                'HA_PROCESSING_SOUND_START': self.processing_sound_start_dropdown.value or 'stt_vad_end',
                'HA_TTS_STREAMING': 'true' if self.tts_streaming_switch.value else 'false',
                'HA_NO_SPEECH_TIMEOUT': str(round(self.no_speech_slider.value)),
                'HA_NOISE_GATE_ENABLED': 'true' if self.noise_gate_switch.value else 'false',
                'HA_NOISE_GATE_THRESHOLD_DB': str(round(self.noise_gate_slider.value)),
                'HA_SOUND_ACTIVATION': self.activation_sound_dropdown.value or 'activation.wav',
                'HA_SOUND_DEACTIVATION': self.deactivation_sound_dropdown.value or 'deactivation.wav',
                'HA_SOUND_PROCESSING': self.processing_sound_dropdown.value or 'processing.wav',
                'DEBUG': 'true' if self.debug_switch.value else 'false',
                'HA_ANIMATIONS_ENABLED': str(show_window).lower(),
                'HA_WALLPAPER_ENABLED': str(share_wallpaper).lower(),
                'HA_ANIMATION_THEME': self.animation_theme_dropdown.value or 'classic',
                'HA_ANIMATION_SIZE': str(round(self.animation_size_slider.value)),
                'HA_RESPONSE_TEXT_ENABLED': 'true' if self.response_text_switch.value else 'false',
                'HA_LANGUAGE': i18n.normalize(self.language_dropdown.value),
                'HA_SAMPLE_RATE': self.sample_rate_dropdown.value,
                'HA_OUTPUT_SAMPLE_RATE': self.output_sample_rate_dropdown.value,
                'HA_FRAME_DURATION_MS': self.frame_duration_dropdown.value,
                'ANIMATION_PORT': self.animation_port_field.value,
                
                # Preserved settings
                'HA_CHANNELS': utils.get_env('HA_CHANNELS', '1'),
                'HA_PADDING_MS': utils.get_env('HA_PADDING_MS', '300'),
                'HA_NOISE_GATE_HOLD_MS': utils.get_env('HA_NOISE_GATE_HOLD_MS', '600'),
                
                # Wake word settings
                'HA_WAKE_WORD_ENABLED': 'true' if self.wake_word_enabled.value else 'false',
                'HA_WAKE_WORD_INTERRUPT': 'true' if self.wake_word_interrupt_switch.value else 'false',
                'HA_MIC_ON_DEMAND': 'true' if self.mic_on_demand_switch.value else 'false',
                'HA_WAKE_WORD_MODELS': ','.join(selected_models),
                'HA_WAKE_WORD_THRESHOLD': str(round(self.wake_threshold_slider.value, 2)),
                'HA_WAKE_WORD_VAD_THRESHOLD': str(round(self.vad_threshold_slider.value, 2)),
                'HA_WAKE_WORD_NOISE_SUPPRESSION': 'true' if self.noise_suppression_switch.value else 'false',
                'HA_WAKE_WORD_SAVE_DETECTIONS': 'true' if self.save_detections_switch.value else 'false',
                
                # Media player settings
                'HA_MEDIA_PLAYER_ENTITIES': self.media_player_entities_field.value.strip(),
                'HA_MEDIA_PLAYER_TARGET_VOLUME': str(round(self.target_volume_slider.value, 2)),

                # Audio / conversation
                'HA_TIMER_SOUND': self._copy_timer_sound(self.timer_sound_field.value.strip()),
                'HA_CONTINUE_ON_QUESTION': 'true' if self.continue_on_question_switch.value else 'false',
                'HA_CONVERSATION_TIMEOUT': str(int(self.conversation_timeout_slider.value)),

                # Connection mode
                'CONNECTION_MODE': self.connection_mode_dropdown.value or 'websocket',
                'DEVICE_NAME': self.device_name_field.value.strip() or 'GLaSSIST',
                'ESPHOME_PORT': self.esphome_port_field.value.strip() or '6053',
            }
            
            # Save to .env file
            new_settings.update(room_values)
            result = self._save_env_file(new_settings)
            
            if result['success']:
                message = result['message']
                if self.on_saved:
                    try:
                        pending = self.on_saved()
                        i18n.patch_flet(ft)
                        if pending:
                            groups = "\n".join(f"• {i18n.t(group)}" for group in pending)
                            message = i18n.t("Restart GLaSSIST to apply changes in these areas.") + "\n" + groups
                        else:
                            message = i18n.t("Settings saved. No restart needed.")
                    except Exception:
                        logger.exception("Settings saved but could not be applied")
                        message = i18n.t("Settings saved. Restart GLaSSIST to finish applying them.")
                await self._show_dialog("Settings Saved", message, on_close=self.page.window.close)
                
                if self.animation_server and self.animation_server.current_state == "hidden":
                    self.animation_server.show_success("Settings saved", duration=3.0)
            else:
                await self._show_dialog("Save Error", result['message'])
                
        except Exception as ex:
            logger.error(f"Error saving settings: {ex}")
            await self._show_dialog("Save Error", f"Failed to save settings: {str(ex)}")
    
    def _save_env_file(self, settings):
        """Save settings to .env file"""
        try:
            env_path = str(platform_utils.get_env_file_path())
            
            # Generate .env content
            env_content = "# GLaSSIST Desktop Settings\n"
            env_content += "# Generated by Flet-based settings dialog\n\n"
            
            env_content += "# === CONNECTION ===\n"
            env_content += f"CONNECTION_MODE={settings['CONNECTION_MODE']}\n"
            if 'HA_ROOMS' in settings:
                env_content += f"HA_ROOMS_ENABLED={settings['HA_ROOMS_ENABLED']}\n"
                env_content += f"HA_ROOMS={settings['HA_ROOMS']}\n"
                # Clear the legacy path so imported settings take precedence.
                env_content += "HA_ROOMS_CONFIG=\n"
            else:
                for key in ('HA_ROOMS_ENABLED', 'HA_ROOMS', 'HA_ROOMS_CONFIG'):
                    value = utils.get_env(key, '').strip()
                    if value:
                        env_content += f"{key}={value}\n"
            env_content += f"HA_HOST={settings['HA_HOST']}\n"
            env_content += f"HA_TOKEN={settings['HA_TOKEN']}\n"
            # Explicit blanks mask old values loaded by dotenv at startup.
            env_content += f"HA_PIPELINE_ID={settings['HA_PIPELINE_ID']}\n"
            env_content += f"\n# === ESPHOME SATELLITE MODE ===\n"
            env_content += f"DEVICE_NAME={settings['DEVICE_NAME']}\n"
            env_content += f"ESPHOME_PORT={settings['ESPHOME_PORT']}\n"
            
            env_content += "\n# === ACTIVATION ===\n"
            env_content += f"HA_HOTKEY={settings['HA_HOTKEY']}\n"
            
            env_content += "\n# === AUDIO ===\n"
            env_content += f"HA_SAMPLE_RATE={settings['HA_SAMPLE_RATE']}\n"
            env_content += f"HA_CHANNELS={settings['HA_CHANNELS']}\n"
            env_content += f"HA_FRAME_DURATION_MS={settings['HA_FRAME_DURATION_MS']}\n"
            env_content += f"HA_PADDING_MS={settings['HA_PADDING_MS']}\n"
            env_content += f"HA_MICROPHONE_INDEX={settings['HA_MICROPHONE_INDEX']}\n"
            env_content += f"HA_OUTPUT_DEVICE_INDEX={settings['HA_OUTPUT_DEVICE_INDEX']}\n"
            env_content += f"HA_OUTPUT_SAMPLE_RATE={settings['HA_OUTPUT_SAMPLE_RATE']}\n"
            
            env_content += "\n# === VOICE DETECTION (VAD) ===\n"
            env_content += f"HA_VAD_MODE={settings['HA_VAD_MODE']}\n"
            env_content += f"HA_SILENCE_THRESHOLD_SEC={settings['HA_SILENCE_THRESHOLD_SEC']}\n"
            
            env_content += "\n# === INTERFACE & PERFORMANCE ===\n"
            env_content += f"HA_ANIMATIONS_ENABLED={settings['HA_ANIMATIONS_ENABLED']}\n"
            env_content += f"HA_WALLPAPER_ENABLED={settings.get('HA_WALLPAPER_ENABLED', 'false')}\n"
            env_content += f"HA_ANIMATION_THEME={settings['HA_ANIMATION_THEME']}\n"
            env_content += f"HA_ANIMATION_SIZE={settings['HA_ANIMATION_SIZE']}\n"
            env_content += f"HA_RESPONSE_TEXT_ENABLED={settings['HA_RESPONSE_TEXT_ENABLED']}\n"
            env_content += f"HA_LANGUAGE={settings['HA_LANGUAGE']}\n"

            env_content += "\n# === NETWORK ===\n"
            env_content += f"ANIMATION_PORT={settings['ANIMATION_PORT']}\n"
            
            env_content += "\n# === AUDIO FEEDBACK ===\n"
            env_content += f"HA_SOUND_FEEDBACK={settings['HA_SOUND_FEEDBACK']}\n"
            env_content += f"HA_PROCESSING_SOUND={settings['HA_PROCESSING_SOUND']}\n"
            env_content += f"HA_PROCESSING_SOUND_START={settings.get('HA_PROCESSING_SOUND_START', 'stt_vad_end')}\n"
            env_content += f"HA_TTS_STREAMING={settings.get('HA_TTS_STREAMING', 'true')}\n"
            for key, default in (('HA_NO_SPEECH_TIMEOUT', '0'), ('HA_NOISE_GATE_ENABLED', 'false'),
                                 ('HA_NOISE_GATE_THRESHOLD_DB', '10'), ('HA_NOISE_GATE_HOLD_MS', '600')):
                env_content += f"{key}={settings.get(key, default)}\n"
            env_content += f"HA_SOUND_ACTIVATION={settings['HA_SOUND_ACTIVATION']}\n"
            env_content += f"HA_SOUND_DEACTIVATION={settings['HA_SOUND_DEACTIVATION']}\n"
            env_content += f"HA_SOUND_PROCESSING={settings['HA_SOUND_PROCESSING']}\n"
            env_content += f"HA_TIMER_SOUND={settings.get('HA_TIMER_SOUND', '')}\n"
            env_content += f"HA_CONTINUE_ON_QUESTION={settings['HA_CONTINUE_ON_QUESTION']}\n"
            env_content += f"HA_CONVERSATION_TIMEOUT={settings['HA_CONVERSATION_TIMEOUT']}\n"

            env_content += "\n# === WAKE WORD DETECTION ===\n"
            env_content += f"HA_WAKE_WORD_INTERRUPT={settings.get('HA_WAKE_WORD_INTERRUPT', 'false')}\n"
            env_content += f"HA_MIC_ON_DEMAND={settings.get('HA_MIC_ON_DEMAND', 'false')}\n"
            env_content += f"HA_WAKE_WORD_ENABLED={settings['HA_WAKE_WORD_ENABLED']}\n"
            env_content += f"HA_WAKE_WORD_MODELS={settings['HA_WAKE_WORD_MODELS']}\n"
            env_content += f"HA_WAKE_WORD_THRESHOLD={settings['HA_WAKE_WORD_THRESHOLD']}\n"
            env_content += f"HA_WAKE_WORD_VAD_THRESHOLD={settings['HA_WAKE_WORD_VAD_THRESHOLD']}\n"
            env_content += f"HA_WAKE_WORD_NOISE_SUPPRESSION={settings['HA_WAKE_WORD_NOISE_SUPPRESSION']}\n"
            env_content += f"HA_WAKE_WORD_SAVE_DETECTIONS={settings.get('HA_WAKE_WORD_SAVE_DETECTIONS', 'false')}\n"
            
            env_content += "\n# === MEDIA PLAYER VOLUME MANAGEMENT ===\n"
            env_content += f"HA_MEDIA_PLAYER_ENTITIES={settings['HA_MEDIA_PLAYER_ENTITIES']}\n"
            env_content += f"HA_MEDIA_PLAYER_TARGET_VOLUME={settings['HA_MEDIA_PLAYER_TARGET_VOLUME']}\n"
            
            env_content += "\n# === DEBUG ===\n"
            env_content += f"DEBUG={settings['DEBUG']}\n"

            env_content += _preserved_env_lines(env_path, env_content)
            
            # Ensure directory exists
            os.makedirs(os.path.dirname(env_path), exist_ok=True)
            
            # Write file
            import tempfile
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                                 dir=os.path.dirname(env_path), delete=False) as f:
                    temporary = f.name
                    f.write(env_content)
                os.replace(temporary, env_path)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
            
            logger.info(f"Settings saved to: {env_path}")
            return {
                'success': True, 
                'message': f'Settings saved to {os.path.basename(env_path)}'
            }
            
        except Exception as e:
            logger.error(f"Error saving settings: {e}")
            return {
                'success': False, 
                'message': f'Save error: {str(e)}'
            }
    
    async def _show_animation_preview(self, event):
        """Preview the current form values in a separate overlay process."""
        button = self.animation_preview_button
        if button.disabled:
            return
        button.disabled = True
        button.update()

        app_dir = os.path.dirname(os.path.abspath(__file__))
        command = [sys.executable]
        if not getattr(sys, 'frozen', False):
            command.append(os.path.join(app_dir, 'main.py'))
        command.extend([
            '--preview-animation', self.animation_theme_dropdown.value or 'classic',
            '--preview-size', str(round(self.animation_size_slider.value)),
        ])
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        environment = dict(os.environ, GLASSIST_PREVIEW_PROCESS='1')
        try:
            await asyncio.to_thread(
                subprocess.run, command, cwd=app_dir, env=environment, creationflags=flags, check=True
            )
        except (OSError, subprocess.CalledProcessError) as error:
            logger.warning("Animation preview failed: %s", error)
            await self._show_dialog("Animation preview", "Could not open the animation preview.")
        finally:
            button.disabled = False
            button.update()

    async def _show_dialog(self, title, message, on_close=None):
        """Show dialog with message"""
        if title in ("Validation Error", "Save Error"):
            logger.warning("%s: %s", title, message)
        dialog = ft.AlertDialog(
            title=ft.Text(title),
            content=ft.Text(message),
            actions=[
                ft.TextButton("OK", on_click=lambda _: self._close_dialog(dialog, on_close))
            ],
            modal=True
        )
        
        self.page.open(dialog)
    
    def _close_dialog(self, dialog, callback=None):
        """Close dialog and optionally call callback"""
        self.page.close(dialog)
        if callback:
            callback()

    def _copy_timer_sound(self, path: str) -> str:
        """Copy timer sound file into GLaSSIST's sound folder. Returns new path."""
        if not path or not os.path.isfile(path):
            return path
        sound_dir = os.path.join(os.path.dirname(__file__), 'sound')
        dest = os.path.join(sound_dir, os.path.basename(path))
        if os.path.normpath(path) == os.path.normpath(dest):
            return dest
        try:
            import shutil
            os.makedirs(sound_dir, exist_ok=True)
            shutil.copy2(path, dest)
            logger.info(f"Timer sound copied to: {dest}")
            return dest
        except Exception as e:
            logger.error(f"Could not copy timer sound: {e}")
            return path

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()

    def bring_to_front(self):
        """Raise the open window. False when there is no desktop window to raise."""
        if self._web_fallback:
            return False
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._to_front)
            except RuntimeError:
                return False
        return True

    def _to_front(self):
        try:
            self.page.window.minimized = False
            self.page.window.to_front()
            self.page.update()
        except Exception:
            logger.exception("Could not bring the settings window to front")

    def _destroy_window(self):
        try:
            self.page.window.destroy()
        except Exception:
            logger.exception("Could not close the settings window")

    def close(self, timeout=3.0):
        """Destroy the desktop view before the main process exits."""
        self._closing.set()
        if not self.is_alive():
            return True
        # If startup hasn't reached main() yet, it will see _closing there.
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._destroy_window)
            except RuntimeError:
                pass  # The Flet loop already closed.
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)
        return not self.is_alive()


def show_flet_settings(animation_server=None, on_saved=None):
    """Show Flet-based settings dialog - main entry point"""
    try:
        app = FletSettingsApp(animation_server, on_saved)
        # Use threading to avoid signal issues when called from tray menu
        import threading
        
        def run_flet():
            if app._closing.is_set():
                return
            try:
                # Set UTF-8 encoding for Cyrillic support
                import sys
                import os
                if sys.platform == "win32":
                    # Set environment variables for UTF-8 support
                    os.environ["PYTHONIOENCODING"] = "utf-8"
                    # Ensure working directory is ASCII-safe
                    original_cwd = None
                    try:
                        original_cwd = os.getcwd()
                        # Try to change to a safe ASCII-only directory
                        safe_dir = os.path.expanduser("~")
                        if safe_dir and os.path.exists(safe_dir):
                            # Test if the path contains non-ASCII characters
                            try:
                                safe_dir.encode('ascii')
                                os.chdir(safe_dir)
                                logger.debug(f"Changed to safe directory: {safe_dir}")
                            except UnicodeEncodeError:
                                # If home contains non-ASCII, try system temp
                                import tempfile
                                temp_dir = tempfile.gettempdir()
                                try:
                                    temp_dir.encode('ascii')
                                    os.chdir(temp_dir)
                                    logger.debug(f"Changed to temp directory: {temp_dir}")
                                except UnicodeEncodeError:
                                    # Keep original directory
                                    logger.debug("Both home and temp contain non-ASCII, keeping original directory")
                    except Exception as dir_error:
                        logger.debug(f"Error changing directory: {dir_error}")
                
                # Disable signal handling in Flet to avoid threading issues
                import signal
                original_signal = signal.signal
                
                def dummy_signal(*args, **kwargs):
                    # Just ignore signal setup attempts
                    pass
                
                # Temporarily replace signal handler during Flet startup
                signal.signal = dummy_signal
                
                try:
                    logger.info("Starting Flet app...")
                    # Try with explicit parameters for better compatibility
                    ft.app(
                        target=app.main, 
                        view=ft.FLET_APP,
                        assets_dir=None,  # Disable assets to avoid path issues
                        upload_dir=None   # Disable uploads to avoid path issues  
                    )
                    logger.info("Flet app started successfully")
                except Exception as flet_error:
                    if app._closing.is_set():
                        return
                    logger.error(f"Flet app failed to start: {flet_error}")
                    logger.error(f"Error type: {type(flet_error).__name__}")
                    import traceback
                    logger.error(f"Full traceback: {traceback.format_exc()}")
                    
                    # Try alternative method - web view
                    try:
                        logger.info("Trying web view fallback...")
                        app._web_fallback = True
                        ft.app(target=app.main, view=ft.WEB_BROWSER)
                        logger.info("Web view fallback successful")
                    except Exception as web_error:
                        logger.error(f"Web view fallback also failed: {web_error}")
                        raise flet_error  # Re-raise original error
                finally:
                    # Restore original signal handler
                    signal.signal = original_signal
                    # Restore original working directory
                    if sys.platform == "win32":
                        try:
                            os.chdir(original_cwd)
                        except:
                            pass
                    logger.info("Flet settings app closed")
                    
            except Exception as e:
                logger.error(f"Flet app error: {e}")
            finally:
                # Ensure cleanup
                logger.debug("Flet thread cleanup completed")
        
        # Run in separate daemon thread so it dies with main app
        thread = threading.Thread(target=run_flet, daemon=True)
        app._thread = thread
        thread.start()

        logger.info("Flet settings started in daemon thread")
        return app

    except Exception as e:
        logger.error(f"Failed to show Flet settings: {e}")
        raise


def show_flet_settings_process(animation_server=None):
    """Alternative: Run Flet in separate process (more isolated)"""
    try:
        import subprocess
        import sys
        import os
        
        # Get path to this file
        script_path = os.path.abspath(__file__)
        
        # Run as separate process
        subprocess.Popen([sys.executable, script_path], 
                        creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
        
        logger.info("Flet settings started in separate process")
        
    except Exception as e:
        logger.error(f"Failed to start Flet settings process: {e}")
        raise


if __name__ == "__main__":
    # Test the settings dialog
    show_flet_settings()
