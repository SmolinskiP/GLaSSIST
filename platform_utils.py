"""
Cross-platform utility functions for GLaSSIST.
"""
import os
import sys
import platform
import subprocess
import logging
from pathlib import Path

logger = logging.getLogger('haassist')

def check_linux_dependencies():
    """Check if all required Linux dependencies are available."""
    if platform.system() != "Linux":
        return True

    missing = []

    # Check GTK/WebKit for webview
    try:
        import gi
        gi.require_version('Gtk', '3.0')

        # Try WebKit2 4.1 first (newer), then fall back to 4.0
        try:
            gi.require_version('WebKit2', '4.1')
        except ValueError:
            try:
                gi.require_version('WebKit2', '4.0')
            except ValueError:
                missing.append("gir1.2-webkit2-4.0 or gir1.2-webkit2-4.1")

        from gi.repository import Gtk, WebKit2
    except ImportError:
        missing.append("python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.0/4.1")
    except ValueError as e:
        logger.warning(f"GTK/WebKit version error: {e}")
        missing.append("gir1.2-gtk-3.0, gir1.2-webkit2-4.0 or gir1.2-webkit2-4.1")
    
    # Check audio
    try:
        import pyaudio
        # Quick test
        audio = pyaudio.PyAudio()
        audio.terminate()
    except ImportError:
        missing.append("python3-pyaudio, portaudio19-dev")
    except Exception:
        logger.warning("Audio system may not work properly")
    
    if missing:
        print("❌ Missing Linux dependencies:")
        for dep in missing:
            print(f"   • {dep}")
        print("\nInstall with:")
        print("# For Ubuntu 22.04 and older:")
        print("sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.0 python3-pyaudio portaudio19-dev")
        print("\n# For Ubuntu 24.04+ / Debian 13+:")
        print("sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 python3-pyaudio portaudio19-dev")
        print("\nor run: ./install-linux.sh")
        return False
    
    return True

def get_icon_path():
    """Get appropriate icon path for current platform."""
    base_path = Path(__file__).parent / 'img'
    
    if platform.system() == "Windows":
        ico_path = base_path / 'icon.ico'
        if ico_path.exists():
            return str(ico_path)
    
    # Linux/macOS prefer PNG
    png_path = base_path / 'icon.png'
    if png_path.exists():
        return str(png_path)
    
    # Fallback to ICO if PNG doesn't exist
    ico_path = base_path / 'icon.ico'
    if ico_path.exists():
        return str(ico_path)
    
    return None

def guard_webview2_cleanup(window):
    """Backport pywebview's WebView2 shutdown exception handling to 5.4 (#64)."""
    browser = getattr(window.native, "browser", None)
    clear_user_data = getattr(browser, "clear_user_data", None)
    if clear_user_data is None:
        return

    def clear_user_data_safely():
        try:
            clear_user_data()
        except Exception as exc:
            # Windows can tear down WebView2 before WinForms closes the window.
            logger.warning("WebView2 cleanup failed: %s", exc)

    browser.clear_user_data = clear_user_data_safely


