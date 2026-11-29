# Market Insight Engine (`0.3.0`) — UI Screenshots

Real rendered captures of the built React 19 + Canvas Web Terminal (`web/dist/`) running on a local FastAPI backend with offline demonstration data:

- `terminal-dark.png`: Slate dark terminal workspace with OHLCV candlesticks, MA overlays, and 5-day probabilistic forecast uncertainty fan (`1440x900 @ 2x DPR`).
- `provider-settings.png`: External data-source API key, proxy, and custom CA certificate settings dialog.
- `task-progress.png`: Real-time acquisition task monitor drawer displaying per-symbol status and progress bar.
- `terminal-light.png`: High-contrast warm-paper light theme comparison.

Re-generate all screenshots reproducibly via:

```powershell
.\.cache\venv\Scripts\python.exe scripts/capture_screenshots.py
```
