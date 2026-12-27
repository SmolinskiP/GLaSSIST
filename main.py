"""
Enhanced main.py - preserves original code with improvements
"""
import asyncio
import threading
import webview
import sys
import os
import argparse
import platform
try:
    import pystray
except Exception:
    if platform.system() == "Linux":
        # gi raises ValueError (not ImportError) when AppIndicator typelibs are
        # missing and pystray's backend probing only catches ImportError.
        os.environ["PYSTRAY_BACKEND"] = "gtk"
        import pystray
    else:
        raise
from PIL import Image, ImageDraw
from pystray import MenuItem as item
import utils
import i18n
from client import HomeAssistantClient
from audio import AudioManager
from animation_server import DEFAULT_ANIMATION_PORT
from animation_preview import configure_classic_size, overlay_page, play_animation_preview
from wake_word_detector import WakeWordDetector, validate_wake_word_config
import platform
from platform_utils import check_linux_dependencies, hide_window_from_taskbar, get_icon_path, is_flatpak, set_overlay_window_visible
from platform_utils import configure_windows_overlay, set_windows_overlay_visible
from dummy_animation_server import DummyAnimationServer
from conversation_manager import ConversationManager
from prompt_server import PromptServer
from satellite_protocol import SatelliteServer
import update_checker
from multi_room import rooms_enabled, configured_room_entries, validate_rooms

logger = utils.setup_logger()

MIC_ON_DEMAND_CLOSE_DELAY = 1.0  # seconds without an active conversation before the mic closes


def _startup_settings():
    """Group settings tied to resources created at startup for the save dialog."""
    get = utils.get_env
    flag = utils.get_env_bool
    mode = get("CONNECTION_MODE", "websocket").lower()
    rooms = rooms_enabled()
    wake = flag("HA_WAKE_WORD_ENABLED", False)
    models = tuple(name.strip() for name in get("HA_WAKE_WORD_MODELS", "alexa").split(",") if name.strip())
    return {
        "Connection Mode": mode,
        "Connection": (get("DEVICE_NAME", "GLaSSIST"), get("ESPHOME_PORT", 6053, int),
                       get("HA_PIPELINE_ID", "")) if mode == "esphome" and not rooms else None,
        "Rooms (beta)": rooms,
        "Microphone": (get("HA_MICROPHONE_INDEX", -1, int), utils.get_capture_sample_rate(),
                       get("HA_FRAME_DURATION_MS", 30, int), utils.get_mic_on_demand()) if not rooms else None,
        "Wake Word": (models, get("HA_WAKE_WORD_VAD_THRESHOLD", 0.3, float),
                      flag("HA_WAKE_WORD_NOISE_SUPPRESSION"), flag("HA_WAKE_WORD_SAVE_DETECTIONS")) if wake else None,
        "Animation output": utils.get_animation_output(),
        "Animation Server Port": get("ANIMATION_PORT", DEFAULT_ANIMATION_PORT, int),
        "Debug mode (detailed logs)": flag("DEBUG"),
    }


