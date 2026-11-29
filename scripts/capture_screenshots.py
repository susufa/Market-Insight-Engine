"""
scripts/capture_screenshots.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Reproducibly capture high-DPI Web UI screenshots into `docs/assets/screenshots/`
against an isolated local FastAPI instance seeded with offline demonstration bars,
dynamic sectors, watchlist entries, a sample task, and pre-trained forecast weights.

Supports Playwright (when installed) or headless Microsoft Edge / Google Chrome CDP
over Python stdlib WebSocket with zero additional third-party dependencies.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "docs" / "assets" / "screenshots"
SCREENSHOT_TOKEN = "mie_screenshot_local_bearer_token_2026"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _find_browser_binary() -> str | None:
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return None


def _seed_offline_workspace(data_root: Path) -> None:
    """Populate temporary `data_root` with deterministic demo bars, sectors & trained baseline."""
    sys.path.insert(0, str(PROJECT_ROOT / "src"))
    sys.path.insert(0, str(PROJECT_ROOT))
    os.environ["MIE_ENV"] = "development"
    os.environ["MIE_DATA_ROOT"] = str(data_root)
    os.environ["MIE_ALLOW_MOCK_DATA"] = "true"

    from config.settings import get_settings
    from core.entities import (
        AdjustType,
        AssetType,
        DataOrigin,
        ListingStatus,
        Market,
        MarketBar,
        Security,
        Timeframe,
    )
    from models.entities import ModelScope
    from models.registry import ModelRegistry
    from models.thresholds import ThresholdMode
    from storage.composite_engine import CompositeStorageEngine

    get_settings.cache_clear()

    def _gen_bars(symbol: str, base_price: float, seed: int, count: int = 380) -> list[MarketBar]:
        rng = np.random.default_rng(seed)
        out: list[MarketBar] = []
        cur = datetime(2025, 1, 2, tzinfo=UTC)
        price = base_price
        while len(out) < count:
            if cur.weekday() < 5:
                ret = float(rng.normal(0.0007, 0.013))
                open_p = max(5.0, price)
                close_p = max(5.0, open_p * (1.0 + ret))
                high_p = max(open_p, close_p) * 1.012
                low_p = min(open_p, close_p) * 0.988
                vol = 2_400_000.0 + float(rng.uniform(0.0, 600_000.0))
                out.append(
                    MarketBar(
                        symbol=symbol,
                        timeframe=Timeframe.D1,
                        adj_type=AdjustType.NONE,
                        ts=cur,
                        open=round(open_p, 2),
                        high=round(high_p, 2),
                        low=round(low_p, 2),
                        close=round(close_p, 2),
                        volume=round(vol, 0),
                        amount=round(vol * close_p, 2),
                        market=Market.CN_HK if symbol.endswith(".HK") else Market.CN_A,
                        source_id="offline_demo",
                        data_origin=DataOrigin.SYNTHETIC_TEST,
                    )
                )
                price = close_p
            cur += timedelta(days=1)
        return out

    async def _populate() -> list[MarketBar]:
        engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
        await engine.initialise()
        try:
            securities = [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="300750.SZ",
                    name="宁德时代",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="000001.SH",
                    name="上证指数",
                    market=Market.INDEX,
                    asset_type=AssetType.INDEX,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="399001.SZ",
                    name="深证成指",
                    market=Market.INDEX,
                    asset_type=AssetType.INDEX,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="399006.SZ",
                    name="创业板指",
                    market=Market.INDEX,
                    asset_type=AssetType.INDEX,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="HSI.HK",
                    name="恒生指数",
                    market=Market.CN_HK,
                    asset_type=AssetType.INDEX,
                    listing_status=ListingStatus.LISTED,
                    currency="HKD",
                ),
            ]
            await engine.sqlite.upsert_securities(securities)
            main_bars = _gen_bars("600519.SH", 1480.0, seed=101)
            for bars in (
                main_bars,
                _gen_bars("300750.SZ", 195.0, seed=202),
                _gen_bars("000001.SH", 3150.0, seed=303),
                _gen_bars("399001.SZ", 9800.0, seed=404),
                _gen_bars("399006.SZ", 2050.0, seed=505),
                _gen_bars("HSI.HK", 19400.0, seed=606),
            ):
                await engine.write_bars(bars)

            await engine.sqlite.upsert_watchlist_item("600519.SH", note="消费龙头", sort_order=0)
            await engine.sqlite.upsert_watchlist_item("300750.SZ", note="新能源", sort_order=1)
            await engine.sqlite.upsert_sector_constituents(
                [
                    {
                        "sector_name": "食品饮料",
                        "symbol": "600519.SH",
                        "security_name": "贵州茅台",
                        "source": "demo_seed",
                    },
                    {
                        "sector_name": "电力设备",
                        "symbol": "300750.SZ",
                        "security_name": "宁德时代",
                        "source": "demo_seed",
                    },
                ]
            )
            await engine.sqlite.create_acquisition_task(
                task_id="acq_demo_preview01",
                symbols=["600519.SH", "300750.SZ"],
                timeframe="1d",
                start_date="2025-01-01",
                end_date="2026-11-29",
                params={"trigger": "screenshot_demo"},
            )
            await engine.sqlite.update_acquisition_task_item(
                "acq_demo_preview01",
                "600519.SH",
                "SUCCESS",
                row_count=380,
                provider_used="offline_demo",
            )
            await engine.sqlite.update_acquisition_task_status(
                "acq_demo_preview01",
                status="RUNNING",
            )
            return main_bars
        finally:
            await engine.close()

    main_bars = asyncio.run(_populate())
    reg = ModelRegistry(artifacts_dir=data_root / "models", auto_discover_plugins=False)
    for model_name in ("naive_drift_baseline", "ridge_linear_baseline", "lightgbm_quant_model"):
        reg.train_and_evaluate(
            model_name=model_name,
            bars=main_bars,
            horizon=5,
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            scope=ModelScope.PER_SYMBOL,
            threshold_mode=ThresholdMode.HORIZON_SCALED,
            persist=True,
        )


class _MinimalCDPClient:
    """Tiny RFC-6455 stdlib WebSocket client for headless Chrome/Edge CDP."""

    def __init__(self, ws_url: str) -> None:
        assert ws_url.startswith("ws://")
        host_port, path = ws_url[5:].split("/", 1)
        host, port_s = host_port.split(":")
        self._sock = socket.create_connection((host, int(port_s)), timeout=15.0)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake failed.")
            buf += chunk
        header_end = buf.index(b"\r\n\r\n") + 4
        self._extra = buf[header_end:]
        self._msg_id = 0

    def _read_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < n:
            chunk = self._sock.recv(n - len(out))
            if not chunk:
                raise EOFError("WebSocket connection closed.")
            out.extend(chunk)
        return bytes(out)

    def _send_frame(self, payload: str) -> None:
        raw = payload.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(raw)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(raw))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        chunks = bytearray()
        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8))
            if b2 & 0x80:
                mask = self._read_exact(4)
                data = bytearray(self._read_exact(length))
                for i in range(length):
                    data[i] ^= mask[i % 4]
                payload = bytes(data)
            else:
                payload = self._read_exact(length)
            if opcode == 0x8:
                raise EOFError("WebSocket closed by browser.")
            if opcode == 0x9:
                continue
            chunks.extend(payload)
            if fin:
                return chunks.decode("utf-8")

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._msg_id += 1
        target_id = self._msg_id
        self._send_frame(json.dumps({"id": target_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") == target_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return dict(msg.get("result", {}))

    def close(self) -> None:
        self._sock.close()


def _wait_http_ok(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise TimeoutError(f"Server did not become ready at {url}")


def capture_with_cdp(browser_bin: str, base_url: str, out_dir: Path) -> None:
    cdp_port = _find_free_port()
    with tempfile.TemporaryDirectory(
        prefix="mie_browser_", ignore_cleanup_errors=True
    ) as profile_dir:
        proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                "--disable-gpu",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1440,900",
                "--no-first-run",
                "--no-default-browser-check",
                f"{base_url}/ui/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait_http_ok(f"http://127.0.0.1:{cdp_port}/json/version", timeout=15.0)
            with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=5) as r:
                pages = json.loads(r.read().decode("utf-8"))
            page_ws = next(p["webSocketDebuggerUrl"] for p in pages if p.get("type") == "page")
            cdp = _MinimalCDPClient(page_ws)
            try:
                cdp.call("Page.enable")
                cdp.call(
                    "Emulation.setDeviceMetricsOverride",
                    {"width": 1440, "height": 900, "deviceScaleFactor": 2, "mobile": False},
                )
                time.sleep(1.5)
                # Inject demo API token into sessionStorage and reload clean
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            f"sessionStorage.setItem('mie.apiToken', {SCREENSHOT_TOKEN!r});"
                            "localStorage.setItem('mie.theme', 'dark');"
                            "location.reload();"
                        )
                    },
                )
                time.sleep(2.4)
                # Click primary forecast button if visible to render confidence fan
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": """(() => {
                          const btn = Array.from(document.querySelectorAll('button'))
                            .find(b => b.textContent && b.textContent.includes('一键预测'));
                          if (btn) btn.click();
                        })();"""
                    },
                )
                time.sleep(2.2)

                def _snap(name: str) -> None:
                    res = cdp.call("Page.captureScreenshot", {"format": "png"})
                    (out_dir / name).write_bytes(base64.b64decode(res["data"]))

                _snap("terminal-dark.png")

                # Open Provider Settings Modal
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "document.querySelector('button[aria-label=\"数据源配置\"]')?.click();"
                        )
                    },
                )
                time.sleep(0.8)
                _snap("provider-settings.png")

                # Close modal (Escape) and open Task Monitor Drawer
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": """(() => {
                          window.dispatchEvent(
                            new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
                          );
                          const btns = Array.from(document.querySelectorAll('button'));
                          const closeBtn = btns.find(
                            b => b.getAttribute('aria-label')?.includes('关闭')
                          );
                          if (closeBtn) closeBtn.click();
                        })();"""
                    },
                )
                time.sleep(0.5)
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": """(() => {
                          const btns = Array.from(document.querySelectorAll('button'));
                          const mon = btns.find(b =>
                            (b.getAttribute('aria-label') || '').includes('任务') ||
                            (b.textContent || '').includes('任务队列')
                          );
                          if (mon) mon.click();
                        })();"""
                    },
                )
                time.sleep(0.8)
                _snap("task-progress.png")

                # Close drawer and toggle Light Paper Theme
                cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": """(() => {
                          const btns = Array.from(document.querySelectorAll('button'));
                          const closeBtn = btns.find(
                            b => b.getAttribute('aria-label')?.includes('关闭')
                          );
                          if (closeBtn) closeBtn.click();
                          document.querySelector('button[aria-label="切换为亮色主题"]')?.click();
                        })();"""
                    },
                )
                time.sleep(1.0)
                _snap("terminal-light.png")
            finally:
                cdp.close()
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> int:
    browser = _find_browser_binary()
    if browser is None:
        print("NO_HEADLESS_BROWSER_FOUND")
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    port = _find_free_port()

    with tempfile.TemporaryDirectory(
        prefix="mie_shot_data_", ignore_cleanup_errors=True
    ) as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"
        cache_dir = tmp_path / "cache"
        _seed_offline_workspace(data_dir)

        env = os.environ.copy()
        env.update(
            {
                "MIE_ENV": "development",
                "MIE_HOST": "127.0.0.1",
                "MIE_PORT": str(port),
                "MIE_DATA_ROOT": str(data_dir),
                "MIE_CACHE_ROOT": str(cache_dir),
                "MIE_API_TOKEN": SCREENSHOT_TOKEN,
                "MIE_ALLOW_MOCK_DATA": "true",
                "MIE_ALLOWED_HOSTS": '["127.0.0.1","localhost"]',
                "MIE_CORS_ORIGINS": f'["http://127.0.0.1:{port}"]',
                "PYTHONPATH": f"{PROJECT_ROOT / 'src'}{os.pathsep}{PROJECT_ROOT}",
            }
        )
        srv = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "api.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
        )
        try:
            _wait_http_ok(f"http://127.0.0.1:{port}/api/v1/system/health", timeout=20.0)
            capture_with_cdp(browser, f"http://127.0.0.1:{port}", OUTPUT_DIR)
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    generated = sorted(p.name for p in OUTPUT_DIR.glob("*.png"))
    print("SCREENSHOTS_CAPTURED:", generated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
