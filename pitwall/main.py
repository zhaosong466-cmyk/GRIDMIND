"""GRIDMIND desktop companion entry point.

Serves the local UI, receives F1 25 telemetry over UDP (or an explicitly
labelled simulation), runs the engineer/voice service and opens a dedicated
app window. All process data, cache and logs stay inside this workspace.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import http.client
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from . import APP_NAME, __version__
from .audio.engine import AudioEngine
from .assets import AssetError, AUDIO_SLOTS, BRANDING_SLOTS, branding_state, detect_image_mime, save_audio_slot, save_branding_slot
from .career import CareerError, CareerStore, CareerValidationError
from .config import CACHE_DIR, CONFIG_PATH, CUSTOM_AUDIO_DIR, CUSTOM_BRANDING_DIR, DATA_DIR, LOG_DIR, STATIC_DIR, Config
from .history import ConversationStore, register_history_routes
from .service import EngineerService, _TRACK_NAMES
from .strategy import StrategyStore, register_strategy_routes
from .styles import get_style
from .telemetry.parser import parse_packet
from .telemetry.simulation import DemoSimulation
from .telemetry.state import RaceState
from .vision import VisionError, VisionService
from .vision_prompts import PROMPT_DEFAULTS

LOG = logging.getLogger("gridmind")


class _ObservedStrategyStore(StrategyStore):
    """Thin integration wrapper: emits save notifications without touching module internals."""

    def __init__(self, *, root: Path | None = None, event_sink: Any = None, on_saved: Any = None) -> None:
        self._on_saved_callback = on_saved
        super().__init__(root=root, event_sink=event_sink)

    def save(self, total_laps: Any = None, plans: Any = None) -> dict[str, Any]:
        result = super().save(total_laps, plans)
        callback = self._on_saved_callback
        if callable(callback):
            try:
                callback(result)
            except Exception:
                LOG.exception("策略保存通知回调失败")
        return result


def _existing_gridmind_url(host: str, port: int) -> str | None:
    """Return local URL when a healthy GRIDMIND instance already owns host:port."""
    if not port:
        return None
    target_host = str(host or "127.0.0.1").strip()
    if target_host in {"", "0.0.0.0", "::", "::0", "[::]"}:
        target_host = "127.0.0.1"
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(target_host, int(port), timeout=1.0)
        conn.request("GET", "/api/state", headers={"Accept": "application/json"})
        response = conn.getresponse()
        body = response.read(131072)
        if response.status != 200:
            return None
        data = json.loads(body.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and str((data.get("app") or {}).get("name") or "") == APP_NAME:
            return f"http://{target_host}:{int(port)}/"
    except Exception:
        return None
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
    return None


# --------------------------------------------------------------------------- UDP
class _UDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, receiver: "TelemetryReceiver") -> None:
        self.receiver = receiver

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.receiver._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        LOG.warning("UDP socket error: %s", type(exc).__name__)


class TelemetryReceiver:
    def __init__(self, service: EngineerService, loop: asyncio.AbstractEventLoop, host: str, port: int) -> None:
        self.service = service
        self.loop = loop
        self.host = host
        self.port = port
        self._transport: asyncio.DatagramTransport | None = None
        self._valid = 0
        self._invalid = 0
        self._times: list[float] = []
        self._last_stats_push = 0.0
        self._started_at = 0.0
        self.last_error: str | None = None

    async def start(self) -> bool:
        try:
            transport, _ = await self.loop.create_datagram_endpoint(
                lambda: _UDPProtocol(self), local_addr=(self.host, int(self.port)),
            )
            self._transport = transport
            self._started_at = time.monotonic()
            self.last_error = None
            self._push_stats(force=True)
            return True
        except Exception as exc:  # noqa: BLE001
            self._transport = None
            self.last_error = f"无法监听 {self.host}:{self.port}：{exc}"
            LOG.warning("UDP bind failed: %s", self.last_error)
            self.service.update_udp_info({
                "udp_listening": False, "udp_host": self.host, "udp_port": self.port,
                "packets_received": self._valid, "packets_invalid": self._invalid, "packet_hz": 0.0,
                "error": self.last_error,
            })
            return False

    async def stop(self) -> None:
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()
        self.service.update_udp_info({"udp_listening": False, "packet_hz": 0.0})

    def _on_datagram(self, data: bytes) -> None:
        # Runs on the event-loop thread, so RaceState and service bookkeeping need no locking.
        now = time.monotonic()
        self._times.append(now)
        parsed = parse_packet(data)
        if parsed is None:
            self._invalid += 1
            self._push_stats()
            return
        self._valid += 1
        self.service.consume_parsed_packet(parsed)
        self._push_stats()

    def _push_stats(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_stats_push < 0.2:
            return
        self._last_stats_push = now
        cutoff = now - 3.0
        if len(self._times) > 4096:
            self._times = self._times[-2048:]
        self._times = [t for t in self._times if t >= cutoff]
        window = max(0.25, min(3.0, now - self._started_at))
        self.service.update_udp_info({
            "udp_listening": self._transport is not None, "udp_host": self.host, "udp_port": self.port,
            "packets_received": self._valid, "packets_invalid": self._invalid,
            "packet_hz": round(len(self._times) / window, 1) if self._times else 0.0, "error": self.last_error,
        })


# --------------------------------------------------------------------------- window
class WindowManager:
    """Open a dedicated Edge app window and optionally pin/resize it as a HUD.

    Edge/WebView2 is already part of Windows; nothing is installed system-wide.
    """

    def __init__(self, url: str, enabled: bool = True) -> None:
        self.url = url
        self.enabled = enabled
        self._proc: subprocess.Popen[bytes] | None = None
        self._hwnd: int | None = None
        self._opened_browser = False
        self.profile_dir = CACHE_DIR / "browser-profile"
        self._launched_at = 0.0
        self._closing = False

    def _edge_path(self) -> str | None:
        candidates = [
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        ]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
        return shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")

    def launch(self) -> None:
        if not self.enabled:
            return
        edge = self._edge_path()
        if not edge:
            import webbrowser
            with contextlib.suppress(Exception):
                webbrowser.open(self.url)
            self._opened_browser = True
            return
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            edge, f"--app={self.url}", f"--user-data-dir={self.profile_dir}", "--window-size=1460,920",
            "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
            "--disable-background-mode", "--disable-features=msEdgeFirstRunExperience,msEdgeSidebarV2",
            "--disable-component-update", "--disable-promo-tagging", "--disable-notifications",
            "--disable-geolocation", "--disable-media-autoplay-requirements", "--autoplay-policy=no-user-gesture-required",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
            self._launched_at = time.monotonic()
            threading.Thread(target=self._locate_window, name="gm-window-locate", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Could not launch Edge app window: %s", exc)
            import webbrowser
            with contextlib.suppress(Exception):
                webbrowser.open(self.url)
            self._opened_browser = True

    def _locate_window(self) -> None:
        if os.name != "nt":
            return
        # The initial Edge launcher process may hand off to a browser process
        # and exit; locate the actual top-level window by its title instead.
        for _ in range(80):
            if self._closing:
                return
            hwnd = self._find_window()
            if hwnd:
                self._hwnd = hwnd
                return
            time.sleep(0.25)

    def _window_exists(self, hwnd: int) -> bool:
        if os.name != "nt":
            return False
        try:
            return bool(ctypes.windll.user32.IsWindow(hwnd))
        except Exception:
            return False

    def _find_window(self) -> int | None:
        if os.name != "nt":
            return None
        user32 = ctypes.windll.user32
        target_pid = self._proc.pid if self._proc is not None else -1
        found: list[int] = []
        fallback: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd: int, lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                if rect.right - rect.left < 300 or rect.bottom - rect.top < 250:
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if APP_NAME.lower() in title.lower():
                    if pid.value == target_pid:
                        found.append(int(hwnd))
                    else:
                        fallback.append(int(hwnd))
                return True
            except Exception:
                return True

        try:
            user32.EnumWindows(WNDENUMPROC(callback), 0)
        except Exception:
            return None
        return found[0] if found else (fallback[0] if fallback else None)

    def apply(self, *, overlay: bool, topmost: bool) -> None:
        if not self.enabled or os.name != "nt":
            return
        hwnd = self._hwnd or self._find_window()
        if not hwnd:
            return
        self._hwnd = hwnd
        user32 = ctypes.windll.user32
        try:
            if overlay:
                work = wintypes.RECT()
                user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
                width = 572
                height = max(520, min(940, work.bottom - work.top - 32))
                x = work.right - width - 16
                y = work.top + 16
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                user32.SetWindowPos(hwnd, 0, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE)
            else:
                work = wintypes.RECT()
                user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0)
                width = min(1460, work.right - work.left - 60)
                height = min(920, work.bottom - work.top - 70)
                x = work.left + max(0, (work.right - work.left - width) // 2)
                y = work.top + max(0, (work.bottom - work.top - height) // 2)
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                user32.SetWindowPos(hwnd, 0, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE)
            pin = bool(overlay or topmost)
            user32.SetWindowPos(hwnd, -1 if pin else -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception as exc:  # noqa: BLE001
            LOG.info("Window positioning skipped: %s", exc)

    def close(self) -> None:
        self._closing = True
        proc, self._proc = self._proc, None
        hwnd = self._hwnd or self._find_window()
        if os.name == "nt" and hwnd:
            with contextlib.suppress(Exception):
                # Graceful close lets the dedicated Edge profile flush and exit.
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                time.sleep(0.25)
        self._hwnd = None
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(Exception):
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                else:
                    proc.terminate()

    def poll_closed(self) -> bool:
        if self._proc is None or not self.enabled:
            return False
        if self._hwnd is not None:
            return not self._window_exists(self._hwnd)
        # Launcher exited / not yet located. Give the browser process time to
        # create its window before treating this as a closed app.
        return time.monotonic() - self._launched_at > 25.0


# --------------------------------------------------------------------------- local server
class GridMindServer:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.loop: asyncio.AbstractEventLoop | None = None
        self.config = Config()
        if getattr(args, "demo", False):
            # Runtime-only override: demo shortcuts never persist simulated mode.
            self.config.set_runtime("simulation_mode", True)
        self.state = RaceState()
        self.service: EngineerService | None = None
        self.audio: AudioEngine | None = None
        self.receiver: TelemetryReceiver | None = None
        self.simulation: DemoSimulation | None = None
        self.window: WindowManager | None = None
        self.runner: web.AppRunner | None = None
        self.port = 0
        self.ws_clients: set[web.WebSocketResponse] = set()
        self._dirty = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self.quit_event = asyncio.Event()
        self._transport_lock = asyncio.Lock()
        self._closing = False
        self.store = CareerStore()
        self.vision = VisionService(self.config, self.store)
        self.history_store = ConversationStore()
        self.strategy_store = _ObservedStrategyStore(
            event_sink=self._on_strategy_event, on_saved=self._on_strategy_saved,
        )
        self._last_notice_uid: str | None = None

    def mark_dirty(self) -> None:
        if self.loop is not None and not self.loop.is_closed():
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self._dirty.set)

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.service = EngineerService(
            self.config, self.state, broadcast=self.mark_dirty, mock=bool(getattr(self.args, "mock_ai", False)),
            history_store=self.history_store, strategy_store=self.strategy_store,
        )
        self.audio = AudioEngine(
            self.config, self.loop,
            on_ptt_down=self.service.on_ptt_down, on_ptt_up=self.service.on_ptt_up,
            on_barge_in=self.service.on_barge_in, on_voice_activity_end=self.service.on_voice_activity_end,
            on_transcript=self.service.on_transcript, on_voice_notice=self.service.on_voice_notice,
        )
        self.service.bind_audio(self.audio)
        self.service.on_config_changed = self._on_config_changed
        self.service.career_context_provider = lambda: self.store.career_context()
        self.service.on_trigger_event = self._on_engine_trigger
        await self.service.start()
        self.audio.start()
        await self._setup_http()
        self.window = WindowManager(self.url, enabled=not getattr(self.args, "no_window", False))
        self.window.launch()
        if self.window.enabled:
            with contextlib.suppress(Exception):
                self.window.apply(overlay=bool(self.config.get("overlay_mode")), topmost=bool(self.config.get("always_on_top")))
        await self._setup_transport()
        self._tasks.append(asyncio.create_task(self._broadcast_loop(), name="gridmind-broadcast"))
        self._tasks.append(asyncio.create_task(self._monitor_clients(), name="gridmind-monitor"))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    async def _setup_transport(self) -> None:
        async with self._transport_lock:
            if self.simulation is not None:
                await self.simulation.stop()
                self.simulation = None
            if self.receiver is not None:
                await self.receiver.stop()
                self.receiver = None
            if self.config.get("simulation_mode"):
                self.service.update_udp_info({
                    "udp_listening": False, "udp_host": self.config.get("udp_host"), "udp_port": self.config.get("udp_port"),
                    "packets_received": 0, "packets_invalid": 0, "packet_hz": 0.0,
                })
                self.simulation = DemoSimulation(self.service)
                await self.simulation.start()
            else:
                self.receiver = TelemetryReceiver(
                    self.service, self.loop, str(self.config.get("udp_host") or "127.0.0.1"), int(self.config.get("udp_port") or 20777),
                )
                await self.receiver.start()

    def _on_config_changed(self, changed: dict[str, Any]) -> None:
        if changed.get("ai_paused"):
            self.vision.cancel_all("AI 已暂停，识图已取消")
        if any(k in changed for k in ("simulation_mode", "udp_host", "udp_port")):
            if self.loop is not None:
                self.loop.create_task(self._setup_transport())
        if self.window is not None and any(k in changed for k in ("overlay_mode", "always_on_top")):
            self.window.apply(overlay=bool(self.config.get("overlay_mode")), topmost=bool(self.config.get("always_on_top")))

    def _strategy_live_context(self, snapshot: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Authoritative race-only telemetry view supplied to the strategy module."""
        try:
            snap = snapshot if isinstance(snapshot, dict) else self.state.snapshot()
            if not snap.get("live") or snap.get("stale"):
                return None
            session = snap.get("session") if isinstance(snap.get("session"), dict) else {}
            if session.get("mode") != "race":
                return None
            try:
                total = int(session.get("total_laps") or 0)
            except (TypeError, ValueError):
                return None
            if total < 2:
                return None
            uid = str(snap.get("session_uid") or self.state.session_uid or "").strip()
            if not uid or uid == "unknown":
                return None
            raw_track = session.get("track_id")
            try:
                track_id = int(raw_track) if raw_track is not None else None
            except (TypeError, ValueError):
                track_id = None
            return {
                "session_uid": uid,
                "total_laps": total,
                "track_id": track_id,
                "track_name": _TRACK_NAMES.get(track_id) if track_id is not None else None,
            }
        except Exception:
            LOG.exception("构建策略实时遥测上下文失败")
            return None

    def _spawn_inner_task(self, coro: Any, name: str) -> None:
        """Schedule an internal async callback on the running server loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with contextlib.suppress(Exception):
                coro.close()
            return
        task = asyncio.create_task(coro, name=name)
        if hasattr(self, "_tasks") and isinstance(self._tasks, list):
            self._tasks.append(task)

    def _on_strategy_event(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict) or event.get("type") != "conflict_started":
            return
        service = getattr(self, "service", None)
        if service is None:
            return
        conflict = event.get("conflict") if isinstance(event.get("conflict"), dict) else {}
        self._spawn_inner_task(service.announce_strategy_conflict(conflict), "gridmind-strategy-conflict")

    def _on_strategy_saved(self, snapshot: dict[str, Any]) -> None:
        service = getattr(self, "service", None)
        if service is None:
            return
        self._spawn_inner_task(service.notify_strategy_saved(snapshot), "gridmind-strategy-saved")

    def _ui_payload(self) -> dict[str, Any]:
        state = self.service.ui_state()
        try:
            active = self.store.active_id()
            drv = self.store.active_driver_name()
            state["career"] = {"active_id": active, "driver_name": drv}
            state["career_notice"] = self.store.notice
            state["custom_assets"] = branding_state(self.config)
            ok, msg = self.vision.ready()
            state["vision"] = {"ready": ok, "model": self.vision.vision_model(), "message": msg}
        except Exception:
            LOG.exception("career/vision status unavailable while building UI state")
            state.setdefault("career", {"active_id": None, "driver_name": None})
            state.setdefault("career_notice", None)
            state.setdefault("custom_assets", {})
            state.setdefault("vision", {"ready": False, "model": "未知", "message": "状态暂不可用"})
        return state

    def _allowed_local_hosts(self) -> set[str]:
        """Hostnames this local UI may be reached by; bind-any still exposes loopback only."""
        hosts = {"127.0.0.1", "localhost", "::1"}
        bound = str(getattr(self.args, "host", "127.0.0.1") or "").strip().strip("[]").rstrip(".").lower()
        if bound and bound not in {"0.0.0.0", "::", "*"}:
            hosts.add(bound)
        return hosts

    def _host_header_allowed(self, request: web.Request) -> bool:
        raw = str(request.headers.get("Host") or "").strip()
        if not raw or "," in raw or " " in raw:
            return False
        try:
            parsed = urlsplit("//" + raw)
            host = (parsed.hostname or "").rstrip(".").lower()
            port = parsed.port
        except ValueError:
            return False
        return bool(host in self._allowed_local_hosts() and port == int(self.port))

    def _origin_allowed(self, origin: str) -> bool:
        raw = str(origin or "").strip()
        if not raw or raw.lower() == "null":
            return False
        try:
            parsed = urlsplit(raw)
            host = (parsed.hostname or "").rstrip(".").lower()
            port = parsed.port
            port = 80 if port is None and parsed.scheme == "http" else port
        except ValueError:
            return False
        return bool(
            parsed.scheme == "http" and not parsed.username and not parsed.password
            and host in self._allowed_local_hosts() and port == int(self.port)
            and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
        )

    @web.middleware
    async def _local_request_guard(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """Block cross-site/DNS-rebinding writes to the localhost-only API.

        Fake cross-origin forms can't read responses, but can still POST simple
        content types to 127.0.0.1. Every write (and WebSocket) therefore needs
        a loopback Host plus a same-origin Origin (or Fetch Metadata
        same-origin); JSON routes additionally require application/json.
        """
        if not self._host_header_allowed(request):
            return self._jerr("拒绝非本机 Host 的请求", status=403)
        origin = request.headers.get("Origin")
        site = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if origin is not None and not self._origin_allowed(origin):
            return self._jerr("拒绝跨站来源请求", status=403)
        if site == "cross-site" or (site == "same-site" and (request.path.startswith("/api/") or request.path == "/ws")):
            return self._jerr("拒绝跨站来源请求", status=403)
        if request.method.upper() not in {"GET", "HEAD", "OPTIONS"} or request.path == "/ws":
            if origin is None and site != "same-origin":
                return self._jerr("写请求缺少同源 Origin", status=403)
        response = await handler(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    def _on_engine_trigger(self, trigger: dict[str, Any]) -> None:
        if trigger.get("code") != "CHQF":
            return
        try:
            snap = self.state.snapshot()
            stype = str(snap.get("session", {}).get("type") or "")
            if stype not in {"正赛", "冲刺赛"}:
                return
            mode = str(self.config.get("career_notify_mode") or "race_only")
            if mode == "race_only" and stype != "正赛":
                return
            uid = str(snap.get("session_uid") or "")
            if uid and uid != self._last_notice_uid:
                self._last_notice_uid = uid
                label = "正赛" if stype == "正赛" else "冲刺赛"
                self.store.note_race_end(uid, stype, label)
                self.mark_dirty()
        except Exception:
            LOG.exception("career notice handling failed")

    async def _setup_http(self) -> None:
        app = web.Application(client_max_size=360 * 1024 * 1024, middlewares=[self._local_request_guard])
        app.router.add_get("/", self._index)
        app.router.add_get("/favicon.ico", self._favicon)
        app.router.add_get("/ws", self._ws_handler)
        app.router.add_get("/api/state", self._api_state)
        app.router.add_get("/styles.css", self._static_root_file)
        app.router.add_get("/app.js", self._static_root_file)
        app.router.add_get("/history", self._history_page)
        app.router.add_get("/history.html", self._history_page)
        app.router.add_get("/history.css", self._static_root_file)
        app.router.add_get("/history.js", self._static_root_file)
        app.router.add_get("/strategy", self._strategy_page)
        app.router.add_get("/strategy.html", self._strategy_page)
        app.router.add_get("/strategy.css", self._static_root_file)
        app.router.add_get("/strategy.js", self._static_root_file)
        app.router.add_get("/career", self._career_page)
        app.router.add_get("/career.html", self._career_page)
        app.router.add_get("/styles", self._styles_page)
        app.router.add_get("/styles.html", self._styles_page)
        app.router.add_get("/api/styles", self._api_styles_list)
        app.router.add_post("/api/styles/select", self._api_styles_select)
        app.router.add_post("/api/styles/tts", self._api_styles_tts)
        app.router.add_post("/api/styles/trial", self._api_styles_trial)
        app.router.add_get("/api/gp-voice", self._api_gp_voice_catalog)
        app.router.add_get("/api/gp-voice/audio/{clip_id}", self._api_gp_voice_audio)
        app.router.add_post("/api/gp-voice/replay", self._api_gp_voice_replay)
        app.router.add_get("/hub.js", self._static_root_file)
        app.router.add_get("/hub.css", self._static_root_file)
        app.router.add_get("/career.js", self._static_root_file)
        app.router.add_get("/career.css", self._static_root_file)
        app.router.add_get("/dialogue_styles.css", self._static_root_file)
        app.router.add_get("/dialogue_styles.js", self._static_root_file)
        app.router.add_post("/api/chat", self._api_chat)
        app.router.add_post("/api/settings", self._api_settings)
        app.router.add_post("/api/settings/prompt/reset", self._api_prompt_reset)
        app.router.add_post("/api/action", self._api_action)
        # Career / vision / assets APIs
        app.router.add_get("/api/career/state", self._api_career_state)
        app.router.add_post("/api/career/driver/{op}", self._api_career_driver)
        app.router.add_post("/api/career/season/{op}", self._api_career_season)
        app.router.add_post("/api/career/round/{op}", self._api_career_round)
        app.router.add_post("/api/career/document/{op}", self._api_career_document)
        app.router.add_post("/api/career/notice/ack", self._api_career_notice_ack)
        app.router.add_post("/api/career/attachment/delete", self._api_career_attachment_delete)
        app.router.add_post("/api/vision/extract", self._api_vision_extract)
        app.router.add_get("/api/vision/jobs/{job_id}", self._api_vision_job)
        app.router.add_post("/api/settings/vision-prompts/reset", self._api_vision_prompt_reset)
        app.router.add_get("/api/custom-assets/state", self._api_assets_state)
        app.router.add_post("/api/custom-assets/upload", self._api_assets_upload)
        app.router.add_post("/api/custom-assets/reset", self._api_assets_reset)
        app.router.add_get("/custom-assets/{slot}", self._api_custom_asset_file)
        app.router.add_get("/api/export/{scope}", self._api_export)
        app.router.add_post("/api/import/{scope}", self._api_import)
        app.router.add_get("/healthz", self._healthz)
        history_store = getattr(self, "history_store", None)
        if history_store is not None:
            register_history_routes(app, history_store)
        strategy_store = getattr(self, "strategy_store", None)
        if strategy_store is not None:
            register_strategy_routes(app, strategy_store, self._strategy_live_context)
        if STATIC_DIR.exists():
            app.router.add_static("/static/", STATIC_DIR, name="static")
            assets = STATIC_DIR / "assets"
            if assets.exists():
                app.router.add_static("/assets/", assets, name="assets")
        self.runner = web.AppRunner(app, access_log=None, handle_signals=False)
        await self.runner.setup()
        host = str(getattr(self.args, "host", "127.0.0.1"))
        port = int(getattr(self.args, "port", 8765))
        site = web.TCPSite(self.runner, host, port)
        await site.start()
        server = getattr(site, "_server", None)
        sockets = getattr(server, "sockets", None) or []
        self.port = int(sockets[0].getsockname()[1]) if sockets else port
        LOG.info("HTTP UI listening on %s", self.url)

    async def _index(self, request: web.Request) -> web.StreamResponse:
        index = STATIC_DIR / "index.html"
        if not index.exists():
            return web.Response(text="GRIDMIND UI files are missing.", status=503)
        return web.FileResponse(index, headers={"Cache-Control": "no-cache"})

    async def _favicon(self, request: web.Request) -> web.StreamResponse:
        icon = STATIC_DIR / "assets" / "favicon.svg"
        if icon.exists():
            return web.FileResponse(icon, headers={"Cache-Control": "public, max-age=3600"})
        return web.Response(status=204)

    async def _static_root_file(self, request: web.Request) -> web.StreamResponse:
        name = request.path.lstrip("/")
        if name not in {"styles.css", "app.js", "hub.js", "hub.css", "career.js", "career.css", "dialogue_styles.css", "dialogue_styles.js", "history.css", "history.js", "strategy.css", "strategy.js"}:
            raise web.HTTPNotFound()
        target = STATIC_DIR / name
        if not target.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    async def _career_page(self, request: web.Request) -> web.StreamResponse:
        target = STATIC_DIR / "career.html"
        if not target.exists():
            return web.Response(text="Career UI is not installed yet.", status=503)
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    async def _styles_page(self, request: web.Request) -> web.StreamResponse:
        target = STATIC_DIR / "dialogue_styles.html"
        if not target.exists():
            return web.Response(text="Dialogue styles UI is not installed yet.", status=503)
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    async def _history_page(self, request: web.Request) -> web.StreamResponse:
        target = STATIC_DIR / "history.html"
        if not target.exists():
            return web.Response(text="History UI is not installed yet.", status=503)
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    async def _strategy_page(self, request: web.Request) -> web.StreamResponse:
        target = STATIC_DIR / "strategy.html"
        if not target.exists():
            return web.Response(text="Strategy UI is not installed yet.", status=503)
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    async def _api_styles_list(self, request: web.Request) -> web.Response:
        from .styles import list_styles_public, normalize_style_id
        is_mock = bool(getattr(self.service, "mock", False))
        return self._jok(
            ok=True,
            active=normalize_style_id(self.config.get("dialogue_style")),
            styles=list_styles_public(),
            api_ready=bool(self.service.api_ready() and not is_mock and not self.service.ai_paused()),
            paused=bool(self.service.ai_paused()),
            mock=is_mock,
        )

    async def _api_styles_select(self, request: web.Request) -> web.Response:
        from .styles import list_styles_public, normalize_style_id
        body = await self._read_json(request)
        raw_style = str(body.get("style_id") or body.get("dialogue_style") or "").strip()
        from .styles import STYLE_REGISTRY
        if raw_style not in STYLE_REGISTRY:
            return self._jerr(f"未知对话风格：{raw_style or '(空)'}")
        settings, error = await self.service.update_settings({"dialogue_style": raw_style})
        if error:
            return self._jerr(error)
        active = normalize_style_id(self.config.get("dialogue_style"))
        st_name = next(s["name"] for s in list_styles_public() if s["id"] == active)
        return self._jok(ok=True, active=active, settings=settings, styles=list_styles_public(), message=f"已切换到「{st_name}」")

    async def _api_styles_tts(self, request: web.Request) -> web.Response:
        from .styles import STYLE_REGISTRY
        body = await self._read_json(request)
        style_id = str(body.get("style_id") or self.config.get("dialogue_style") or "default").strip()
        if style_id not in STYLE_REGISTRY:
            return self._jerr("未知对话风格")
        text = str(body.get("text") or "")[:120]
        result = await self.service.preview_style_tts(style_id, text or None)
        extra = {k: v for k, v in result.items() if k not in {"ok", "message"}}
        if result.get("ok"):
            return self._jok(ok=True, message=str(result.get("message") or "已提交试听"), **extra)
        return self._jerr(str(result.get("message") or "试听失败"), status=503, **extra)

    async def _api_styles_trial(self, request: web.Request) -> web.Response:
        from .styles import STYLE_REGISTRY
        body = await self._read_json(request)
        style_id = str(body.get("style_id") or self.config.get("dialogue_style") or "default").strip()
        if style_id not in STYLE_REGISTRY:
            return self._jerr("未知对话风格")
        scenario = str(body.get("scenario") or "")[:300]
        result = await self.service.preview_style_trial(style_id, scenario or None)
        extra = {k: v for k, v in result.items() if k not in {"ok", "message"}}
        if result.get("ok"):
            return self._jok(ok=True, message=str(result.get("message") or "试跑完成"), **extra)
        return self._jerr(str(result.get("message") or "试跑失败"), status=400, **extra)

    async def _api_gp_voice_catalog(self, request: web.Request) -> web.Response:
        from . import gp_voice
        from . import radio_voice
        style_id = str(request.query.get("style_id") or "gp_audio_replay")
        pack_id = radio_voice.pack_id_for_style(style_id)
        voice = radio_voice.PackAdapter(pack_id) if pack_id else gp_voice
        clips = voice.catalog_summary()
        label = str(voice.load_pack().get("engineer_label") or ("GP" if not pack_id else ""))
        return self._jok(ok=True, style_id=style_id, engineer_label=label, count=len(clips), clips=clips)

    async def _api_gp_voice_audio(self, request: web.Request) -> web.Response:
        from . import gp_voice
        from . import radio_voice
        clip_id = str(request.match_info.get("clip_id") or "")
        # Reject path-like IDs immediately; only exact catalog IDs resolve.
        if "/" in clip_id or "\\" in clip_id or ".." in clip_id:
            return self._jerr("无效片段 ID", status=400)
        style_id = str(request.query.get("style_id") or "gp_audio_replay")
        pack_id = radio_voice.pack_id_for_style(style_id)
        voice = radio_voice.PackAdapter(pack_id) if pack_id else gp_voice
        p = voice.clip_mp3_path(clip_id)
        if p is None:
            return self._jerr("原声片段不存在", status=404)
        return web.FileResponse(p, headers={"Content-Type": "audio/mpeg", "Cache-Control": "private, max-age=3600"})

    async def _api_gp_voice_replay(self, request: web.Request) -> web.Response:
        body = await self._read_json(request)
        raw = body.get("clip_ids")
        ids = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
        style_id = str(body.get("style_id") or "")
        if not style_id:
            current = str(self.config.get("dialogue_style") or "")
            style_id = current if getattr(get_style(current), "kind", "") == "gp_audio_replay" else "gp_audio_replay"
        result = await self.service.replay_gp_clips([str(x) for x in ids], style_id=style_id)
        if result.get("ok"):
            return self._jok(ok=True, message=str(result.get("message") or "正在播放原声"))
        return self._jerr(str(result.get("message") or "原声播放失败"), status=503)

    async def _healthz(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "app": APP_NAME, "version": __version__})

    async def _api_state(self, request: web.Request) -> web.Response:
        return web.json_response(self._ui_payload(), dumps=_json_dumps)

    async def _read_json(self, request: web.Request) -> dict[str, Any]:
        ctype = str(request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise web.HTTPUnsupportedMediaType(
                text=_json_dumps({"ok": False, "message": "JSON 接口需要 Content-Type: application/json"}),
                content_type="application/json",
            )
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise web.HTTPBadRequest(text=_json_dumps({"ok": False, "message": f"无效的 JSON：{exc}"}), content_type="application/json")
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text=_json_dumps({"ok": False, "message": "请求需要 JSON 对象"}), content_type="application/json")
        return payload

    async def _api_chat(self, request: web.Request) -> web.Response:
        payload = await self._read_json(request)
        text = str(payload.get("text") or "").strip()
        if not text:
            return web.json_response({"ok": False, "message": "请输入问题内容"}, dumps=_json_dumps, status=400)
        await self.service.submit_text(text, source="text")
        return web.json_response({"ok": True}, dumps=_json_dumps)

    async def _api_settings(self, request: web.Request) -> web.Response:
        payload = await self._read_json(request)
        settings, error = await self.service.update_settings(payload)
        if error:
            return web.json_response({"ok": False, "message": error, "detail": error}, dumps=_json_dumps, status=400)
        return web.json_response({"ok": True, "settings": settings, "message": "设置已保存"}, dumps=_json_dumps)

    async def _api_prompt_reset(self, request: web.Request) -> web.Response:
        prompt = await self.service.reset_prompt()
        return web.json_response({"ok": True, "system_prompt": prompt, "message": "提示词已恢复默认"}, dumps=_json_dumps)

    async def _api_action(self, request: web.Request) -> web.Response:
        payload = await self._read_json(request)
        action = str(payload.get("action") or "").strip()
        service, audio = self.service, self.audio
        if action == "ptt_down":
            if audio is None:
                return web.json_response({"ok": False, "message": "音频引擎未就绪"}, dumps=_json_dumps, status=503)
            audio.ptt_press()
            return web.json_response({"ok": True}, dumps=_json_dumps)
        if action == "ptt_up":
            if audio is not None:
                audio.ptt_release()
            return web.json_response({"ok": True}, dumps=_json_dumps)
        if action == "cancel_speech":
            await service.cancel_speech()
            if audio is not None:
                audio.cancel_speech()
            return web.json_response({"ok": True, "message": "已停止当前播报"}, dumps=_json_dumps)
        if action == "play_chime":
            result = await service.play_chime_preview(str(payload.get("kind") or "open"))
            return web.json_response(result, dumps=_json_dumps)
        if action == "clear_chat":
            await service.clear_chat()
            return web.json_response({"ok": True, "message": "当前对话已重置"}, dumps=_json_dumps)
        if action == "test_api":
            result = await service.test_api()
            return web.json_response(result, dumps=_json_dumps)
        if action == "set_ai_paused":
            paused = bool(payload.get("paused"))
            _settings, error = await service.update_settings({"ai_paused": paused})
            if error:
                return web.json_response({"ok": False, "message": error}, dumps=_json_dumps, status=400)
            return web.json_response({
                "ok": True, "paused": paused,
                "message": "AI 已暂停：所有 API 功能与工程师对话均已停止" if paused else "AI 已恢复，可以继续提问和识图",
            }, dumps=_json_dumps)
        if action == "test_tts":
            result = await service.test_tts()
            return web.json_response(result, dumps=_json_dumps)
        if action == "set_gear":
            ok = service.set_gear(str(payload.get("gear") or ""))
            return web.json_response({"ok": ok, "message": "" if ok else "未知档位"}, dumps=_json_dumps)
        if action == "set_mic_mode":
            mode = str(payload.get("mode") or payload.get("mic_mode") or "")
            if mode not in {"push_to_talk", "always_on"}:
                return web.json_response({"ok": False, "message": "未知麦克风模式"}, dumps=_json_dumps, status=400)
            _, error = await service.update_settings({"mic_mode": mode})
            return web.json_response({"ok": error is None, "message": error or ("已切换为常开收音" if mode == "always_on" else "已切换为按键说话")}, dumps=_json_dumps)
        if action == "set_overlay":
            enabled = bool(payload.get("enabled"))
            _, error = await service.update_settings({"overlay_mode": enabled})
            return web.json_response({"ok": error is None, "message": error or ("已进入 HUD 模式" if enabled else "已返回完整赛控台")}, dumps=_json_dumps)
        if action == "quit":
            self.quit_event.set()
            return web.json_response({"ok": True, "message": "正在退出 GRIDMIND"}, dumps=_json_dumps)
        if action in {"suspend_hotkeys", "resume_hotkeys"}:
            return web.json_response({"ok": True}, dumps=_json_dumps)
        return web.json_response({"ok": False, "message": f"未知操作：{action}"}, dumps=_json_dumps, status=400)

    # ------------------------------------------------------ career / assets API
    def _jok(self, **payload: Any) -> web.Response:
        return web.json_response(payload, dumps=_json_dumps)

    def _jerr(self, message: str, status: int = 400, **extra: Any) -> web.Response:
        return web.json_response({"ok": False, "message": message, **extra}, dumps=_json_dumps, status=status)

    async def _api_career_state(self, request: web.Request) -> web.Response:
        st = self.store.state()
        st["assets"] = branding_state(self.config)
        ok, msg = self.vision.ready()
        st["vision"] = {"ready": ok, "model": self.vision.vision_model(), "message": msg}
        st["settings"] = self.config.public()
        return self._jok(**st)

    async def _after_driver_changed(self, name: str) -> None:
        await self.service.switch_career_context(name)
        self.mark_dirty()

    async def _api_career_driver(self, request: web.Request) -> web.Response:
        op = request.match_info["op"]
        try:
            body = await self._read_json(request)
            if op == "create":
                c = self.store.create_driver(body.get("display_name"), body.get("team", ""), body.get("car_number", ""))
                await self._after_driver_changed(c["profile"]["display_name"])
                return self._jok(ok=True, message=f"已创建并切换到车手：{c['profile']['display_name']}", state=self.store.state())
            if op == "select":
                self.store.select_driver(str(body.get("driver_id") or ""))
                st = self.store.state(); name = st["career"]["profile"]["display_name"]
                await self._after_driver_changed(name)
                return self._jok(ok=True, message=f"已切换到 {name} 的生涯档案，实时对话使用独立历史", state=st)
            if op == "update":
                c = self.store.update_driver(str(body.get("driver_id") or ""), body)
                if c["driver_id"] == self.store.active_id():
                    await self._after_driver_changed(c["profile"]["display_name"])
                return self._jok(ok=True, message="车手资料已保存", state=self.store.state())
            if op == "delete":
                did = str(body.get("driver_id") or "")
                active_before = self.store.active_id()
                self.store.delete_driver(did)
                st = self.store.state()
                if did == active_before:
                    name = st["career"]["profile"]["display_name"] if st.get("career") else "未选择车手"
                    await self._after_driver_changed(name)
                self.mark_dirty()
                return self._jok(ok=True, message="车手档案已删除", state=st)
            return self._jerr("未知车手操作")
        except (CareerError, CareerValidationError) as exc:
            return self._jerr(str(exc))

    async def _api_career_season(self, request: web.Request) -> web.Response:
        op = request.match_info["op"]
        try:
            b = await self._read_json(request); did = str(b.get("driver_id") or self.store.active_id() or "")
            if not did: raise CareerError("请先创建并选择车手档案")
            if op == "create":
                s = self.store.add_season(did, b); msg = "已添加赛季"
            elif op == "update":
                s = self.store.update_season(did, str(b.get("season_id") or ""), b); msg = "赛季已保存"
            elif op == "delete":
                self.store.delete_season(did, str(b.get("season_id") or "")); s = None; msg = "赛季已删除"
            else:
                return self._jerr("未知赛季操作")
            self.mark_dirty(); return self._jok(ok=True, message=msg, season=s, state=self.store.state())
        except (CareerError, CareerValidationError) as exc:
            return self._jerr(str(exc))

    async def _api_career_round(self, request: web.Request) -> web.Response:
        op = request.match_info["op"]
        try:
            b = await self._read_json(request); did = str(b.get("driver_id") or self.store.active_id() or "")
            sid = str(b.get("season_id") or "")
            if op == "create": r = self.store.add_round(did, sid, b); msg = "已添加分站"
            elif op == "update": r = self.store.update_round(did, sid, str(b.get("round_id") or ""), b); msg = "分站记录已保存"
            elif op == "delete": self.store.delete_round(did, sid, str(b.get("round_id") or "")); r = None; msg = "分站已删除"
            else: return self._jerr("未知分站操作")
            self.mark_dirty(); return self._jok(ok=True, message=msg, round=r, state=self.store.state())
        except (CareerError, CareerValidationError) as exc:
            return self._jerr(str(exc))

    async def _api_career_document(self, request: web.Request) -> web.Response:
        op = request.match_info["op"]
        try:
            b = await self._read_json(request); did = str(b.get("driver_id") or self.store.active_id() or "")
            sid = str(b.get("season_id") or ""); dt = str(b.get("doc_type") or ""); rid = b.get("round_id") or None
            if op == "save":
                doc = self.store.save_document(did, sid, dt, b.get("document"), round_id=rid, source="manual")
                msg = "档案已保存并立即对下一次 AI 对话生效"
            elif op == "clear":
                self.store.clear_document(did, sid, dt, round_id=rid); doc = None; msg = "该份档案已清除"
            else:
                return self._jerr("未知档案操作")
            self.mark_dirty(); return self._jok(ok=True, message=msg, document=doc, state=self.store.state())
        except (CareerError, CareerValidationError) as exc:
            return self._jerr(str(exc))

    async def _api_career_notice_ack(self, request: web.Request) -> web.Response:
        self.store.ack_notice(); self.mark_dirty(); return self._jok(ok=True)

    async def _api_career_attachment_delete(self, request: web.Request) -> web.Response:
        try:
            b = await self._read_json(request); did = str(b.get("driver_id") or self.store.active_id() or "")
            self.store.delete_attachment(did, str(b.get("attachment_id") or ""))
            return self._jok(ok=True, message="已移除截图证据记录（本地缓存文件可能保留）", state=self.store.state())
        except CareerError as exc:
            return self._jerr(str(exc))

    async def _api_vision_prompt_reset(self, request: web.Request) -> web.Response:
        settings, err = await self.service.update_settings(dict(PROMPT_DEFAULTS))
        if err: return self._jerr(err)
        return self._jok(ok=True, message="识图预置提示词已恢复默认", settings=settings)

    async def _read_multipart(self, request: web.Request) -> tuple[dict[str, str], list[dict[str, Any]]]:
        if str(request.headers.get("Content-Type") or "").lower().split(";", 1)[0].strip() != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType(
                text=_json_dumps({"ok": False, "message": "上传接口需要 multipart/form-data"}),
                content_type="application/json",
            )
        fields: dict[str, str] = {}; files: list[dict[str, Any]] = []
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None: break
            name = part.name or ""
            if getattr(part, "filename", None):
                data = await part.read(decode=False)
                files.append({"field": name, "filename": part.filename or "upload", "content_type": part.headers.get("Content-Type", ""), "data": data})
            else:
                fields[name] = (await part.text()).strip()
        return fields, files

    async def _api_vision_extract(self, request: web.Request) -> web.Response:
        try:
            fields, files = await self._read_multipart(request)
            doc_type = fields.get("doc_type", ""); did = fields.get("driver_id") or self.store.active_id() or ""
            sid = fields.get("season_id", ""); rid = fields.get("round_id") or None
            if doc_type not in {"standings", "performance", "race_result"}: raise CareerError("未知识图类型")
            if not did: raise CareerError("请先创建并选择车手档案")
            if not sid: raise CareerError("请选择目标赛季")
            images = [f for f in files if f["field"] in {"files", "files[]", "file", "images"} or not f["field"]]
            if not images: raise CareerError("请先添加至少一张截图")
            if len(images) > 20: raise CareerError("每类每次最多添加 20 张截图，请分批提交")
            total = sum(len(f["data"]) for f in images)
            if total > 180 * 1024 * 1024: raise CareerError("截图总大小超过 180 MB，请分批提交")
            for f in images:
                try:
                    f["mime"] = detect_image_mime(f["data"])
                except AssetError as exc:
                    raise CareerError(f"{f['filename']}：{exc}") from exc
            atts = []
            for f in images:
                att = self.store.register_attachment(did, f["data"], f["filename"], f["mime"], doc_type, season_id=sid, round_id=rid)
                atts.append(att)
            job = await self.vision.create_job(driver_id=did, season_id=sid, doc_type=doc_type, round_id=rid, attachments=atts, images=images)
            self.mark_dirty()
            return self._jok(ok=True, job=job, message=job["message"], state=self.store.state())
        except (CareerError, CareerValidationError, VisionError) as exc:
            return self._jerr(str(exc))
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("vision upload failed")
            return self._jerr(f"截图提交失败：{type(exc).__name__}: {exc}")

    async def _api_vision_job(self, request: web.Request) -> web.Response:
        job = self.vision.get_job(request.match_info["job_id"])
        if not job: return self._jerr("识图任务不存在或已过期", status=404)
        return self._jok(ok=True, job=job, state=self.store.state())

    async def _api_assets_state(self, request: web.Request) -> web.Response:
        return self._jok(ok=True, **branding_state(self.config))

    async def _api_assets_upload(self, request: web.Request) -> web.Response:
        try:
            fields, files = await self._read_multipart(request)
            slot = fields.get("slot", ""); f = files[0] if files else None
            if not slot or f is None: raise AssetError("缺少素材槽位或文件")
            data = f["data"]
            if slot in AUDIO_SLOTS:
                fname = save_audio_slot(slot, data)
                cues = dict(self.config.get("custom_cues") or {}); cues[slot] = fname
                settings, err = await self.service.update_settings({"custom_cues": cues})
            elif slot in BRANDING_SLOTS:
                fname = save_branding_slot(slot, data)
                mapping = dict(self.config.get("custom_branding") or {}); mapping[slot] = fname
                settings, err = await self.service.update_settings({"custom_branding": mapping})
            else:
                raise AssetError("未知素材槽位")
            if err: return self._jerr(err)
            self.mark_dirty()
            return self._jok(ok=True, message="自定义素材已导入并立即生效", settings=settings, assets=branding_state(self.config))
        except (AssetError, CareerError) as exc:
            return self._jerr(str(exc))
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("asset upload failed")
            return self._jerr(f"素材导入失败：{type(exc).__name__}: {exc}")

    async def _api_assets_reset(self, request: web.Request) -> web.Response:
        try:
            b = await self._read_json(request); slot = str(b.get("slot") or "")
            if slot in AUDIO_SLOTS:
                cues = dict(self.config.get("custom_cues") or {}); cues.pop(slot, None)
                (CUSTOM_AUDIO_DIR / f"{slot}.wav").unlink(missing_ok=True)
                settings, err = await self.service.update_settings({"custom_cues": cues})
            elif slot in BRANDING_SLOTS:
                mapping = dict(self.config.get("custom_branding") or {}); mapping.pop(slot, None)
                for p in CUSTOM_BRANDING_DIR.glob(f"{slot}.*"): p.unlink(missing_ok=True)
                settings, err = await self.service.update_settings({"custom_branding": mapping})
            else:
                return self._jerr("未知素材槽位")
            self.mark_dirty(); return self._jok(ok=True, message="已恢复默认外观/音效" if not err else err, settings=settings, assets=branding_state(self.config))
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return self._jerr(str(exc))

    async def _api_custom_asset_file(self, request: web.Request) -> web.StreamResponse:
        slot = request.match_info["slot"]
        mapping = self.config.get("custom_branding") if isinstance(self.config.get("custom_branding"), dict) else {}
        fname = mapping.get(slot)
        if slot not in BRANDING_SLOTS or not fname:
            raise web.HTTPNotFound()
        target = CUSTOM_BRANDING_DIR / str(fname)
        if not target.exists(): raise web.HTTPNotFound()
        return web.FileResponse(target, headers={"Cache-Control": "no-store"})

    async def _api_export(self, request: web.Request) -> web.StreamResponse:
        scope = request.match_info["scope"]
        try:
            did = request.query.get("driver_id") or self.store.active_id(); sid = request.query.get("season_id")
            filename, raw = self.store.export_bundle(scope, driver_id=did, season_id=sid)
            return web.Response(body=raw, content_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})
        except (CareerError, CareerValidationError) as exc:
            return self._jerr(str(exc))
        except Exception as exc:  # noqa: BLE001
            LOG.exception("export failed"); return self._jerr(f"导出失败：{type(exc).__name__}: {exc}", status=500)

    async def _api_import(self, request: web.Request) -> web.Response:
        scope = request.match_info["scope"]
        try:
            ctype = str(request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype not in {"application/zip", "application/octet-stream"}:
                raise web.HTTPUnsupportedMediaType(
                    text=_json_dumps({"ok": False, "message": "导入接口需要 application/zip"}),
                    content_type="application/json",
                )
            raw = await request.read()
            if len(raw) > 360 * 1024 * 1024: raise CareerError("导入文件过大")
            result = await asyncio.to_thread(self.store.import_bundle, raw, expected_scope=scope)
            if scope == "backup":
                old = self.config.as_dict()
                self.config.load()
                new = self.config.as_dict()
                changed = {k: v for k, v in new.items() if old.get(k) != v}
                if self.audio is not None and changed:
                    with contextlib.suppress(Exception): self.audio.apply_settings(old, changed)
                self._on_config_changed(changed)
                # Content-addressed custom assets are restored with the files;
                # re-read config already contains their mapping.
                self.store.reload_index()
                await self.service.clear_chat()
                result["reload_required"] = True
            elif scope == "career":
                did = result.get("driver_id")
                st = self.store.state(did)
                name = st["career"]["profile"]["display_name"] if st.get("career") else "导入车手"
                await self._after_driver_changed(name)
            self.mark_dirty()
            return self._jok(**result)
        except (CareerError, CareerValidationError, ValueError, KeyError) as exc:
            return self._jerr(str(exc))
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("import failed")
            return self._jerr(f"导入失败：{type(exc).__name__}: {exc}")

    async def _send_json(self, ws: web.WebSocketResponse, payload: dict[str, Any]) -> bool:
        if ws.closed:
            return False
        try:
            await ws.send_str(_json_dumps(payload))
            return True
        except Exception:
            return False

    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=256 * 1024)
        await ws.prepare(request)
        self.ws_clients.add(ws)
        try:
            await self._send_json(ws, {"type": "snapshot", "state": self._ui_payload()})
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(data, dict) and data.get("type") == "snapshot":
                        await self._send_json(ws, {"type": "snapshot", "state": self._ui_payload()})
                elif msg.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR}:
                    break
        finally:
            self.ws_clients.discard(ws)
        return ws

    async def _broadcast_loop(self) -> None:
        last_state_sent = 0.0
        last_strategy_observed = 0.0
        while not self._closing:
            try:
                await asyncio.sleep(0.075)
                now = time.monotonic()
                store = getattr(self, "strategy_store", None)
                if store is not None and now - last_strategy_observed >= 0.5:
                    last_strategy_observed = now
                    try:
                        store.observe_live(self._strategy_live_context())
                    except Exception:
                        LOG.exception("后台观察比赛策略/实时遥测失败")
                if not self.ws_clients:
                    self._dirty.clear()
                    continue
                if self._dirty.is_set() or now - last_state_sent >= 0.5:
                    self._dirty.clear()
                    state_payload = {"type": "state", "state": self._ui_payload()}
                    last_state_sent = now
                    dead = []
                    for ws in list(self.ws_clients):
                        if not await self._send_json(ws, state_payload):
                            dead.append(ws)
                    for ws in dead:
                        self.ws_clients.discard(ws)
                if self.audio is not None:
                    a = self.audio.status()
                    level_payload = {
                        "type": "audio_level", "level": a.get("level", 0.0),
                        "speaking": a.get("speaking", False), "listening": a.get("listening", False),
                        "cue": a.get("cue_playing", False),
                    }
                    for ws in list(self.ws_clients):
                        with contextlib.suppress(Exception):
                            await ws.send_str(_json_dumps(level_payload))
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("broadcast tick failed")
                await asyncio.sleep(0.2)

    async def _monitor_clients(self) -> None:
        try:
            while not self._closing:
                if self.quit_event.is_set():
                    break
                if self.window is not None and self.window.enabled and not self.window._opened_browser and self.window.poll_closed():
                    break
                # Do NOT exit on a temporary WebSocket/client disconnect:
                # during F1 gameplay the browser can pause/throttle its
                # reconnect timers and a transient WS drop is not a window
                # close. Exiting here killed active races. A truly stale
                # background instance is harmless now: the next launch
                # detects /api/state and simply reopens this UI window.
                await asyncio.sleep(0.4)
        except asyncio.CancelledError:
            raise
        finally:
            with contextlib.suppress(Exception):
                self.quit_event.set()

    def request_shutdown(self) -> None:
        with contextlib.suppress(Exception):
            self.quit_event.set()

    async def stop(self) -> None:
        if self._closing:
            return
        self._closing = True
        LOG.info("Shutting down GRIDMIND")
        for ws in list(self.ws_clients):
            with contextlib.suppress(Exception):
                await ws.close()
        self.ws_clients.clear()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self.simulation is not None:
            await self.simulation.stop()
            self.simulation = None
        if self.receiver is not None:
            await self.receiver.stop()
            self.receiver = None
        if self.service is not None:
            await self.service.shutdown()
        if self.audio is not None:
            self.audio.shutdown()
        if self.runner is not None:
            with contextlib.suppress(Exception):
                await self.runner.cleanup()
        if self.window is not None:
            self.window.close()

    async def serve(self) -> None:
        await self.start()
        wait_task = asyncio.create_task(self.quit_event.wait(), name="gridmind-quit-wait")
        try:
            await wait_task
        finally:
            if not wait_task.done():
                wait_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await wait_task
            await self.stop()


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _configure_logging(console: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(LOG_DIR / "gridmind.log", encoding="utf-8")]
    if console and sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers, force=True)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gridmind", description="GRIDMIND — F1 25 AI Race Engineer")
    parser.add_argument("--host", default="127.0.0.1", help="Local UI bind address (default loopback only)")
    parser.add_argument("--port", type=int, default=8765, help="Local UI port (0 chooses a free port)")
    parser.add_argument("--no-window", action="store_true", help="Do not open the desktop app window; print the URL only")
    parser.add_argument("--mock-ai", action="store_true", help="Use clearly-labelled local simulated engineer replies for smoke/demo")
    parser.add_argument("--demo", action="store_true", help="Feed synthetic demo telemetry without persisting the setting")
    parser.add_argument("--version", action="version", version=f"GRIDMIND {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging(console=True)
    existing_url = _existing_gridmind_url(args.host, int(args.port))
    if existing_url:
        LOG.info("GRIDMIND is already running at %s; reopening its UI instead of starting a duplicate", existing_url)
        if not getattr(args, "no_window", False):
            # Reuse the dedicated Edge profile/URL; the tiny launcher can exit
            # while the existing healthy server keeps all conversation state.
            WindowManager(existing_url, enabled=True).launch()
        return 0
    server = GridMindServer(args)
    try:
        asyncio.run(server.serve())
        return 0
    except KeyboardInterrupt:
        LOG.info("Interrupted by user")
        return 0
    except Exception:
        LOG.exception("GRIDMIND failed to start or crashed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
