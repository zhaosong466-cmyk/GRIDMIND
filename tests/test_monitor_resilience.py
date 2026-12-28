from __future__ import annotations

import asyncio
import time

from pitwall.main import GridMindServer


class _Window:
    def __init__(self) -> None:
        self.enabled = True
        self._opened_browser = False
        self.closed = False

    def poll_closed(self) -> bool:
        return self.closed


def _bare_server(window: _Window) -> GridMindServer:
    srv = GridMindServer.__new__(GridMindServer)
    srv._closing = False  # noqa: SLF001
    srv.quit_event = asyncio.Event()
    srv.window = window  # type: ignore[assignment]
    srv.ws_clients = set()
    return srv


def test_temporary_websocket_disconnect_never_exits_server() -> None:
    """Regression: v1.7.8/v1.7.9 killed live races after a 12s WS gap."""
    async def run() -> None:
        window = _Window()
        srv = _bare_server(window)
        # Even with the old heartbeat fields present and a long-past disconnect,
        # no connected browser clients must not shut the server down.
        srv._ever_client_connected = True  # type: ignore[attr-defined]  # noqa: SLF001
        srv._last_ws_disconnect_at = time.monotonic() - 999.0  # type: ignore[attr-defined]  # noqa: SLF001
        task = asyncio.create_task(srv._monitor_clients())  # noqa: SLF001
        try:
            await asyncio.sleep(0.55)  # longer than one monitor poll and far beyond the old 12s gap in fake time
            assert not task.done(), "a transient/temporary disconnected UI must never terminate the running server"
            assert not srv.quit_event.is_set()
            assert srv._closing is False  # noqa: SLF001
        finally:
            srv._closing = True  # noqa: SLF001
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(run())


def test_actually_closed_desktop_window_still_stops_monitor() -> None:
    async def run() -> None:
        window = _Window()
        srv = _bare_server(window)
        task = asyncio.create_task(srv._monitor_clients())  # noqa: SLF001
        await asyncio.sleep(0.05)
        assert not task.done()
        window.closed = True
        await asyncio.wait_for(task, timeout=2.0)
        assert srv.quit_event.is_set()

    asyncio.run(run())