class HAAssistApp:
    """Main application class with enhanced features."""

    def __init__(self, open_settings_on_start=False):
        """Initialize application."""
        self.ha_client = None
        self.audio_manager = None
        self.animation_server = None
        self.window = None
        self.settings_window = None
        self._settings_lock = threading.Lock()
        self._cleanup_done = False
        self._startup_settings = _startup_settings()
        self._hotkey = None
        self._requested_hotkey = None
        self._remove_hotkey = None
        self._remove_escape = None
        self.is_running = False
        self.tray_icon = None
        self.window_visible = True
        self.wake_word_detector = None
        self.conversation_manager = None
        self.prompt_server = None
        self.satellite_server = None
        self.multi_room_manager = None
        self.multi_room_enabled = rooms_enabled()
        self.connection_mode = utils.get_env("CONNECTION_MODE", "websocket").lower()
        self.animations_enabled = utils.get_env_bool("HA_ANIMATIONS_ENABLED", True)
        self.wallpaper_enabled = utils.get_env_bool("HA_WALLPAPER_ENABLED", False)
        self.response_text_enabled = utils.get_env_bool("HA_RESPONSE_TEXT_ENABLED", True)
        self.mic_on_demand = utils.get_mic_on_demand()
        self.open_settings_on_start = open_settings_on_start
        self._voice_lock = threading.Lock()
        self._voice_cancel = None
        self._voice_task = None

        # Platform detection
        self.is_linux = platform.system() == "Linux"
        self.is_windows = platform.system() == "Windows"
        # Check platform-specific dependencies
        if self.is_linux and not check_linux_dependencies():
            logger.error("Missing required dependencies for Linux")
            sys.exit(1)

        # Pipeline caching
        self.cached_pipelines = []
        self.pipeline_cache_time = 0
        self._setup_wake_word_detector()

    def _setup_wake_word_detector(self):
        """Setup wake word detector with callback."""
        if self.multi_room_enabled:
            return  # Each room owns its wake model and microphone stream.
        try:
            self.wake_word_detector = WakeWordDetector(
                callback=self.on_wake_word_detected
            )
            
            if self.wake_word_detector.enabled:
                logger.info("Wake word detector initialized and enabled")
            else:
                logger.info("Wake word detector disabled in configuration")
                
        except Exception as e:
            logger.error(f"Failed to setup wake word detector: {e}")
            self.wake_word_detector = None

    def on_wake_word_detected(self, model_name, confidence):
        """Callback when wake word is detected."""
        logger.info(f"🎯 Wake word '{model_name}' detected (confidence: {confidence:.3f})")

        if self.connection_mode == "esphome":
            if self.satellite_server:
                self.satellite_server.wakeup()
            else:
                logger.warning("ESPHome mode: satellite server not running")
            return

        # WebSocket mode: check if busy then trigger
        if self.animation_server.current_state != "hidden":
            logger.info("Application is busy, ignoring wake word")
            return
        self.on_voice_command_trigger()

    def start_wake_word_detection(self):
        """Start wake word detection if enabled."""
        if self.wake_word_detector and self.wake_word_detector.enabled:
            success = self.wake_word_detector.start_detection()
            if success:
                logger.info("✅ Wake word detection started")
            else:
                logger.error("❌ Failed to start wake word detection")
            return success
        return False
    
    def stop_wake_word_detection(self):
        """Stop wake word detection."""
        if self.wake_word_detector:
            self.wake_word_detector.stop_detection()
            logger.info("Wake word detection stopped")

    def create_tray_icon(self):
        if platform.system() == "Linux" and 'appindicator' not in pystray.Icon.__module__:
            # Plain GTK StatusIcon is dead on GNOME/KDE Wayland - only try the
            # tray when pystray picked the AppIndicator (SNI) backend.
            logger.info("System tray unavailable on Linux without AppIndicator - use hotkey %s"
                        % utils.get_env("HA_HOTKEY", "ctrl+shift+h"))
            return
        """Create system tray icon with cross-platform support."""
        icon_path = get_icon_path()
        
        if icon_path and os.path.exists(icon_path):
            try:
                from PIL import Image
                image = Image.open(icon_path)
                logger.info(f"Loaded tray icon: {icon_path}")
            except Exception as e:
                logger.error(f"Error loading icon: {e}")
                image = self._create_fallback_icon()
        else:
            logger.warning(f"Icon file not found, using fallback")
            image = self._create_fallback_icon()
        
        menu = self._build_tray_menu()
        
        self.tray_icon = pystray.Icon(
            "GLaSSIST",
            image,
            "GLaSSIST Desktop",
            menu
        )

        if is_flatpak() and hasattr(self.tray_icon, '_appindicator'):
            # AppIndicator hands the host an icon *path*, but pystray writes it
            # to the sandbox-private /tmp - pass the exported theme icon name
            # (flatpak exports /app/share/icons to the host theme) instead.
            def _use_theme_icon(icon_self=self.tray_icon):
                icon_self._icon_path = 'io.github.SmolinskiP.GLaSSIST'
                icon_self._icon_valid = True
            self.tray_icon._remove_fs_icon = lambda: None
            self.tray_icon._update_fs_icon = _use_theme_icon
            _use_theme_icon()

        logger.info("System tray icon created")

    def _show_wake_word_status(self, icon=None, item=None):
        """Show wake word detection status with animation."""
        if self.multi_room_manager:
            message = self.multi_room_manager.status()
            logger.info(message)
            if self.animation_server:
                self.animation_server.show_success(message, duration=4.0)
            return
        if not self.wake_word_detector:
            print("❌ Wake word detector not initialized")
            if self.animation_server:
                self.animation_server.show_error("Wake word detector not initialized", duration=4.0)
            return
        
        info = self.wake_word_detector.get_model_info()
        
        status_lines = []
        status_lines.append(f"Enabled: {'✅ Yes' if info['enabled'] else '❌ No'}")
        status_lines.append(f"Running: {'✅ Yes' if info['is_running'] else '❌ No'}")
        status_lines.append(f"Models: {', '.join(info['selected_models'])}")
        status_lines.append(f"Threshold: {info['detection_threshold']}")
        
        print("\n=== WAKE WORD STATUS ===")
        for line in status_lines:
            print(line)
        print(f"VAD threshold: {info['vad_threshold']}")
        print(f"Noise suppression: {'✅ Yes' if info['noise_suppression'] else '❌ No'}")
        print(f"Available models: {len(info['available_models'])}")
        print("========================\n")
        
        if info['enabled'] and info['is_running']:
            animation_message = f"Wake word: ON | Models: {', '.join(info['selected_models'])}"
            
            if self.animation_server:
                self.animation_server.show_success(animation_message, duration=5.0)
            
            print("💡 Say your wake word to test detection!")
            
        elif info['enabled'] and not info['is_running']:
            animation_message = "Wake word enabled but not running"
            
            if self.animation_server:
                self.animation_server.show_error(animation_message, duration=5.0)
            
            print("⚠️ Wake word detection enabled but not running")
            
        else:
            animation_message = "Wake word detection disabled"
            
            if self.animation_server:
                self.animation_server.show_error(animation_message, duration=4.0)
            
            print("💡 Enable wake word detection in Settings > Models")

    def _restart_wake_word(self, icon=None, item=None):
        """Restart wake word detection."""
        if not self.wake_word_detector:
            print("❌ Wake word detector not available")
            return
        
        print("🔄 Restarting wake word detection...")
        
        # Stop current detection
        self.stop_wake_word_detection()
        
        # Reload configuration and restart
        success = self.wake_word_detector.reload_models()
        
        if success:
            print("✅ Wake word detection restarted successfully")

            if self.animation_server:
                self.animation_server.show_success("Wake word restarted", duration=3.0)
        else:
            print("❌ Failed to restart wake word detection")

            if self.animation_server:
                self.animation_server.show_error("Wake word restart failed", duration=5.0)

        self._refresh_tray_menu()

    def _get_toggle_label(self):
        """Return label for pause/resume menu item."""
        if self.multi_room_manager:
            return i18n.t('▶️ Resume wake word' if self.multi_room_manager.paused else '⏸ Pause wake word')
        if self.wake_word_detector and self.wake_word_detector.is_running:
            return i18n.t('⏸ Pause wake word')
        return i18n.t('▶️ Resume wake word')

    def _build_tray_menu(self):
        """Construct tray menu reflecting current state."""
        return pystray.Menu(
            item(i18n.t('🎤 Activate voice (%s)') % (self._hotkey or utils.get_env("HA_HOTKEY", "ctrl+shift+h")),
                 self.trigger_voice_command),
            pystray.Menu.SEPARATOR,
            item(self._get_toggle_label(), self._toggle_wake_word_detection),
            item(i18n.t('🎯 Wake word status'), self._show_wake_word_status),
            item(i18n.t('🔄 Restart wake word'), self._restart_wake_word, enabled=not bool(self.multi_room_enabled)),
            pystray.Menu.SEPARATOR,
            item(i18n.t('⚙️ Settings'), self.open_settings),
            item(i18n.t('🔄 Test connection'), self._quick_connection_test),
            pystray.Menu.SEPARATOR,
            item(i18n.t('❌ Close'), self.quit_application)
        )

    def _refresh_tray_menu(self):
        """Update tray menu to reflect current wake word state."""
        if not self.tray_icon:
            return
        self.tray_icon.menu = self._build_tray_menu()
        try:
            self.tray_icon.update_menu()
        except Exception:
            pass

    def _toggle_wake_word_detection(self, icon=None, item=None):
        """Pause or resume wake word detection from tray."""
        if self.multi_room_manager:
            self.multi_room_manager.toggle_pause()
            self._refresh_tray_menu()
            return
        if not self.wake_word_detector or not self.wake_word_detector.enabled:
            print("❌ Wake word detection not available")
            if self.animation_server:
                self.animation_server.show_error("Wake word disabled in settings", duration=3.0)
            return

        if self.wake_word_detector.is_running:
            self.stop_wake_word_detection()
            print("⏸️ Wake word detection paused")
            if self.animation_server:
                self.animation_server.show_error("Wake word paused", duration=3.0)
        else:
            started = self.start_wake_word_detection()
            if started:
                print("▶️ Wake word detection resumed")
                if self.animation_server:
                    self.animation_server.show_success("Wake word resumed", duration=3.0)
        self._refresh_tray_menu()

    def _create_fallback_icon(self):
        """Create fallback icon."""
        image = Image.new('RGB', (64, 64), color='black')
        draw = ImageDraw.Draw(image)
        draw.ellipse([8, 8, 56, 56], fill='#4fc3f7', outline='white', width=2)
        draw.ellipse([24, 24, 40, 40], fill='white')
        return image
    
    def _quick_connection_test(self, icon=None, item=None):
        """Quick connection test from tray with animation."""
        if self.multi_room_manager:
            self._show_wake_word_status()
            return
        def test_thread():
            try:
                test_client = HomeAssistantClient()
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                try:
                    success, message = loop.run_until_complete(test_client.test_connection())
                    
                    if success:
                        logger.info(f"Connection test: ✅ {message}")
                        print(f"✅ Connection test: {message}")
                        
                        if self.animation_server:
                            self.animation_server.show_success("Connection successful", duration=3.0)
                    else:
                        logger.error(f"Connection test: ❌ {message}")
                        print(f"❌ Connection test: {message}")
                        
                        if self.animation_server:
                            self.animation_server.show_error(f"Connection failed", duration=5.0)
                    
                finally:
                    loop.close()
                    
            except Exception as e:
                error_msg = f"Test error: {str(e)}"
                logger.error(error_msg)
                print(f"❌ {error_msg}")

                if self.animation_server:
                    self.animation_server.show_error("Test error", duration=5.0)
        
        threading.Thread(target=test_thread, daemon=True).start()
    
    def _show_pipelines_info(self, icon=None, item=None):
        """Show available pipelines information."""
        def pipelines_thread():
            try:
                test_client = HomeAssistantClient()
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                try:
                    success = loop.run_until_complete(test_client.connect())
                    
                    if success:
                        pipelines = test_client.get_available_pipelines()
                        current_pipeline = utils.get_env("HA_PIPELINE_ID") or "(default)"
                        
                        print(f"\n=== AVAILABLE PIPELINES ({len(pipelines)}) ===")
                        print(f"Currently used: {current_pipeline}")
                        print("-" * 50)
                        
                        if not pipelines:
                            print("No available pipelines or connection error")
                        else:
                            for i, pipeline in enumerate(pipelines, 1):
                                if isinstance(pipeline, str):
                                    name = pipeline
                                    pipeline_id = pipeline
                                    language = "unknown"
                                elif isinstance(pipeline, dict):
                                    name = pipeline.get("name", "Unnamed")
                                    pipeline_id = pipeline.get("id", "")
                                    language = pipeline.get("language", "unknown")
                                else:
                                    name = str(pipeline)
                                    pipeline_id = str(pipeline)
                                    language = "unknown"
                                
                                current_marker = " ← CURRENT" if pipeline_id == current_pipeline else ""
                                
                                print(f"{i}. {name}")
                                print(f"   ID: {pipeline_id}{current_marker}")
                                if language != "unknown":
                                    print(f"   Language: {language}")
                                print()
                            
                            print("=" * 50)
                            print("Use 'Settings' to change pipeline.")
                            
                            if len(pipelines) > 1:
                                print("\n💡 TIP:")
                                print("Copy the ID of chosen pipeline and paste it in app settings.")
                                
                    else:
                        print("❌ Cannot connect to Home Assistant")
                        print("Check connection settings.")
                    
                finally:
                    loop.close()
                    
            except Exception as e:
                error_msg = f"Error fetching pipelines: {str(e)}"
                logger.error(error_msg)
                print(f"❌ {error_msg}")

                print(f"📋 DEBUG: Error type: {type(e).__name__}")
                if hasattr(e, '__traceback__'):
                    import traceback
                    print("📋 Stack trace:")
                    traceback.print_exc()
        
        threading.Thread(target=pipelines_thread, daemon=True).start()

    def setup_animation_server(self):
        """Setup animation server or dummy server based on configuration."""
        if self.animations_enabled or self.wallpaper_enabled:
            from animation_server import AnimationServer
            port = utils.get_env("ANIMATION_PORT", DEFAULT_ANIMATION_PORT, int)
            if not 1024 <= port <= 65535:
                logger.warning("Invalid animation port %s, using %s", port, DEFAULT_ANIMATION_PORT)
                port = DEFAULT_ANIMATION_PORT
            self.animation_server = AnimationServer(
                port=port, overlay_enabled=self.animations_enabled,
                wallpaper_theme=utils.get_animation_theme() if self.wallpaper_enabled else None,
            )
            logger.info("Real animation server created")
            if self.is_windows and self.animations_enabled:
                self.animation_server.set_window_visibility_callback(
                    self._sync_windows_overlay_visibility,
                )
            elif self.is_linux and self.animations_enabled:
                # WebKitGTK suspends JS for the unfocused click-through window,
                # so the page cannot reliably clear its last frame - map/unmap
                # the whole window on state changes instead.
                self.animation_server.set_window_visibility_callback(
                    lambda visible: set_overlay_window_visible('GLaSSIST', visible))
        else:
            self.animation_server = DummyAnimationServer()
            logger.info("Dummy animation server created (animations disabled)")
        
        self.animation_server.set_voice_command_callback(self.on_voice_command_trigger)
        self.animation_server.start()
    
    def setup_conversation_manager(self):
        """Setup conversation manager for interactive prompts."""
        if not (self.ha_client and self.audio_manager and self.animation_server):
            logger.error("Cannot setup conversation manager - dependencies not initialized")
            return False
        
        self.conversation_manager = ConversationManager(
            self.ha_client, 
            self.audio_manager, 
            self.animation_server
        )
        
        # Set conversation manager reference in HA client for context cleanup
        self.ha_client.set_conversation_manager(self.conversation_manager)
        
        logger.info("✅ Conversation manager initialized")
        return True
    
    def setup_prompt_server(self):
        """Setup HTTP server for receiving HA prompts."""
        if not self.conversation_manager:
            logger.error("Cannot setup prompt server - conversation manager not initialized")
            return False
        
        port = utils.get_env("HA_PROMPT_SERVER_PORT", 8766, int)
        self.prompt_server = PromptServer(self.conversation_manager, port)
        
        success = self.prompt_server.start()
        if success:
            logger.info(f"✅ Prompt server listening on port {port}")
            return True
        else:
            logger.error("❌ Failed to start prompt server")
            return False
    
    def setup_webview(self):
        """Setup webview window."""
        theme = utils.get_animation_theme()
        size = utils.get_animation_size()
        port = getattr(self.animation_server, "port", DEFAULT_ANIMATION_PORT)
        index_path, url = overlay_page(theme, size, port)
        
        if not os.path.exists(index_path):
            logger.error(f"Frontend file not found: {index_path}")
            return False
        
        icon_path = os.path.join(os.path.dirname(__file__), 'img', 'icon.ico')
        window_width = utils.get_env("WINDOW_WIDTH", 400, int)
        window_height = utils.get_env("WINDOW_HEIGHT", 400, int)
        if self.is_windows:
            webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
        
        self.window = webview.create_window(
            'GLaSSIST',
            url,
            width=window_width,
            height=window_height,
            resizable=False,
            fullscreen=False,
            minimized=False,
            on_top=True,
            shadow=False,
            frameless=True,
            transparent=True,
            hidden=self.is_windows,
            focus=not self.is_windows,
            y=10
        )
        
        if self.is_windows:
            self.window.events.before_show += configure_windows_overlay
        self._overlay = (theme, size)
        self._scale_canvas = configure_classic_size(self.window, theme, size)
        if self.is_windows:
            self._overlay_loaded = False
            self.window.events.loaded += self._sync_windows_overlay_visibility

        logger.info(f"Webview window configured ({window_width}x{window_height}, hidden from taskbar)")
        return True

    def _sync_windows_overlay_visibility(self, _visible=None):
        """Sync the native overlay on animation state changes and page load."""
        # pywebview can run the loaded handler before events.loaded is set, so the load
        # handler marks the page ready itself before its first sync.
        if _visible is None:
            self._overlay_loaded = True
        if self.window and getattr(self, "_overlay_loaded", False):
            set_windows_overlay_visible(
                self.window, lambda: self.animation_server.current_state != "hidden",
            )

    def open_settings(self, icon=None, item=None):
        """Open enhanced settings window."""
        logger.info("Opening enhanced settings...")
        try:
            from flet_settings import show_flet_settings
            with self._settings_lock:
                if self._cleanup_done:
                    return
                if self.settings_window and self.settings_window.is_alive() and self.settings_window.bring_to_front():
                    return
                self.settings_window = show_flet_settings(self.animation_server, on_saved=self.reload_settings)
        except ImportError as e:
            logger.error(f"Could not import flet_settings: {e}")
            
            import tkinter as tk
            from tkinter import messagebox
            
            root = tk.Tk()
            root.withdraw()
            
            messagebox.showerror(
                "Settings Error", 
                f"Could not load the settings window.\n\n{e}"
            )
            root.destroy()
            
        except Exception as e:
            logger.exception(f"Error opening settings: {e}")
            
            import tkinter as tk
            from tkinter import messagebox
            
            root = tk.Tk()
            root.withdraw()
            
            messagebox.showerror(
                "Settings Error", 
                f"Error occurred while opening settings:\n\n{str(e)}\n\n"
                "Check application logs for details."
            )
            root.destroy()

    def _reload_overlay(self):
        theme, size = utils.get_animation_theme(), utils.get_animation_size()
        if (theme, size) == self._overlay:
            return
        path, url = overlay_page(theme, size, self.animation_server.port)
        if not path.is_file():
            raise FileNotFoundError(path)
        # A hash-only navigation doesn't re-run the theme's startup script.
        url = url.replace("#", f"?size={size}#", 1)
        if self._scale_canvas:
            self.window.events.loaded -= self._scale_canvas
        self._scale_canvas = configure_classic_size(self.window, theme, size)
        self.window.load_url(url)
        self._overlay = (theme, size)

    def reload_settings(self):
        """Apply a successful save and report changes still pending since startup."""
        current = _startup_settings()
        pending = [group for group, value in current.items() if self._startup_settings[group] != value]
        if self.multi_room_manager and current["Rooms (beta)"]:
            if self.multi_room_manager.rooms != validate_rooms(configured_room_entries()):
                pending.append("Rooms (beta)")

        self.response_text_enabled = utils.get_env_bool("HA_RESPONSE_TEXT_ENABLED", True)
        if self.connection_mode == current["Connection Mode"] == "websocket":
            if self.ha_client:
                self.ha_client.reload_on_next_connect()
            else:
                pending.append("Connection")

        threshold = utils.get_env("HA_WAKE_WORD_THRESHOLD", 0.5, float)
        detectors = self.multi_room_manager.detectors if self.multi_room_manager else [self.wake_word_detector]
        for detector in detectors:
            if detector and detector.enabled:
                detector.update_threshold(threshold)

        # Retry only a changed hotkey; one that can't be registered here won't work after a restart either.
        if utils.get_env("HA_HOTKEY", "ctrl+shift+h") != self._requested_hotkey and not self.setup_hotkey():
            pending.append("Activation Hotkey")
        i18n.init_from_env()
        self._refresh_tray_menu()
        if self.wallpaper_enabled and self.animation_server:
            try:
                self.animation_server.set_wallpaper_theme(utils.get_animation_theme())
            except (OSError, ValueError):
                logger.exception("Could not reload wallpaper animation")
                pending.append("Animation theme")
        if self.animations_enabled and self.window:
            try:
                self._reload_overlay()
            except Exception:
                logger.exception("Could not reload animation")
                pending.append("Animation theme")
        return pending

    async def process_voice_command(self, cancel_event=None):
        """Enhanced voice command processing with pipeline validation."""
        # Store references to temporary instances for cleanup
        # temp variables removed - using self.ha_client and self.audio_manager
        
        # Volume management variables
        saved_volumes = {}
        media_player_entities = []
        target_volume = None
        ha_client = None
        audio_manager = None
        
        try:
            # Load media player configuration
            entities_config = utils.get_env("HA_MEDIA_PLAYER_ENTITIES", "")
            if entities_config:
                media_player_entities = [e.strip() for e in entities_config.split(',') if e.strip()]
                target_volume = utils.get_env("HA_MEDIA_PLAYER_TARGET_VOLUME", 0.3, float)
                logger.info(f"Media player volume management enabled for {len(media_player_entities)} entities")
            
            self.animation_server.change_state("listening")
            utils.play_feedback_sound("activation")

            # Timing instrumentation: measure the dead window between the activation
            # beep and the mic actually recording (issue #49 input delay).
            import time as _timing
            _t0 = _timing.monotonic()
            logger.info("⏱️ TIMING beep +0ms (activation)")

            # Use existing instances or create temporary ones
            ha_client = self.ha_client if self.ha_client else HomeAssistantClient()
            audio_manager = self.audio_manager if self.audio_manager else AudioManager()
            
            pipeline_id = utils.get_env("HA_PIPELINE_ID")
            if pipeline_id:
                logger.info(f"Checking pipeline availability: {pipeline_id}")
            
            if not self.audio_manager:  # Only init if not already initialized
                audio_manager.init_audio()
            else:
                # No-op unless the microphone opens on demand.
                audio_manager.open_stream()

            if not await ha_client.connect():
                logger.error("Failed to connect to Home Assistant")
                self.animation_server.change_state("error", "Cannot connect to Home Assistant")
                await asyncio.sleep(5)
                self.animation_server.change_state("hidden")
                utils.play_feedback_sound("deactivation")
                return False
            
            logger.info("Connected to Home Assistant")
            logger.info(f"⏱️ TIMING connected +{(_timing.monotonic() - _t0) * 1000:.0f}ms")
            
            # Save current volumes and set target volume immediately
            if media_player_entities and not ha_client.volumes_managed:
                try:
                    logger.info("Saving current volumes and setting target volume immediately")
                    saved_volumes = await ha_client.get_multiple_volumes(media_player_entities)
                    if saved_volumes:
                        logger.info(f"Saved volumes: {saved_volumes}")
                        
                        # Set target volume for all entities immediately
                        target_settings = {entity_id: target_volume for entity_id in media_player_entities}
                        results = await ha_client.set_multiple_volumes(target_settings)
                        logger.info(f"Set target volumes: {results}")
                        ha_client.volumes_managed = True  # Mark as managed
                        ha_client.saved_volumes_for_restore = saved_volumes  # Store for restore
                    else:
                        logger.warning("Could not retrieve current volumes")
                except Exception as e:
                    logger.error(f"Error managing volumes: {e}")
            elif media_player_entities and ha_client.volumes_managed:
                logger.info("Volumes already managed by previous call")
            
            if pipeline_id and not ha_client.validate_pipeline_id(pipeline_id):
                logger.warning(f"Pipeline '{pipeline_id}' not available - using default")
                
            continue_on_question = utils.get_env("HA_CONTINUE_ON_QUESTION", "false").lower() in ("true", "1", "yes")
            keep_listening = True

            while keep_listening:
                keep_listening = False  # assume one turn unless question detected

                if not await ha_client.start_assist_pipeline(timeout_seconds=30):
                    logger.error("Failed to start Assist pipeline")
                    self.animation_server.change_state("error", "Cannot start voice assistant")
                    await asyncio.sleep(5)
                    self.animation_server.change_state("hidden")
                    utils.play_feedback_sound("deactivation")
                    return False

                logger.info("Assist pipeline started successfully")
                logger.info(f"⏱️ TIMING pipeline-ready +{(_timing.monotonic() - _t0) * 1000:.0f}ms")

                print("\n=== LISTENING ===")
                print("(Waiting for voice, speak to microphone...)")

                async def on_audio_chunk(audio_chunk):
                    self.animation_server.send_audio_data(audio_chunk)
                    success = await ha_client.send_audio_chunk(audio_chunk)
                    if not success:
                        logger.warning("Error sending audio chunk")

                async def on_audio_end():
                    logger.info("=== SWITCHING TO PROCESSING ===")
                    self.animation_server.change_state("processing")
                    utils.processing_sound_loop.start()
                    await asyncio.sleep(0.8)
                    success = await ha_client.end_audio()
                    if not success:
                        logger.warning("Error ending audio")

                logger.info(f"⏱️ TIMING record-start +{(_timing.monotonic() - _t0) * 1000:.0f}ms (dead window before mic)")
                recorded = await audio_manager.record_audio(on_audio_chunk, on_audio_end)
                if self.mic_on_demand and not continue_on_question:
                    audio_manager.close_stream()
                if recorded:
                    logger.info("Audio sent successfully")

                    logger.info("=== RECEIVING RESPONSE ===")
                    results = await ha_client.receive_response(timeout_seconds=45)
                    utils.processing_sound_loop.stop()

                    error_found = False
                    for result in results:
                        if result.get('type') == 'event':
                            event = result.get('event', {})
                            if event.get('type') == 'error':
                                error_code = event.get('data', {}).get('code', 'unknown')
                                error_message = event.get('data', {}).get('message', 'Unknown error')

                                print(f"\n=== ASSISTANT ERROR ===")
                                utils.safe_print(f"Error: {error_code} - {error_message}")
                                print("===========================\n")

                                full_error_message = f"{error_code}: {error_message}"

                                if error_code == "stt-stream-failed":
                                    full_error_message = "Speech not recognized. Try again."
                                elif error_code == "intent-failed":
                                    full_error_message = "Command not understood. Speak clearer."
                                elif error_code == "pipeline-not-found":
                                    full_error_message = "Configuration error. Check settings."
                                elif error_code == "stt-no-text-recognized":
                                    full_error_message = "No words detected. Try again."

                                self.animation_server.change_state("error", full_error_message)
                                await asyncio.sleep(5)
                                self.animation_server.change_state("hidden")
                                utils.play_feedback_sound("deactivation")

                                error_found = True
                                break

                    if not error_found:
                        response = ha_client.extract_assistant_response(results)

                        if response and response != "No response from assistant":
                            print("\n=== ASSISTANT RESPONSE ===")
                            utils.safe_print(response)
                            print("===========================\n")

                            self.animation_server.change_state("responding")

                            if self.response_text_enabled:
                                self.animation_server.send_response_text(response)

                            audio_url = ha_client.extract_audio_url(results)
                            if audio_url:
                                print("Playing voice response with FFT analysis...")
                                success = await asyncio.to_thread(
                                    utils.play_audio_from_url, audio_url, ha_client.host,
                                    self.animation_server, cancel_event=cancel_event)
                                if not success:
                                    logger.warning("Failed to play response audio")

                            if continue_on_question and response.rstrip().endswith("?"):
                                logger.info("Response ends with '?' - continuing conversation")
                                self.animation_server.change_state("listening")
                                utils.play_feedback_sound("activation")
                                keep_listening = True
                            else:
                                await asyncio.sleep(3)
                                self.animation_server.change_state("hidden")
                                utils.play_feedback_sound("deactivation")
                        else:
                            print("\nNo response from assistant or processing error.")
                            self.animation_server.change_state("error", "Assistant did not respond")
                            await asyncio.sleep(5)
                            self.animation_server.change_state("hidden")
                            utils.play_feedback_sound("deactivation")
                else:
                    logger.error("Failed to record and send audio")
                    self.animation_server.change_state("error", "Audio recording error")
                    await asyncio.sleep(5)
                    self.animation_server.change_state("hidden")
                    utils.play_feedback_sound("deactivation")
                
        except asyncio.CancelledError:
            logger.info("Voice interaction cancelled")
            self.animation_server.change_state("hidden")
            if cancel_event is not None and cancel_event.is_set():
                utils.processing_sound_loop.stop()     # it would cut the sound off in finally
                utils.play_feedback_sound("deactivation")
            raise
        except asyncio.TimeoutError:
            logger.error("Timeout during voice command processing")
            utils.processing_sound_loop.stop()
            self.animation_server.change_state("error", "Timeout - assistant not responding")
            await asyncio.sleep(5)
            self.animation_server.change_state("hidden")
            utils.play_feedback_sound("deactivation")
            
        except Exception as e:
            logger.exception(f"Error during processing: {str(e)}")
            utils.processing_sound_loop.stop()

            error_msg = str(e)
            if len(error_msg) > 80:
                error_msg = error_msg[:77] + "..."
            
            self.animation_server.change_state("error", f"Error: {error_msg}")
            await asyncio.sleep(5)
            self.animation_server.change_state("hidden")
            utils.play_feedback_sound("deactivation")
        finally:
            with self._voice_lock:
                if self._voice_task is asyncio.current_task():
                    self._voice_task = None
            utils.processing_sound_loop.stop()
            # Restore original volumes (prefer from HA client if available, fallback to local)
            volumes_to_restore = (ha_client.saved_volumes_for_restore or saved_volumes) if ha_client else []
            if volumes_to_restore and media_player_entities:
                try:
                    logger.info("Restoring original volumes")
                    results = await ha_client.set_multiple_volumes(volumes_to_restore)
                    logger.info(f"Restored volumes: {results}")
                    ha_client.volumes_managed = False  # Reset flag
                    ha_client.saved_volumes_for_restore = None  # Clear stored volumes
                except Exception as e:
                    logger.error(f"Error restoring volumes: {e}")
                    ha_client.volumes_managed = False  # Reset flag even on error
                    ha_client.saved_volumes_for_restore = None  # Clear stored volumes
            
            # Proper cleanup of temporary instances
            logger.info("Cleaning up voice command session...")
            
            # Only close temporary instances if we created them (not self instances)
            if audio_manager is not None and audio_manager is not self.audio_manager:
                try:
                    audio_manager.close_audio()
                    logger.debug("Temp audio manager closed")
                except Exception as e:
                    logger.error(f"Error closing temp audio manager: {e}")
            elif audio_manager is not None and self.mic_on_demand:
                audio_manager.close_stream()

            if ha_client is not None:
                try:
                    await ha_client.close()
                    logger.debug("HA client closed")
                except Exception as e:
                    logger.error(f"Error closing temp HA client: {e}")
            
            logger.info("Voice command session cleanup completed")

    def on_activation_hotkey(self):
        self.on_voice_command_trigger(toggle=True)

    def on_voice_command_trigger(self, *, toggle=False):
        """Callback called when user activates voice command."""
        if self.multi_room_enabled:
            if self.multi_room_manager:
                if toggle:
                    self.multi_room_manager.toggle_conversation()
                else:
                    self.multi_room_manager.start_conversation()
            return
        if self.connection_mode == "esphome":
            if self.satellite_server:
                if toggle:
                    self.satellite_server.toggle_conversation()
                else:
                    self.satellite_server.start_conversation()
            else:
                logger.warning("ESPHome mode: satellite server not running")
            return

        with self._voice_lock:
            if self._voice_cancel is not None:
                if toggle and not self._voice_cancel.is_set():
                    self._voice_cancel.set()
                    if self._voice_task is not None:
                        task = self._voice_task
                        if not task.get_loop().is_closed():
                            task.get_loop().call_soon_threadsafe(self._cancel_voice_task, task)
                return
            if self.animation_server.current_state != "hidden":
                return
            cancel_event = self._voice_cancel = threading.Event()

        async def run():
            with self._voice_lock:
                if cancel_event.is_set():
                    return
                self._voice_task = asyncio.current_task()
            await self.process_voice_command(cancel_event)

        def run_async():
            try:
                asyncio.run(run())
            except asyncio.CancelledError:
                pass
            finally:
                with self._voice_lock:
                    self._voice_task = None
                    self._voice_cancel = None

        thread = threading.Thread(target=run_async, daemon=True)
        thread.start()

    def _cancel_voice_task(self, task):
        with self._voice_lock:
            if task is self._voice_task:
                task.cancel()
    
    def hide_from_taskbar(self):
        """Apply the taskbar hints once GTK has created the Linux overlay."""
        try:
            success = hide_window_from_taskbar("GLaSSIST")
            if success:
                logger.info("Window successfully hidden from taskbar")
            return success
        except Exception as e:
            logger.exception(f"Error hiding window from taskbar: {e}")
            return False

    def trigger_voice_command(self, icon=None, item=None):
        """Trigger from tray menu."""
        logger.info("Voice command activation from tray menu")
        self.on_voice_command_trigger()
    
    def setup_hotkey(self):
        """Setup keyboard shortcut."""
        try:
            hotkey = self._requested_hotkey = utils.get_env("HA_HOTKEY", "ctrl+shift+h")
            import keyboard

            steps = keyboard.parse_hotkey_combinations(hotkey)
            if len(steps) == 1:
                combinations = {frozenset(step) for step in steps[0]}
                pressed = set()
                active = None

                def on_key(event):
                    nonlocal active
                    # Keep an ordered view of the events. keyboard's
                    # nonblocking release handler has already removed the key.
                    if event.event_type == keyboard.KEY_UP:
                        pressed.discard(event.scan_code)
                        if active is not None and event.scan_code in active:
                            active = None
                    elif event.event_type == keyboard.KEY_DOWN:
                        pressed.add(event.scan_code)
                        if active is None and (chord := frozenset(pressed)) in combinations:
                            active = chord
                            self.on_activation_hotkey()

                remove_hotkey = keyboard.hook(on_key)
            else:
                remove_hotkey = keyboard.add_hotkey(hotkey, self.on_activation_hotkey)
            if self._remove_hotkey:
                self._remove_hotkey()
            self._remove_hotkey = remove_hotkey
            self._hotkey = hotkey
            logger.info(f"Keyboard shortcut set: {hotkey}")
            
            # Add escape key to hide interface quickly
            if not self._remove_escape:
                self._remove_escape = keyboard.add_hotkey("escape", self.hide_interface)
                logger.info("ESC key set to hide interface")
            
            return True
            
        except ImportError:
            logger.warning("keyboard library not installed - run: pip install keyboard")
            return False
        except Exception as e:
            logger.error(f"Error setting up keyboard shortcut: {e}")
            return False
    
    def hide_interface(self):
        """Hide interface immediately via ESC key."""
        if self.animation_server and self.animation_server.current_state != "hidden":
            logger.info("Hiding interface via ESC key")
            self.animation_server.change_state("hidden")
    
    def toggle_window(self, icon=None, item=None):
        """Toggle window visibility."""
        if self.window_visible:
            if hasattr(webview, 'windows') and webview.windows:
                webview.windows[0].minimize()
            self.window_visible = False
            logger.info("Window hidden")
        else:
            if hasattr(webview, 'windows') and webview.windows:
                webview.windows[0].restore()
            self.window_visible = True
            logger.info("Window shown")
    
    def quit_application(self, icon=None, item=None):
        """Close application from tray menu with proper cleanup."""
        logger.info("Closing application from tray menu...")
        
        # First cleanup resources
        self.cleanup()
        
        # Stop tray icon
        if self.tray_icon:
            try:
                self.tray_icon.stop()
                logger.info("Tray icon stopped")
            except Exception as e:
                logger.error(f"Error stopping tray icon: {e}")
        
        # Close webview windows
        if hasattr(webview, 'windows') and webview.windows:
            try:
                for window in webview.windows:
                    window.destroy()
                logger.info("Webview windows closed")
            except Exception as e:
                logger.error(f"Error closing webview windows: {e}")
        
        # Give some time for cleanup to complete
        import time
        time.sleep(0.5)
        
        logger.info("Application shutdown complete")
        
        # Exit cleanly
        os._exit(0)  # Force exit without calling atexit handlers
    
    def run_tray(self):
        """Run tray icon in separate thread."""
        if not self.tray_icon:
            return
        if platform.system() == "Linux":
            # webview's GTK main loop (main thread) dispatches the AppIndicator;
            # pystray's own loop in a thread would fight over the main context
            # ("g_application_run() cannot acquire the default main context").
            try:
                self.tray_icon.run_detached()
                logger.info("System tray started (detached, GTK loop)")
            except Exception as e:
                logger.exception(f"Tray icon error: {e}")
            return
        def tray_thread():
            try:
                self.tray_icon.run()
            except Exception as e:
                logger.exception(f"Tray icon error: {e}")

        threading.Thread(target=tray_thread, daemon=True).start()
        logger.info("System tray started")
    
    def _start_esphome_mode(self):
        """Start ESPHome satellite server and continuous audio streaming loop."""
        device_name = utils.get_env("DEVICE_NAME", "GLaSSIST")
        port = utils.get_env("ESPHOME_PORT", 6053, int)
        pipeline_id = utils.get_env("HA_PIPELINE_ID")

        def on_tts_url(url: str, done_callback=None, **playback_options):
            """Play TTS audio from URL, call done_callback when finished."""
            host = utils.get_env("HA_HOST", "")

            def play():
                success = utils.play_audio_from_url(
                    url, host, self.animation_server, **playback_options)
                if done_callback:
                    try:
                        done_callback(success)
                    except Exception as e:
                        logger.error(f"done_callback error: {e}")

            threading.Thread(target=play, daemon=True).start()

        def on_tts_finished():
            logger.info("TTS playback finished")

        self.satellite_server = SatelliteServer(
            device_name=device_name,
            animation_server=self.animation_server,
            on_tts_url=on_tts_url,
            on_tts_finished=on_tts_finished,
            port=port,
            pipeline_id=pipeline_id,
        )

        self.animation_server.show_connecting("Connecting...")

        async def _run_server():
            await self.satellite_server.start()
            logger.info(f"ESPHome satellite server started on port {port}")
            # Keep server running
            while self.is_running:
                await asyncio.sleep(1)
            await self.satellite_server.stop()

        def _server_thread():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_run_server())

        threading.Thread(target=_server_thread, daemon=True, name="esphome-server").start()

        # Continuous audio streaming thread - feeds mic audio to satellite server
        def _audio_stream_thread():
            import time
            logger.info("ESPHome audio stream thread started")
            # This thread alone opens and closes the stream, so it never closes it mid-read.
            on_demand = self.mic_on_demand
            idle_since = None
            while self.is_running:
                if on_demand and self.audio_manager:
                    if self.satellite_server and self.satellite_server.mic_needed:
                        idle_since = None
                        if not self.audio_manager.stream and not self.audio_manager.open_stream():
                            time.sleep(5)
                            continue
                    elif self.audio_manager.stream:
                        # A short grace period keeps it open between follow-up runs.
                        idle_since = idle_since or time.monotonic()
                        if time.monotonic() - idle_since >= MIC_ON_DEMAND_CLOSE_DELAY:
                            self.audio_manager.close_stream()
                            idle_since = None
                if not self.audio_manager or not self.audio_manager.stream:
                    time.sleep(0.02 if on_demand else 0.1)
                    continue
                try:
                    data = self.audio_manager.read_chunk()
                    if self.satellite_server:
                        self.satellite_server.handle_audio(data)
                        if self.satellite_server.is_streaming_audio and self.animation_server:
                            self.animation_server.send_audio_data(data)
                except Exception as e:
                    logger.debug(f"Audio stream read error: {e}")
                    time.sleep(0.05)

        threading.Thread(target=_audio_stream_thread, daemon=True, name="esphome-audio").start()
        logger.info(f"ESPHome mode active - device '{device_name}', port {port}")

    def _check_updates_and_notify(self):
        """Check GitHub for a newer release and briefly show the 'update available' animation.

        ESPHome mode keeps a persistent connection (HA connects to our satellite), so we
        wait for that connection before showing the notice. WebSocket mode has no persistent
        connection, so we just show it shortly after startup once the overlay is ready.
        """
        import time
        try:
            latest = update_checker.check_for_update()
            if not latest:
                return

            # Let the overlay/webview connect before we try to animate.
            time.sleep(6)

            # In ESPHome mode, wait until Home Assistant actually connects to the satellite.
            if self.connection_mode == "esphome":
                waited = 0.0
                while waited < 90:
                    if self.satellite_server and self.satellite_server.is_connected:
                        logger.info("Update notice: HA connected to satellite")
                        break
                    time.sleep(0.5)
                    waited += 0.5

            # Don't interrupt an active interaction; only surface when idle.
            if self.animation_server and self.animation_server.current_state == "hidden":
                logger.info(f"Showing update-available animation for {latest}")
                self.animation_server.show_update(f"✨ Update available — {latest}", duration=5.0)
            else:
                logger.info("Update available but overlay busy — skipping animation")
        except Exception as e:
            logger.info(f"Update notification skipped: {e}")

    def run(self):
        """Main run method."""
        try:
            logger.info("Starting GLaSSIST Desktop...")
            self.is_running = True

            # Initialize audio manager at startup (both modes need it)
            logger.info("Initializing audio manager...")
            try:
                if not self.multi_room_enabled:
                    self.audio_manager = AudioManager()
                    self.audio_manager.init_audio(open_stream=not self.mic_on_demand)
                    if self.mic_on_demand:
                        logger.info("Microphone opens only during conversations (HA_MIC_ON_DEMAND)")
                logger.info("✅ Audio manager initialized")
            except Exception as e:
                logger.error(f"❌ Failed to initialize audio manager: {e}")
                self.audio_manager = None

            if self.connection_mode == "esphome":
                logger.info("Connection mode: ESPHome satellite")
            else:
                logger.info("Connection mode: WebSocket API")
                # Initialize HA client only for WebSocket mode
                try:
                    self.ha_client = HomeAssistantClient()
                    logger.info("✅ HA client initialized")
                except Exception as e:
                    logger.error(f"❌ Failed to initialize HA client: {e}")
                    self.ha_client = None

            self.setup_animation_server()

            if self.multi_room_enabled:
                from multi_room import MultiRoomManager
                if self.connection_mode != "esphome":
                    raise ValueError("Multi-room audio requires ESPHome connection mode")
                self.multi_room_manager = MultiRoomManager(
                    validate_rooms(configured_room_entries()), self.animation_server)
                self.multi_room_manager.start()

            # Setup conversation system (WebSocket mode only)
            if self.connection_mode != "esphome" and self.ha_client and self.audio_manager:
                if self.setup_conversation_manager():
                    # Pass app reference to conversation manager
                    self.conversation_manager._app_instance = self
                    self.setup_prompt_server()
                else:
                    logger.warning("Failed to setup conversation manager")
            elif self.connection_mode != "esphome":
                logger.warning("HA client or audio manager not initialized - conversation features disabled")
            
            # Start ESPHome satellite server after animation server is ready
            if self.connection_mode == "esphome" and self.audio_manager:
                self._start_esphome_mode()

            if self.animations_enabled and not self.setup_webview():
                logger.error("Failed to configure interface")
                return

            self.setup_hotkey()
            self.create_tray_icon()
            self.run_tray()
            self.start_wake_word_detection()
            self._refresh_tray_menu()

            logger.info("Starting interface...")

            def on_window_loaded():
                import time
                old_level = logger.level
                logger.setLevel(10)

                if self.animations_enabled and not self.is_windows:
                    logger.info("Attempting to hide window from taskbar...")
                    # The window can take longer than a couple of seconds to appear (#75).
                    for _ in range(20):
                        time.sleep(1)
                        if self.hide_from_taskbar():
                            break
                    else:
                        logger.warning("Failed to hide window from taskbar")
                logger.setLevel(old_level)

                # Open settings automatically if --settings flag was passed
                if self.open_settings_on_start:
                    logger.info("Opening settings window (--settings flag)")
                    time.sleep(1)  # Give the app a moment to fully initialize
                    self.open_settings()

            if self.open_settings_on_start or (self.animations_enabled and not self.is_windows):
                threading.Thread(target=on_window_loaded, daemon=True).start()

            # Background update check + "update available" animation (both modes)
            if utils.get_env("HA_UPDATE_CHECK", True, bool):
                threading.Thread(target=self._check_updates_and_notify, daemon=True).start()

            if self.animations_enabled:
                webview.start(debug=utils.get_env("DEBUG", False, bool))
            else:
                logger.info("Running in headless mode (animations disabled)")
                try:
                    import time
                    while True:
                        time.sleep(1)  # Keep main thread alive
                except KeyboardInterrupt:
                    logger.info("Application interrupted by user")
            
        except KeyboardInterrupt:
            logger.info("Application interrupted by user")
        except Exception as e:
            logger.exception(f"Application error: {str(e)}")
        finally:
            self.cleanup()
    
    def cleanup(self):
        """Clean up resources properly."""
        with self._settings_lock:
            if self._cleanup_done:
                return
            self._cleanup_done = True
            self.is_running = False
            settings, self.settings_window = self.settings_window, None

        logger.info("Cleaning up resources...")
        if settings:
            try:
                if settings.close(timeout=3.0):
                    logger.info("Settings window closed")
                else:
                    logger.warning("Settings window close request timed out")
            except Exception:
                logger.exception("Error closing settings window")
        for remove in (self._remove_hotkey, self._remove_escape):
            if remove:
                try:
                    remove()
                except Exception:
                    logger.exception("Error removing keyboard shortcut")
        # Stop wake word detection first
        self.stop_wake_word_detection()

        if self.multi_room_manager:
            self.multi_room_manager.stop()

        # Stop ESPHome satellite server
        if self.satellite_server:
            try:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(self.satellite_server.stop())
                loop.close()
                logger.info("ESPHome satellite server stopped")
            except Exception as e:
                logger.error(f"Error stopping satellite server: {e}")
        
        # Stop prompt server
        if hasattr(self, 'prompt_server') and self.prompt_server:
            try:
                self.prompt_server.stop()
                logger.info("Prompt server stopped")
            except Exception as e:
                logger.error(f"Error stopping prompt server: {e}")
        
        # Cancel any active conversations
        if hasattr(self, 'conversation_manager') and self.conversation_manager:
            try:
                self.conversation_manager.cancel_conversation()
                logger.info("Active conversations cancelled")
            except Exception as e:
                logger.error(f"Error cancelling conversations: {e}")

        # Close HA client connection if exists
        if hasattr(self, 'ha_client') and self.ha_client:
            try:
                # Run close in asyncio loop if one exists
                loop = None
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    # No running loop, create a new one
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    
                if loop and not loop.is_closed():
                    if loop.is_running():
                        # Schedule close for later
                        asyncio.create_task(self.ha_client.close())
                    else:
                        # Run close synchronously
                        loop.run_until_complete(self.ha_client.close())
                        
                self.ha_client = None
                logger.info("HA Client connection closed")
                
            except Exception as e:
                logger.error(f"Error closing HA client: {e}")

        # Stop animation server
        if self.animation_server:
            try:
                self.animation_server.stop()
                logger.info("Animation server stopped")
            except Exception as e:
                logger.error(f"Error stopping animation server: {e}")
        
        # Close audio manager
        if self.audio_manager:
            try:
                self.audio_manager.close_audio()
                logger.info("Audio manager closed")
            except Exception as e:
                logger.error(f"Error closing audio manager: {e}")
                
        # Cancel any remaining asyncio tasks
        try:
            # Check if there's a running event loop
            try:
                loop = asyncio.get_running_loop()
                loop_exists = True
            except RuntimeError:
                # No running loop, try to get the current one
                try:
                    loop = asyncio.get_event_loop()
                    loop_exists = not loop.is_closed()
                except RuntimeError:
                    loop_exists = False
                    loop = None
            
            if loop_exists and loop:
                pending = asyncio.all_tasks(loop)
                if pending:
                    logger.info(f"Cancelling {len(pending)} pending tasks...")
                    for task in pending:
                        if not task.done():
                            task.cancel()
                    
                    # Give tasks a moment to cancel gracefully
                    if not loop.is_running():
                        try:
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                        except Exception as e:
                            logger.error(f"Error waiting for task cancellation: {e}")
            else:
                logger.debug("No active event loop found - skipping task cancellation")
                            
        except Exception as e:
            logger.error(f"Error cancelling asyncio tasks: {e}")
            
        logger.info("Cleanup completed")


