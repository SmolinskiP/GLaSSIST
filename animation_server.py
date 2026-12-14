"""
WebSocket server for communication with Three.js animation.
"""
import asyncio
import json
import threading
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit
import websockets
from websockets.datastructures import Headers
from websockets.http11 import Response
import numpy as np
from typing import Dict, List, Optional
import utils
import i18n
from wallpaper_themes import (
    WALLPAPER_EVENTS, WALLPAPER_PREFIX, WALLPAPER_THEMES, export_theme, resolve_wallpaper_theme,
)

logger = utils.setup_logger()

DEFAULT_ANIMATION_PORT = 8765
WALLPAPER_STATES = {"listening", "processing", "responding", "error"}
WALLPAPER_SEND_TIMEOUT = 2.0

class AnimationServer:
    def __init__(self, port: int = DEFAULT_ANIMATION_PORT, *, host: str = "localhost",
                 overlay_enabled: bool = True, wallpaper_theme: Optional[str] = None):
        self.port = port
        self.host = host
        self.started = threading.Event()
        self.clients: set = set()
        self.overlay_enabled = overlay_enabled
        self.wallpaper_manifest = (
            resolve_wallpaper_theme(wallpaper_theme) if wallpaper_theme else None
        )
        self.wallpaper_clients = {}
        self.server = None
        self.loop = None
        self.thread = None
        self.current_state = "hidden"
        self.current_state_message = ""
        # The reply of the current turn, for a wallpaper that connects while it is shown.
        self.current_reply = ""
        self.audio_data_buffer = []
        self.window_visibility_callback = None

    def set_window_visibility_callback(self, callback):
        """Callback(visible: bool) fired on state changes (Linux overlay map/unmap)."""
        self.window_visibility_callback = callback
        
    def start(self):
        self.thread = threading.Thread(target=self._run_server, daemon=True)
        self.thread.start()
        logger.info(f"Animation server starting on port {self.port}")
    
    def _run_server(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        
        try:
            self.loop.run_until_complete(self._start_websocket_server())
            self.loop.call_soon(self.started.set)
            logger.info(f"Animation server running at ws://{self.host}:{self.port}")
            self.loop.run_forever()
        except Exception as e:
            logger.exception(f"Animation server error: {e}")
        finally:
            try:
                if self.server:
                    self.loop.run_until_complete(self._close_server())
            finally:
                self.loop.close()

    async def _close_server(self):
        """Close sockets and drain callbacks on the thread that owns the loop."""
        self.server.close()
        try:
            await asyncio.wait_for(self.server.wait_closed(), timeout=2)
        except asyncio.TimeoutError:
            logger.warning("Animation clients did not disconnect in time")
        pending = asyncio.all_tasks() - {asyncio.current_task()}
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    
    async def _start_websocket_server(self):
        self.server = await websockets.serve(
            self._handle_client, 
            self.host,
            self.port,
            process_request=self._wallpaper_request,
            ping_interval=None,
            ping_timeout=None
        )
        if self.port == 0:
            self.port = self.server.sockets[0].getsockname()[1]
    
    async def _handle_client(self, websocket):
        if self.wallpaper_manifest and urlsplit(websocket.request.path).path == WALLPAPER_EVENTS:
            await self._handle_wallpaper_client(websocket)
            return
        logger.info(f"New animation client connected: {websocket.remote_address}")
        self.clients.add(websocket)
        
        try:
            init_msg = {"type": "state_change", "state": self.current_state}
            if self.current_state_message:
                if self.current_state in ("error",):
                    init_msg["errorMessage"] = self.current_state_message
                else:
                    init_msg["successMessage"] = self.current_state_message
            await self._send_to_client(websocket, init_msg)
            
            async for message in websocket:
                try:
                    data = json.loads(message)
                    await self._handle_message(websocket, data)
                except json.JSONDecodeError:
                    logger.warning(f"Invalid JSON message: {message}")
                    
        except websockets.exceptions.ConnectionClosed:
            logger.info("Animation client disconnected")
        except Exception as e:
            logger.exception(f"Error handling animation client: {e}")
        finally:
            self.clients.discard(websocket)

    def _wallpaper_request(self, connection, request):
        """Serve the wallpaper documents or admit a local wallpaper subscriber."""
        url = urlsplit(request.path)
        path = url.path
        if not path.startswith(WALLPAPER_PREFIX + "/"):
            if self.overlay_enabled:
                return None
            return connection.respond(HTTPStatus.NOT_FOUND, "Overlay disabled")
        if self.wallpaper_manifest is None:
            return connection.respond(HTTPStatus.NOT_FOUND, "Wallpaper integration disabled")
        if path == WALLPAPER_EVENTS:
            if request.headers.get("Origin") in (None, "null", "file://"):
                return None
            return connection.respond(HTTPStatus.FORBIDDEN, "Local wallpaper required")
        if path.startswith(WALLPAPER_THEMES):
            try:
                manifest, document = export_theme(path[len(WALLPAPER_THEMES):])
            except (OSError, ValueError):
                return connection.respond(HTTPStatus.NOT_FOUND, "Theme unavailable")
            versions = parse_qs(url.query).get("v")
            if versions is not None and versions != [manifest["version"]]:
                return connection.respond(HTTPStatus.NOT_FOUND, "Theme version unavailable")
            return Response(200, "OK", Headers({
                "Content-Type": "text/html; charset=utf-8",
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-cache",
                "Content-Length": str(len(document)),
                "X-Content-Type-Options": "nosniff",
            }), document)
        return connection.respond(HTTPStatus.NOT_FOUND, "Unknown wallpaper resource")

    async def _handle_wallpaper_client(self, websocket):
        """Send a snapshot and listen for disconnects on the read-only channel."""
        query = parse_qs(urlsplit(websocket.request.path).query)
        show_text = query.get("text") == ["1"]
        self.wallpaper_clients[websocket] = show_text
        try:
            await self._send_to_client(
                websocket, {"type": "theme_change", **self.wallpaper_manifest},
            )
            await self._send_to_client(websocket, self._wallpaper_state_packet(
                self.current_state, self.current_state_message if show_text else None,
            ))
            if show_text and self.current_reply and self.current_state != "hidden":
                await self._send_to_client(
                    websocket, {"type": "response_text", "text": self.current_reply},
                )
            async for _ in websocket:
                await websocket.close(code=1008, reason="Wallpaper channel is read-only")
                break
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self.wallpaper_clients.pop(websocket, None)

    @staticmethod
    def _wallpaper_state_packet(state: str, error_message: Optional[str] = None) -> Dict:
        """Forward conversation states and attach error text for subscribers that want it."""
        packet = {"type": "state_change", "state": state if state in WALLPAPER_STATES else "hidden"}
        if state == "error" and error_message:
            packet["errorMessage"] = error_message
        return packet

    def set_wallpaper_theme(self, theme: str):
        """Publish the active theme when its exported animation changes."""
        manifest = resolve_wallpaper_theme(theme)
        if manifest != self.wallpaper_manifest:
            self.wallpaper_manifest = manifest
            self._safe_broadcast({"type": "theme_change", **manifest})

    async def _broadcast_wallpaper(self, data: Dict):
        """Send only the fields that the wallpaper uses, to all wallpapers at once."""
        kind = data["type"]
        sends = []
        for client, show_text in tuple(self.wallpaper_clients.items()):
            if kind == "response_text" and not show_text:
                continue
            packet = data
            if kind == "state_change":
                packet = self._wallpaper_state_packet(
                    data["state"], data.get("errorMessage") if show_text else None,
                )
            sends.append(self._send_to_wallpaper(client, packet))
        await asyncio.gather(*sends)

    async def _send_to_wallpaper(self, client, packet: Dict):
        """A wallpaper that stops reading is dropped instead of holding up the others."""
        try:
            await asyncio.wait_for(self._send_to_client(client, packet), WALLPAPER_SEND_TIMEOUT)
        except (websockets.exceptions.ConnectionClosed, asyncio.TimeoutError):
            if self.wallpaper_clients.pop(client, None) is not None:
                asyncio.ensure_future(client.close(code=1013, reason="Wallpaper too slow"))
    
    async def _handle_message(self, websocket, data: Dict):
        msg_type = data.get("type")
        
        if msg_type == "ping":
            await self._send_to_client(websocket, {"type": "pong"})
        elif msg_type == "ready":
            logger.info("Animation client ready")
        elif msg_type == "activate_voice_command":
            if self.current_state == "hidden":
                logger.info("Received voice command activation request from frontend")
                if hasattr(self, 'voice_command_callback') and self.voice_command_callback:
                    self.voice_command_callback()
            else:
                logger.info(f"Ignoring activation - app is in state: {self.current_state}")
        else:
            logger.warning(f"Unknown message type: {msg_type}")
    
    def set_voice_command_callback(self, callback):
        self.voice_command_callback = callback
    
    async def _send_to_client(self, client, data: Dict):
        await client.send(json.dumps(data))
    
    async def _broadcast(self, data: Dict):
        # Wallpapers and the desktop overlay are served side by side, so neither waits for the other.
        overlay = data.get("type") != "theme_change" and self.clients
        await asyncio.gather(
            *([self._broadcast_wallpaper(data)] if self.wallpaper_clients else []),
            *([self._broadcast_overlay(data)] if overlay else []),
        )

    async def _broadcast_overlay(self, data: Dict):
        disconnected = set()
        
        for client in self.clients.copy():
            try:
                await self._send_to_client(client, data)
            except websockets.exceptions.ConnectionClosed:
                disconnected.add(client)
            except Exception as e:
                logger.error(f"Broadcast error to client: {e}")
                disconnected.add(client)
        
        self.clients -= disconnected
    
    def _safe_broadcast(self, data: Dict):
        """Thread-safe broadcast - call from main thread"""
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(self._broadcast(data), self.loop)
    
    def change_state(self, new_state: str, error_message: str = None, success_message: str = None, **kwargs):
        if new_state == self.current_state and not error_message and not success_message:
            return
            
        logger.info(f"Animation state change: {self.current_state} -> {new_state}")
        if error_message:
            logger.info(f"Error message: {error_message}")
        if success_message:
            logger.info(f"Success message: {success_message}")
        
        self.current_state = new_state
        self.current_state_message = success_message or error_message or ""
        if new_state in ("hidden", "listening"):
            self.current_reply = ""

        message = {
            "type": "state_change",
            "state": new_state,
            "timestamp": utils.get_timestamp(),
            **kwargs
        }

        if error_message:
            message["errorMessage"] = error_message

        if success_message:
            message["successMessage"] = success_message

        self._safe_broadcast(message)

        if self.window_visibility_callback:
            try:
                self.window_visibility_callback(new_state != "hidden")
            except Exception as e:
                logger.error(f"Window visibility callback failed: {e}")
    
    def show_success(self, message: str = "Success", duration: float = 3.0):
        """Show success animation for specified time."""
        self.change_state("success", success_message=i18n.t(message))
        
        import threading
        import time
        
        def hide_after_delay():
            time.sleep(duration)
            if self.current_state == "success":
                self.change_state("hidden")
        
        threading.Thread(target=hide_after_delay, daemon=True).start()
    
    def show_connecting(self, message: str = "Connecting..."):
        """Show connecting animation (persistent, no auto-hide)."""
        self.change_state("connecting", success_message=i18n.t(message))

    def show_update(self, message: str = "Update available", duration: float = 5.0):
        """Show the 'update available' animation for a specified time."""
        self.change_state("update", success_message=i18n.t(message))

        import threading
        import time

        def hide_after_delay():
            time.sleep(duration)
            if self.current_state == "update":
                self.change_state("hidden")

        threading.Thread(target=hide_after_delay, daemon=True).start()

    def show_error(self, message: str = "Error", duration: float = 5.0):
        """Show error animation for specified time."""
        self.change_state("error", error_message=i18n.t(message))
        
        import threading
        import time
        
        def hide_after_delay():
            time.sleep(duration)
            if self.current_state == "error":
                self.change_state("hidden")
        
        threading.Thread(target=hide_after_delay, daemon=True).start()
    
    def send_audio_data(self, audio_chunk: bytes, sample_rate: int = 16000):
        try:
            audio_array = np.frombuffer(audio_chunk, dtype=np.int16)
            if not audio_array.size:
                return
            rms = np.sqrt(np.mean(np.square(audio_array, dtype=np.float64))) / 32768
            
            # FFT analysis
            fft = np.fft.fft(audio_array)
            fft_mag = np.abs(fft)
            
            # Take only the first half (real frequencies)
            fft_mag = fft_mag[:len(fft_mag)//2]
            
            # Normalize and simplify to 32 bins for performance
            if len(fft_mag) > 32:
                bins = np.array_split(fft_mag, 32)
                fft_simplified = [float(np.mean(bin_data)) for bin_data in bins]
            else:
                fft_simplified = fft_mag.tolist()
            
            # Normalize to 0-1 range
            max_val = max(fft_simplified) if fft_simplified else 1
            if max_val > 0:
                fft_normalized = [val / max_val for val in fft_simplified]
            else:
                fft_normalized = fft_simplified
            
            message = {
                "type": "audio_data",
                "fft": fft_normalized,
                "rms": float(rms),
                "timestamp": utils.get_timestamp()
            }
            
            self._safe_broadcast(message)
            
        except Exception as e:
            logger.error(f"Error processing audio FFT: {e}")
    
    def send_response_text(self, text: str):
        """Send response text to frontend for display."""
        logger.info(f"Sending response text: {text}")
        self.current_reply = text
        
        message = {
            "type": "response_text",
            "text": text,
            "timestamp": utils.get_timestamp()
        }
        
        self._safe_broadcast(message)
    
    def stop(self):
        """Stop animation server with proper cleanup."""
        logger.info("Stopping animation server...")
        
        try:
            # Stop the event loop
            if self.loop and not self.loop.is_closed():
                if self.loop.is_running():
                    self.loop.call_soon_threadsafe(self.loop.stop)
                
        except Exception as e:
            logger.error(f"Error stopping animation server loop: {e}")
        
        # Wait for thread to finish
        if self.thread and self.thread.is_alive():
            try:
                self.thread.join(timeout=3)
                if self.thread.is_alive():
                    logger.warning("Animation server thread didn't stop gracefully")
            except Exception as e:
                logger.error(f"Error joining animation server thread: {e}")
        
        logger.info("Animation server stopped")
