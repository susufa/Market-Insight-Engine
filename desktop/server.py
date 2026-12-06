"""
desktop/server.py
~~~~~~~~~~~~~~~~~
Embedded Uvicorn backend lifecycle manager with ephemeral free port binding,
health readiness probing, and deterministic shutdown / WAL flush / port release.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import threading
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from config import get_settings, shutdown_logging

if TYPE_CHECKING:
    import uvicorn

logger = logging.getLogger("desktop.server")


def find_free_port(host: str = "127.0.0.1") -> int:
    """Probe and return an available ephemeral TCP port bound on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


class EmbeddedBackendServer:
    """Runs FastAPI `create_app()` inside a controlled Uvicorn thread with clean teardown."""

    def __init__(self, *, host: str = "127.0.0.1", port: int | None = None) -> None:
        self.host = host
        self.port = port or find_free_port(host)
        self._settings = get_settings()
        for dynamic_origin in (f"http://{self.host}:{self.port}", f"http://localhost:{self.port}"):
            if dynamic_origin not in self._settings.cors_origins:
                self._settings.cors_origins.append(dynamic_origin)
        self._token = ""
        self._token_source = "open_local"
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def ui_desktop_url(self) -> str:
        return f"{self.base_url}/ui/?desktop=1"

    @property
    def ui_web_url(self) -> str:
        return f"{self.base_url}/ui/"

    @property
    def api_token(self) -> str:
        return self._token

    @property
    def logs_dir(self) -> Path:
        return (self._settings.data_root.parent / "logs").resolve()

    def start(self, *, timeout_seconds: float = 15.0) -> None:
        """Start Uvicorn in a non-daemon worker thread and wait for /health == 200."""
        import uvicorn  # noqa: PLC0415

        from api.app import create_app  # noqa: PLC0415

        self._stopped = False
        app = create_app()
        cfg = uvicorn.Config(
            app=app,
            host=self.host,
            port=self.port,
            log_config=None,
            access_log=False,
            lifespan="on",
            timeout_graceful_shutdown=2,
        )
        server = uvicorn.Server(cfg)
        self._server = server

        def _run_server() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(server.serve())
            finally:
                loop.close()

        self._thread = threading.Thread(
            target=_run_server,
            name=f"mie-uvicorn-{self.port}",
            daemon=True,
        )
        self._thread.start()

        health_url = f"{self.base_url}/api/v1/system/health"
        deadline = time.monotonic() + timeout_seconds
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if not self._thread.is_alive():
                raise RuntimeError(f"Embedded backend exited unexpectedly ({last_err}).")
            try:
                with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                    if resp.status == 200:
                        return
            except Exception as exc:
                last_err = exc
            time.sleep(0.08)

        self.shutdown(timeout_seconds=3.0)
        raise TimeoutError(
            f"Backend server failed to become ready within {timeout_seconds}s: {last_err}"
        )

    def shutdown(self, *, timeout_seconds: float = 8.0) -> None:
        """
        Deterministically stop Uvicorn, trigger ASGI lifespan shutdown hooks
        (task cancellation + write-queue flush + SQLite WAL checkpoint), close log files,
        and wait until the socket port is fully released.
        """
        if self._stopped:
            return
        self._stopped = True

        server = self._server
        thread = self._thread
        if server is not None:
            server.should_exit = True

        if thread is not None and thread.is_alive():
            thread.join(timeout=max(1.0, timeout_seconds))

        # Safety belt: ensure logging file handles & any residual module singletons close cleanly
        with contextlib.suppress(Exception):
            shutdown_logging()

        # Verify TCP port release briefly
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.1)
                if probe.connect_ex((self.host, self.port)) != 0:
                    break
            time.sleep(0.05)

        self._server = None
        self._thread = None

    def get_public_status(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "base_url": self.base_url,
            "token_source": self._token_source,
            "logs_dir": str(self.logs_dir),
        }