def validate_configuration():
    """Validate application configuration and return list of issues."""
    issues = []

    connection_mode = utils.get_env("CONNECTION_MODE", "websocket").lower()

    if rooms_enabled() and connection_mode != "esphome":
        issues.append("Multi-room audio requires ESPHome connection mode")

    if connection_mode == "websocket":
        host = utils.get_env("HA_HOST")
        token = utils.get_env("HA_TOKEN")

        if not host:
            issues.append("Missing Home Assistant server address (HA_HOST)")

        if not token:
            issues.append("Missing access token (HA_TOKEN)")
    
    sample_rate = utils.get_env("HA_SAMPLE_RATE", 16000, int)
    if sample_rate not in utils.VAD_SAMPLE_RATES:
        issues.append(f"Unsupported sample rate: {sample_rate}Hz (using {utils.get_capture_sample_rate()}Hz)")
    
    frame_duration = utils.get_env("HA_FRAME_DURATION_MS", 30, int)
    if frame_duration not in [10, 20, 30]:
        issues.append(f"Invalid VAD frame duration: {frame_duration}ms (allowed: 10, 20, 30)")
    
    vad_mode = utils.get_env("HA_VAD_MODE", 3, int)
    if vad_mode < 0 or vad_mode > 3:
        issues.append(f"Invalid VAD mode: {vad_mode} (allowed: 0-3)")

    sound_feedback = utils.get_env('HA_SOUND_FEEDBACK', 'true')
    if sound_feedback.lower() in ('true', '1', 'yes', 'y', 't'):
        sound_dir = os.path.join(os.path.dirname(__file__), 'sound')
        activation_sound = os.path.join(sound_dir, 'activation.wav')
        deactivation_sound = os.path.join(sound_dir, 'deactivation.wav')
        
        if not os.path.exists(activation_sound):
            issues.append(f"Missing activation sound file: {activation_sound}")
        
        if not os.path.exists(deactivation_sound):
            issues.append(f"Missing deactivation sound file: {deactivation_sound}")

    try:
        anim_port = utils.get_env("ANIMATION_PORT", DEFAULT_ANIMATION_PORT, int)
        if anim_port < 1024 or anim_port > 65535:
            issues.append(f"Invalid animation port: {anim_port} (allowed: 1024-65535)")
    except (ValueError, TypeError):
        issues.append("Animation port must be a number")
    wake_word_issues = validate_wake_word_config()
    issues.extend(wake_word_issues)
    return issues


