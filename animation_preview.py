"""Play a short overlay preview using an isolated local animation server."""

import asyncio
import os
from pathlib import Path
import platform
import time

import numpy as np
import webview

from animation_server import AnimationServer
import i18n
from platform_utils import guard_webview2_cleanup, hide_window_from_taskbar
import utils


def overlay_page(theme, size, port):
    """Return the theme's asset path and the URL used by pywebview."""
    filename = "index.html" if theme == "classic" else f"{theme}.html"
    path = Path(__file__).with_name("frontend") / filename
    url = f"{path}#animation_port={port}"
    if theme != "classic" and size != 100:
        url += f"&animation_size={size}"
    return path, url


def configure_classic_size(window, theme, size):
    """Scale the classic canvas after the original page has loaded."""
    if theme == "classic" and size != 100:
        def scale_canvas(window):
            window.load_css(f"#canvas {{ transform: scale({size / 100}); }}")

        window.events.loaded += scale_canvas


def _configure_windows_preview(window):
    """Set up the click-through preview before WinForms first shows it."""
    import ctypes
    from ctypes import wintypes

    from System.Windows.Forms import FormStartPosition, Screen

    guard_webview2_cleanup(window)
    form = window.native
    area = Screen.PrimaryScreen.WorkingArea
    form.StartPosition = FormStartPosition.Manual
    form.Left = area.Left + max(0, (area.Width - form.Width) // 2)
    form.Top = area.Top + max(0, area.Height - form.Height)

    # Keep WinForms' existing layered-window settings. Changing the layer or
    # hiding and resizing an already visible WebView2 can expose its backing surface.
    hwnd = wintypes.HWND(form.Handle.ToInt64())
    user32 = ctypes.windll.user32
    GWL_EXSTYLE = -20
    WS_EX_APPWINDOW = 0x00040000
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_TRANSPARENT = 0x00000020
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd, GWL_EXSTYLE, (style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT,
    )


def play_animation_preview(theme, size):
    """Open and automatically close a standalone animation preview."""
    is_windows = platform.system() == "Windows"
    if is_windows:
        # Set the alpha before WebView2 creates its first backing surface.
        os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "00000000"

    server = AnimationServer(port=0, host="127.0.0.1")
    server.start()
    errors = []
    try:
        if not server.started.wait(timeout=5):
            raise RuntimeError("The animation preview server could not start.")

        _, url = overlay_page(theme, size, server.port)
        title = i18n.t("Animation preview")
        window = webview.create_window(
            title, url,
            width=utils.get_env("WINDOW_WIDTH", 400, int),
            height=utils.get_env("WINDOW_HEIGHT", 400, int),
            transparent=True, frameless=True, shadow=False, resizable=False,
            on_top=True, focus=False,
        )
        if is_windows:
            window.events.before_show += _configure_windows_preview
        configure_classic_size(window, theme, size)

        def play():
            try:
                _play_sequence(window, server, None if is_windows else title)
            except Exception as error:
                errors.append(error)
            finally:
                if not window.events.closed.is_set():
                    window.destroy()

        webview.start(play, gui="edgechromium" if is_windows else None)
        if errors:
            raise errors[0]
    finally:
        try:
            if server.server and server.loop.is_running():
                server.loop.call_soon_threadsafe(server.server.close)
                asyncio.run_coroutine_threadsafe(server.server.wait_closed(), server.loop).result(3)
        finally:
            server.stop()


def _play_sequence(window, server, taskbar_title):
    """Feed preview states and synthetic audio after the webview connects."""
    closed = window.events.closed
    start_deadline = time.monotonic() + 15
    while not (window.events.loaded.is_set() and server.clients):
        if closed.wait(0.05):
            return
        if time.monotonic() >= start_deadline:
            raise RuntimeError("The animation preview could not load.")

    window.load_css("html, body { background: transparent !important; color-scheme: normal; }")
    if taskbar_title is not None:
        hide_window_from_taskbar(taskbar_title)
    sample_rate = 16000
    frame_interval = 0.04
    samples = np.arange(int(sample_rate * frame_interval)) / sample_rate
    for state, seconds, message in (
        ("connecting", 0.7, "Starting preview…"),
        ("listening", 1.3, None),
        ("processing", 0.9, None),
        ("responding", 1.5, None),
        ("success", 0.9, "Preview complete"),
    ):
        server.change_state(state, success_message=i18n.t(message) if message else None)
        if state == "responding":
            server.send_response_text(i18n.t("This is an animation preview."))

        if state in ("listening", "responding"):
            frequency = 510 if state == "listening" else 760
            for frame in range(round(seconds / frame_interval)):
                elapsed = frame * frame_interval
                envelope = max(0, np.sin(2 * np.pi * 2.4 * elapsed)) ** 1.6
                phase = (samples + elapsed) * (2 * np.pi * frequency)
                wave = 0.72 * np.sin(phase) + 0.28 * np.sin(phase * 2.7)
                audio = (wave * (800 + 9000 * envelope)).astype(np.int16)
                server.send_audio_data(audio.tobytes(), sample_rate)
                if closed.wait(frame_interval):
                    return
        elif closed.wait(seconds):
            return

    server.change_state("hidden")
    closed.wait(0.25)