def configure_windows_overlay(window):
    """Position the click-through overlay before WinForms first shows it."""
    import ctypes
    from ctypes import wintypes
    from System.Windows.Forms import FormStartPosition, Screen

    guard_webview2_cleanup(window)
    form = window.native
    area = Screen.PrimaryScreen.WorkingArea
    form.StartPosition = FormStartPosition.Manual
    form.Left = area.Left + max(0, (area.Width - form.Width) // 2)
    form.Top = area.Top + max(0, area.Height - form.Height)

    hwnd = wintypes.HWND(form.Handle.ToInt64())
    user32 = ctypes.windll.user32
    extended_style = -20
    app_window, tool_window, click_through, no_activate = 0x40000, 0x80, 0x20, 0x08000000
    style = user32.GetWindowLongW(hwnd, extended_style)
    user32.SetWindowLongW(
        hwnd, extended_style, (style & ~app_window) | tool_window | click_through | no_activate,
    )


def set_windows_overlay_visible(window, should_show):
    """Apply the latest visibility on the WinForms thread without activating the window."""
    from System import Action

    form = window.native
    if form is None or form.IsDisposed or not form.IsHandleCreated:
        return

    def apply():
        if form.IsDisposed:
            return
        visible = should_show()
        if visible != form.Visible:
            if visible:
                form.Show()
            else:
                form.Hide()

    try:
        form.BeginInvoke(Action(apply))
    except Exception:
        if not (form.IsDisposed or window.events.closed.is_set()):
            logger.exception("Could not change Windows overlay visibility")


def hide_window_from_taskbar(window_title="GLaSSIST"):
    """Apply taskbar hints to the Linux overlay after GTK creates its window."""
    if platform.system() == "Linux":
        return _hide_from_taskbar_linux(window_title)
    return False

def _hide_from_taskbar_linux(window_title):
    """Linux-specific taskbar hiding + click-through, GTK first (works in Flatpak)."""
    if _setup_gtk_overlay_window_linux(window_title):
        return True
    try:
        # Try wmctrl first
        result = subprocess.run(
            ['wmctrl', '-r', window_title, '-b', 'add,skip_taskbar'], 
            capture_output=True, 
            check=True
        )
        logger.info("Window hidden from taskbar (wmctrl)")
        return True
        
    except (subprocess.CalledProcessError, FileNotFoundError):
        try:
            # Fallback to xdotool
            result = subprocess.run(
                ['xdotool', 'search', '--name', window_title], 
                capture_output=True, 
                text=True, 
                check=True
            )
            
            if result.stdout.strip():
                window_ids = result.stdout.strip().split('\n')
                for window_id in window_ids:
                    subprocess.run(['xdotool', 'set_window', '--class', 'skip_taskbar', window_id])
                logger.info("Window hidden from taskbar (xdotool)")
                return True
                
        except (subprocess.CalledProcessError, FileNotFoundError):
            logger.warning("Neither wmctrl nor xdotool available - window will appear in taskbar")
            logger.info("Install with: sudo apt install wmctrl xdotool")
    
    return False

def _apply_overlay_hints(win):
    """Overlay hints for the animation window: skip taskbar/pager, keep above,
    bottom-center placement (like Windows) and click-through input region."""
    import cairo

    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_keep_above(True)
    # Bottom-center, like the Windows overlay placement
    display = win.get_display()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    if monitor is not None:
        geo = monitor.get_geometry()
        w, h = win.get_size()
        win.move(geo.x + (geo.width - w) // 2,
                 geo.y + geo.height - h - 40)
    gdk_win = win.get_window()
    if gdk_win is not None:
        # Empty input region -> clicks fall through to windows below
        gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

def _setup_gtk_overlay_window_linux(window_title):
    """
    Make the pywebview GTK window behave like the Windows overlay:
    skip taskbar/pager and let mouse clicks pass through (empty input region).
    Runs on the GTK main loop; no wmctrl/xdotool needed, so it works in Flatpak.
    """
    try:
        import threading
        import gi
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk, GLib
    except (ImportError, ValueError) as e:
        logger.debug(f"GTK not available for overlay setup: {e}")
        return False

    done = threading.Event()
    applied = []

    def apply():
        try:
            for win in Gtk.Window.list_toplevels():
                if win.get_title() == window_title:
                    _apply_overlay_hints(win)
                    applied.append(win.get_title())
        except Exception as e:
            logger.error(f"GTK overlay setup failed: {e}")
        finally:
            done.set()
        return False

    GLib.idle_add(apply)
    done.wait(timeout=5)
    if applied:
        logger.info("Window hidden from taskbar and set click-through (GTK)")
        return True
    return False

def set_overlay_window_visible(window_title, visible):
    """
    Map/unmap the overlay window on state changes (Linux only).

    WebKitGTK suspends JS event dispatch for an unfocused, click-through
    window, so the frontend cannot be trusted to clear its own last frame -
    hiding the whole window on the 'hidden' state is the reliable way to make
    the overlay disappear.
    """
    if platform.system() != "Linux":
        return False
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk, GLib
    except (ImportError, ValueError):
        return False

    def apply():
        try:
            for win in Gtk.Window.list_toplevels():
                if win.get_title() == window_title:
                    if visible:
                        win.show()
                        _apply_overlay_hints(win)
                    else:
                        win.hide()
        except Exception as e:
            logger.error(f"Overlay visibility change failed: {e}")
        return False

    GLib.idle_add(apply)
    return True

def open_file_manager(path):
    """Open file manager at specified path - cross-platform."""
    try:
        import locale
        system_encoding = locale.getpreferredencoding()
        
        if platform.system() == "Windows":
            # On Windows, use CREATE_NO_WINDOW to avoid console pop-ups
            subprocess.run(['explorer', str(path)], 
                          creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0,
                          encoding=system_encoding)
        elif platform.system() == "Darwin":  # macOS
            subprocess.run(['open', str(path)], encoding=system_encoding)
        else:  # Linux
            subprocess.run(['xdg-open', str(path)], encoding=system_encoding)
        return True
    except UnicodeEncodeError as e:
        logger.error(f"Unicode error opening path {path}: {e}")
        return False
    except Exception as e:
        logger.error(f"Failed to open file manager: {e}")
        return False

def is_flatpak():
    """Return True when running inside a Flatpak sandbox."""
    return bool(os.environ.get('FLATPAK_ID'))

def get_config_dir():
    """
    Directory holding the .env file. App directory normally;
    XDG config dir inside Flatpak (where /app is read-only).
    """
    if is_flatpak():
        base = os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config'))
        path = Path(base) / 'glasssist'
        path.mkdir(parents=True, exist_ok=True)
        return path
    return Path(__file__).parent

def get_env_file_path():
    """Full path to the .env file."""
    return get_config_dir() / '.env'

def get_user_sound_dir():
    """
    Writable directory for user-provided sound files inside Flatpak.
    Returns None outside the sandbox (users edit the app's sound/ folder directly).
    """
    if not is_flatpak():
        return None
    base = os.environ.get('XDG_DATA_HOME', os.path.expanduser('~/.local/share'))
    path = Path(base) / 'glasssist' / 'sound'
    path.mkdir(parents=True, exist_ok=True)
    return path

def check_wake_word_noise_suppression():
    """Check if noise suppression is available for wake word detection."""
    if platform.system() == "Windows":
        # Disabled on Windows due to compatibility issues
        return False
    
    try:
        import speexdsp_ns
        return True
    except ImportError:
        logger.info("Noise suppression not available (install: pip install speexdsp-ns)")
        return False