def main():
    """Main application function with configuration validation."""
    import sys

    # Parse command line arguments
    parser = argparse.ArgumentParser(description='GLaSSIST - Voice Assistant for Home Assistant')
    parser.add_argument('--settings', action='store_true',
                        help='Open settings window automatically after starting the application')
    parser.add_argument('--preview-animation', choices=utils.ANIMATION_THEMES,
                        help=argparse.SUPPRESS)
    parser.add_argument('--preview-size', type=int, default=100, help=argparse.SUPPRESS)
    args = parser.parse_args()

    # Set UTF-8 encoding for console output on Windows
    if sys.platform == "win32":
        try:
            import locale
            sys.stdout.reconfigure(encoding='utf-8')
            sys.stderr.reconfigure(encoding='utf-8')
        except:
            # Fallback for older Python versions
            os.environ["PYTHONIOENCODING"] = "utf-8"

    if args.preview_animation:
        size = max(utils.ANIMATION_SIZE_MIN, min(utils.ANIMATION_SIZE_MAX, args.preview_size))
        play_animation_preview(args.preview_animation, size)
        return

    print("=== GLaSSIST DESKTOP ===")
    print("Starting application...")
    print("Pre-initializing audio system...")
    try:
        import pyaudio
        temp_audio = pyaudio.PyAudio()
        temp_audio.terminate()
        print("Audio system ready")
    except Exception as e:
        print(f"Audio initialization warning: {e}")
    possible_paths = [
        os.path.join(os.path.dirname(__file__), '.env'),
        os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'),
        '.env'
    ]
    
    env_found = False
    for path in possible_paths:
        if os.path.exists(path):
            abs_path = os.path.abspath(path)
            print(f"📄 USING .ENV FILE: {abs_path}")
            env_found = True
            
            with open(abs_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            lines = content.split('\n')
            filtered_lines = []
            for line in lines:
                if line.startswith('HA_TOKEN=') and len(line) > 20:
                    filtered_lines.append(f"HA_TOKEN=***HIDDEN*** (length: {len(line.split('=', 1)[1])} chars)")
                else:
                    filtered_lines.append(line)
            
            print(".ENV FILE CONTENTS:")
            print('\n'.join(filtered_lines))
            print("-" * 50)
            break
    
    if not env_found:
        print("⚠️  NO .ENV FILE - using default settings")
        print("Run application and go to 'Settings' to configure connection.")
        print("-" * 50)
    
    print("🔍 CHECKING CONFIGURATION...")
    config_issues = validate_configuration()
    
    if config_issues:
        print("⚠️  CONFIGURATION ISSUES FOUND:")
        for issue in config_issues:
            print(f"   • {issue}")
        print("\nApplication may not work correctly.")
        print("Go to 'Settings' to fix issues.")
    else:
        print("✅ Configuration looks correct")
    
    print("-" * 50)
    
    print("📋 KEY SETTINGS:")
    important_settings = {
        'HA_HOST': utils.get_env('HA_HOST', 'MISSING'),
        'HA_PIPELINE_ID': utils.get_env('HA_PIPELINE_ID', '(default)'),
        'HA_HOTKEY': utils.get_env('HA_HOTKEY', 'ctrl+shift+h'),
        'HA_VAD_MODE': utils.get_env('HA_VAD_MODE', '3'),
        'HA_SOUND_FEEDBACK': utils.get_env('HA_SOUND_FEEDBACK', 'true'),
        'HA_WAKE_WORD_ENABLED': utils.get_env('HA_WAKE_WORD_ENABLED', 'false'),
        'DEBUG': utils.get_env('DEBUG', 'false')
    }
    
    for key, value in important_settings.items():
        print(f"   {key} = {value}")

    wake_word_enabled_str = utils.get_env('HA_WAKE_WORD_ENABLED', 'false')
    if isinstance(wake_word_enabled_str, str):
        wake_word_enabled = wake_word_enabled_str.lower() in ('true', '1', 'yes', 'y', 't')
    else:
        wake_word_enabled = bool(wake_word_enabled_str)

    if wake_word_enabled:
        models = utils.get_env('HA_WAKE_WORD_MODELS', 'alexa')
        print(f"   HA_WAKE_WORD_MODELS = {models}")
        print(f"   HA_WAKE_WORD_THRESHOLD = {utils.get_env('HA_WAKE_WORD_THRESHOLD', '0.5')}")
        
    token_length = len(utils.get_env('HA_TOKEN', ''))
    if token_length > 0:
        print(f"   HA_TOKEN = ***HIDDEN*** ({token_length} chars)")
    else:
        print(f"   HA_TOKEN = MISSING")
    
    print("=" * 50)

    app = HAAssistApp(open_settings_on_start=args.settings)
    app.run()
    os._exit(0)


if __name__ == "__main__":
    main()

