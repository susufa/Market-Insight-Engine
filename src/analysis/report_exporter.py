"""
src/analysis/report_exporter.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Offline, self-contained reproducible research report exporter (`v0.9.7`).

Supports three export formats with zero external network dependencies:
1. `markdown` (.md)  : GFM structured provenance, KPI summary & blotter tables
2. `html`     (.html): Pure-matte single-file HTML5 (CSP, inline SVG & escaping)
3. `pdf`      (.pdf) : Pure-Python stdlib `%PDF-1.4` writer with vector curve & xref
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import math
import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.version import APP_VERSION

ReportFormat = Literal["markdown", "html", "pdf", "csv"]
ReportKind = Literal["backtest", "portfolio"]


class ResearchReportExportRequest(BaseModel):
    report_type: ReportKind = "backtest"
    format: ReportFormat = "html"
    title: str = Field(..., min_length=1, max_length=200)
    symbol: str = Field(default="PORTFOLIO", min_length=1, max_length=256)
    basket: list[str] = Field(default_factory=list, max_length=50)
    run_id: str = Field(default="", max_length=128)
    engine_version: str = Field(default="", max_length=32)
    adj_type: str = Field(default="qfq", max_length=16)
    write_epoch: int = Field(default=0, ge=0)
    data_snapshot_sha256: str = Field(default="", max_length=128)
    model_id: str = Field(default="", max_length=128)
    model_sha256: str = Field(default="", max_length=128)
    model_provenance: list[dict[str, Any]] = Field(default_factory=list)
    params_used: dict[str, Any] = Field(default_factory=dict)
    language: str = Field(default="zh-CN", max_length=16)
    notes: str = Field(default="", max_length=2000)
    metrics: dict[str, Any] = Field(default_factory=dict)
    series: list[dict[str, Any]] = Field(default_factory=list)
    trades: list[dict[str, Any]] = Field(default_factory=list)


class GeneratedReportPayload(BaseModel):
    filename: str
    media_type: str
    content_bytes: bytes
    sha256: str
    version: str
    cjk_font_available: bool = False
    export_warning: str = ""
    total_trades: int = 0
    displayed_trades: int = 0


def _safe_filename_stem(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "report")).strip("_")
    return cleaned[:48] or "research_report"


def _extract_nav_value(point: dict[str, Any]) -> float:
    """Preserve explicit `0.0` NAV values (never coerce 0.0 -> 1.0 via `or`)."""
    raw = point.get("portfolio_nav")
    if raw is None:
        raw = point.get("twr_nav")
    if raw is None:
        return 1.0
    val = float(raw)
    return val if math.isfinite(val) else 1.0


def _sort_and_tail_trades(
    trades: list[dict[str, Any]], max_rows: int = 100
) -> tuple[list[dict[str, Any]], int]:
    """Deterministically sort trades chronologically and return the latest `max_rows`."""
    indexed = list(enumerate(trades))
    indexed.sort(
        key=lambda pair: (
            str(pair[1].get("trade_date") or ""),
            str(pair[1].get("symbol") or ""),
            str(pair[1].get("side", pair[1].get("action", ""))),
            pair[0],
        )
    )
    sorted_all = [item for _, item in indexed]
    total = len(sorted_all)
    return (sorted_all[-max_rows:] if total > max_rows else sorted_all), total


def _basket_display(req: ResearchReportExportRequest) -> str:
    if req.basket:
        if len(req.basket) <= 5:
            return ", ".join(req.basket)
        return f"{', '.join(req.basket[:5])} (+{len(req.basket) - 5} more)"
    return req.symbol


def _contains_non_latin1(text: str) -> bool:
    return any(ord(ch) > 255 for ch in text)


def export_trades_csv_bytes(trades: list[dict[str, Any]]) -> bytes:
    """Export full trade blotter as UTF-8 BOM CSV with stable chronological ordering."""
    ordered, _ = _sort_and_tail_trades(trades, max_rows=max(1, len(trades)))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "trade_date",
            "symbol",
            "side",
            "quantity",
            "price",
            "gross_amount",
            "fee",
            "slippage_cost",
            "status",
            "reason",
        ]
    )
    for tr in ordered:
        def _cell(v: Any) -> str:
            s = str(v if v is not None else "")
            if s.startswith(("=", "+", "-", "@", "\t", "\r")):
                return "'" + s
            return s

        writer.writerow(
            [
                _cell(tr.get("trade_date", "")),
                _cell(tr.get("symbol", "")),
                _cell(tr.get("side", tr.get("action", ""))),
                tr.get("quantity", tr.get("suggested_qty", "")),
                tr.get("price", tr.get("latest_price", "")),
                tr.get("gross_amount", ""),
                tr.get("fee", tr.get("estimated_fee_base", "")),
                tr.get("slippage_cost", ""),
                _cell(tr.get("status", "")),
                _cell(tr.get("reason", "")),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _render_inline_svg_chart(series: list[dict[str, Any]]) -> str:
    """Render deterministic pure-matte inline SVG equity (+ benchmark) curve."""
    width = 860
    height = 240
    pad_l = 46
    pad_r = 18
    pad_t = 18
    pad_b = 28
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    if len(series) < 2:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            'width="100%" height="220" role="img" aria-label="NAV Curve">'
            f'<rect x="0" y="0" width="{width}" height="{height}" fill="#0D0D0D" stroke="#262626"/>'
            '<text x="430" y="122" text-anchor="middle" fill="#A3A3A3" '
            'font-size="13">Insufficient Curve Points</text></svg>'
        )

    navs = [_extract_nav_value(p) for p in series]
    benches = [
        float(p["benchmark_nav"])
        for p in series
        if p.get("benchmark_nav") is not None
    ]
    all_vals = navs + benches
    v_min = min(all_vals)
    v_max = max(all_vals)
    if abs(v_max - v_min) < 1e-6:
        v_min -= 0.05
        v_max += 0.05

    def _xy(idx: int, val: float) -> tuple[float, float]:
        x = pad_l + (idx / max(1, len(series) - 1)) * plot_w
        y = pad_t + plot_h - ((val - v_min) / (v_max - v_min)) * plot_h
        return round(x, 2), round(y, 2)

    main_pts = " ".join(f"{x},{y}" for x, y in (_xy(i, navs[i]) for i in range(len(series))))

    bench_poly = ""
    if len(benches) == len(series):
        b_pts = " ".join(
            f"{x},{y}"
            for x, y in (_xy(i, float(series[i]["benchmark_nav"])) for i in range(len(series)))
        )
        bench_poly = (
            f'<polyline fill="none" stroke="#888888" stroke-width="1.5" '
            f'stroke-dasharray="4 3" points="{b_pts}"/>'
        )

    first_d = html.escape(str(series[0].get("trade_date") or ""))
    last_d = html.escape(str(series[-1].get("trade_date") or ""))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'width="100%" height="230" role="img" aria-label="NAV Trajectory Chart">'
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#0D0D0D" stroke="#262626"/>'
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" '
        f'y2="{pad_t + plot_h}" stroke="#2A2A2A"/>'
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - pad_r}" '
        f'y2="{pad_t + plot_h}" stroke="#2A2A2A"/>'
        f'<text x="8" y="{pad_t + 10}" fill="#A3A3A3" font-size="11">{v_max:.3f}</text>'
        f'<text x="8" y="{pad_t + plot_h}" fill="#A3A3A3" font-size="11">{v_min:.3f}</text>'
        f'<text x="{pad_l}" y="{height - 8}" fill="#A3A3A3" font-size="11">{first_d}</text>'
        f'<text x="{width - pad_r}" y="{height - 8}" text-anchor="end" '
        f'fill="#A3A3A3" font-size="11">{last_d}</text>'
        f"{bench_poly}"
        f'<polyline fill="none" stroke="#C8F135" stroke-width="2.2" points="{main_pts}"/>'
        "</svg>"
    )


def _export_markdown(
    req: ResearchReportExportRequest, version: str, generated_at: str
) -> tuple[bytes, int, int]:
    basket_txt = _basket_display(req)
    eff_ver = req.engine_version or version
    lines: list[str] = [
        f"# {req.title}",
        "",
        f"> Generated by **Market Insight Engine v{eff_ver}** at `{generated_at}` (Offline)",
        "",
        "## Provenance & Snapshot Metadata",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| Report Type | `{req.report_type}` |",
        f"| Run ID | `{req.run_id or 'N/A'}` |",
        f"| Symbol / Basket ({len(req.basket) if req.basket else 1}) | `{basket_txt}` |",
        f"| Price Adjustment (`adj_type`) | `{req.adj_type}` |",
        f"| Storage `write_epoch` | `{req.write_epoch}` |",
        f"| Data Snapshot SHA-256 | `{req.data_snapshot_sha256 or 'N/A'}` |",
        f"| Model ID | `{req.model_id or 'N/A'}` |",
        f"| Model SHA-256 | `{req.model_sha256 or 'N/A'}` |",
        f"| Engine Version | `v{eff_ver}` |",
        "",
    ]
    if req.basket:
        lines.extend(["### Basket Constituents", "", ", ".join(f"`{s}`" for s in req.basket), ""])
    if req.model_provenance:
        lines.extend(
            [
                "### Per-Symbol Model Provenance",
                "",
                "| Symbol | Model ID | Horizon | Target | Benchmark | OOS Eligible |",
                "| :--- | :--- | ---: | :--- | :--- | ---: |",
            ]
        )
        for mp in req.model_provenance:
            lines.append(
                f"| `{mp.get('symbol','')}` | `{mp.get('model_id','')}` | {mp.get('horizon','')} | "
                f"`{mp.get('target_mode', 'close_to_close')}` | "
                f"`{mp.get('benchmark_symbol', 'N/A')}` | "
                f"{mp.get('oos_eligible_count','N/A')} |"
            )
        lines.append("")
    if req.notes.strip():
        lines.extend(["## Notes", "", req.notes.strip(), ""])

    lines.extend(["## Performance Metrics", "", "| Metric | Value |", "| :--- | :--- |"])
    for k, v in req.metrics.items():
        lines.append(f"| `{k}` | `{v}` |")
    lines.append("")

    tail_trades, total_trades = _sort_and_tail_trades(req.trades, max_rows=100)
    if tail_trades:
        lines.extend(
            [
                f"## Trade / Rebalance Log (Latest {len(tail_trades)} of {total_trades})",
                "",
                "| Date | Symbol | Side | Qty | Price | Fee | Status |",
                "| :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
            ]
        )
        for tr in tail_trades:
            side_val = tr.get("side", tr.get("action", ""))
            qty_val = tr.get("quantity", tr.get("suggested_qty", ""))
            px_val = tr.get("price", tr.get("latest_price", ""))
            fee_val = tr.get("fee", tr.get("estimated_fee_base", ""))
            lines.append(
                f"| {tr.get('trade_date', '')} | {tr.get('symbol', '')} | "
                f"{side_val} | {qty_val} | {px_val} | {fee_val} | "
                f"{tr.get('status', '')} |"
            )
        if total_trades > len(tail_trades):
            lines.extend(
                [
                    "",
                    f"> Showing latest {len(tail_trades)} of {total_trades} total trades. "
                    "Export format=`csv` for complete blotter.",
                ]
            )
        lines.append("")

    return "\n".join(lines).encode("utf-8"), total_trades, len(tail_trades)


def _export_html(
    req: ResearchReportExportRequest, version: str, generated_at: str
) -> tuple[bytes, int, int]:
    esc = html.escape
    svg = _render_inline_svg_chart(req.series)
    basket_txt = _basket_display(req)
    eff_ver = req.engine_version or version
    metric_rows = "".join(
        f"<tr><td class='k'>{esc(str(k))}</td><td class='v'>{esc(str(v))}</td></tr>"
        for k, v in req.metrics.items()
    )
    tail_trades, total_trades = _sort_and_tail_trades(req.trades, max_rows=100)
    trade_rows = "".join(
        "<tr>"
        f"<td>{esc(str(tr.get('trade_date', '')))}</td>"
        f"<td>{esc(str(tr.get('symbol', '')))}</td>"
        f"<td>{esc(str(tr.get('side', tr.get('action', ''))))}</td>"
        f"<td class='num'>{esc(str(tr.get('quantity', tr.get('suggested_qty', ''))))}</td>"
        f"<td class='num'>{esc(str(tr.get('price', tr.get('latest_price', ''))))}</td>"
        f"<td class='num'>{esc(str(tr.get('fee', tr.get('estimated_fee_base', ''))))}</td>"
        f"<td>{esc(str(tr.get('status', '')))}</td>"
        "</tr>"
        for tr in tail_trades
    )
    notes_html = (
        f"<section class='card'><h2>Notes</h2><p>{esc(req.notes)}</p></section>"
        if req.notes.strip()
        else ""
    )
    basket_html = (
        f"<div style='grid-column:1/-1'>Basket ({len(req.basket)}): "
        f"<code>{esc(', '.join(req.basket))}</code></div>"
        if req.basket
        else ""
    )
    trunc_note = (
        f"<p class='meta'>Showing latest {len(tail_trades)} of {total_trades} "
        "total trades. Export CSV for complete blotter.</p>"
        if total_trades > len(tail_trades)
        else ""
    )
    doc = f"""<!doctype html>
<html lang="{esc(req.language)}">
<head>
<meta charset="utf-8"/>
<meta http-equiv="Content-Security-Policy"
  content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:;"/>
<title>{esc(req.title)}</title>
<style>
:root {{ color-scheme: dark; }}
body {{
  margin: 0; padding: 24px; background: #000000; color: #F5F5F5;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Microsoft YaHei", sans-serif;
  font-size: 14px; line-height: 1.5;
}}
.wrap {{ max-width: 980px; margin: 0 auto; }}
.card {{ background: #101010; border: 1px solid #262626; padding: 16px 18px; margin-bottom: 16px; }}
h1 {{ margin: 0 0 6px; font-size: 20px; color: #C8F135; }}
h2 {{
  margin: 0 0 10px; font-size: 14px; text-transform: uppercase;
  letter-spacing: 0.06em; color: #D4D4D4;
}}
.meta {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px; font-size: 12px; color: #A3A3A3;
}}
.meta code {{ color: #F5F5F5; font-family: ui-monospace, Consolas, monospace; }}
table {{
  width: 100%; border-collapse: collapse;
  font-variant-numeric: tabular-nums; font-size: 13px;
}}
th, td {{ border-bottom: 1px solid #222222; padding: 6px 8px; text-align: left; }}
th {{ color: #A3A3A3; font-weight: 600; }}
td.num {{ text-align: right; font-family: ui-monospace, Consolas, monospace; }}
td.k {{ color: #B3B3B3; width: 42%; }}
td.v {{ font-family: ui-monospace, Consolas, monospace; color: #C8F135; }}
@media print {{
  body {{ background: #FFFFFF; color: #111111; }}
  .card {{ background: #FFFFFF; border-color: #CCCCCC; }}
  h1 {{ color: #000000; }}
  td.v {{ color: #000000; }}
}}
</style>
</head>
<body>
<div class="wrap">
  <section class="card">
    <h1>{esc(req.title)}</h1>
    <div class="meta">
      <div>Version: <code>v{esc(eff_ver)}</code></div>
      <div>Run ID: <code>{esc(req.run_id or 'N/A')}</code></div>
      <div>Symbol: <code>{esc(basket_txt)}</code></div>
      <div>Adjustment: <code>{esc(req.adj_type)}</code></div>
      <div>Write Epoch: <code>{esc(str(req.write_epoch))}</code></div>
      <div>Snapshot SHA-256: <code>{esc(req.data_snapshot_sha256 or 'N/A')}</code></div>
      <div>Model ID: <code>{esc(req.model_id or 'N/A')}</code></div>
      <div>Model SHA-256: <code>{esc(req.model_sha256 or 'N/A')}</code></div>
      <div>Generated: <code>{esc(generated_at)}</code></div>
      {basket_html}
    </div>
  </section>
  {notes_html}
  <section class="card">
    <h2>Equity / NAV Curve</h2>
    {svg}
  </section>
  <section class="card">
    <h2>Key Performance Metrics</h2>
    <table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>{metric_rows}</tbody></table>
  </section>
  <section class="card">
    <h2>Trade Log (Latest {len(tail_trades)} of {total_trades})</h2>
    {trunc_note}
    <table>
      <thead>
        <tr>
          <th>Date</th><th>Symbol</th><th>Side</th>
          <th style="text-align:right">Qty</th>
          <th style="text-align:right">Price</th>
          <th style="text-align:right">Fee</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>{trade_rows or '<tr><td colspan="7">No trades recorded</td></tr>'}</tbody>
    </table>
  </section>
</div>
</body>
</html>"""
    return doc.encode("utf-8"), total_trades, len(tail_trades)


def _pdf_escape(text: str) -> str:
    ascii_safe = text.encode("latin-1", "replace").decode("latin-1")
    return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _export_pdf(
    req: ResearchReportExportRequest, version: str, generated_at: str
) -> tuple[bytes, int, int, str]:
    """
    Pure-Python deterministic multi-page `%PDF-1.4` writer (zero third-party dependencies).
    Renders header, provenance block, vector NAV polyline, FULL metrics summary, and latest
    100 trades across paginated pages. Explicitly warns when CJK characters require fallback
    because no bundled CJK Type0/TrueType font is embedded in pure stdlib Type1 PDF mode.
    """
    eff_ver = req.engine_version or version
    basket_txt = _basket_display(req)
    export_warning = ""
    if (
        _contains_non_latin1(req.title)
        or _contains_non_latin1(req.notes)
        or _contains_non_latin1(basket_txt)
    ):
        export_warning = (
            "CJK font is not embedded in stdlib PDF mode; non-Latin-1 glyphs were replaced "
            "with '?'. Export UTF-8 HTML or Markdown for full CJK fidelity."
        )

    pages_cmds: list[list[str]] = []
    cmds: list[str] = []
    # Dark header banner
    cmds.append("0.07 0.07 0.07 rg 36 742 523 64 re f")
    cmds.append(
        "0.78 0.95 0.21 rg BT /F2 15 Tf 48 782 Td "
        f"({_pdf_escape(req.title[:80])}) Tj ET"
    )
    subtitle = (
        f"Market Insight Engine v{eff_ver} | Run={req.run_id or 'N/A'} | "
        f"Symbol={basket_txt[:40]} | adj_type={req.adj_type}"
    )
    cmds.append("0.85 0.85 0.85 rg BT /F1 9 Tf 48 762 Td " f"({_pdf_escape(subtitle)}) Tj ET")
    prov_line = (
        f"Snapshot={(req.data_snapshot_sha256 or 'N/A')[:24]} | "
        f"Model={req.model_id or 'N/A'} | write_epoch={req.write_epoch} | {generated_at}"
    )
    cmds.append("0.72 0.72 0.72 rg BT /F1 8 Tf 48 749 Td " f"({_pdf_escape(prov_line)}) Tj ET")

    # Vector NAV Chart Box (y: 545..720, x: 40..555)
    bx, by, bw, bh = 40.0, 545.0, 515.0, 175.0
    cmds.append("0.96 0.96 0.96 rg " f"{bx:.1f} {by:.1f} {bw:.1f} {bh:.1f} re f")
    cmds.append("0.75 0.75 0.75 RG 0.8 w " f"{bx:.1f} {by:.1f} {bw:.1f} {bh:.1f} re S")
    cmds.append("0.15 0.15 0.15 rg BT /F2 10 Tf 46 704 Td (NAV / Equity Trajectory) Tj ET")

    if len(req.series) >= 2:
        vals = [_extract_nav_value(p) for p in req.series]
        v_min, v_max = min(vals), max(vals)
        if abs(v_max - v_min) < 1e-6:
            v_min -= 0.05
            v_max += 0.05
        px0, py0, pw, ph = bx + 16.0, by + 18.0, bw - 32.0, bh - 40.0
        pts_cmds: list[str] = ["0.08 0.35 0.15 RG 1.6 w"]
        for i, val in enumerate(vals):
            x = px0 + (i / max(1, len(vals) - 1)) * pw
            y = py0 + ((val - v_min) / (v_max - v_min)) * ph
            op = "m" if i == 0 else "l"
            pts_cmds.append(f"{x:.2f} {y:.2f} {op}")
        pts_cmds.append("S")
        cmds.extend(pts_cmds)
        cmds.append(
            "0.25 0.25 0.25 rg BT /F1 8 Tf "
            f"{px0:.1f} {by + 6:.1f} Td "
            f"(Min={v_min:.3f}  Max={v_max:.3f}  Points={len(vals)}) Tj ET"
        )

    y_cur = 522.0
    if export_warning:
        cmds.append(
            "0.65 0.15 0.15 rg BT /F1 8 Tf 40 526 Td "
            f"(NOTE: {_pdf_escape(export_warning)}) Tj ET"
        )
        y_cur = 508.0

    # Paginated KPI Metrics Table (ALL metrics, no silent 18-item cap!)
    cmds.append(
        f"0.10 0.10 0.10 rg BT /F2 11 Tf 40 {y_cur:.1f} Td "
        "(Performance & Risk Summary) Tj ET"
    )
    y_cur -= 16.0
    items = list(req.metrics.items())
    for idx, (k, v) in enumerate(items):
        if y_cur < 56.0:
            pages_cmds.append(cmds)
            cmds = [
                "0.10 0.10 0.10 rg BT /F2 10 Tf 40 800 Td "
                "(Performance & Risk Summary (cont.)) Tj ET"
            ]
            y_cur = 780.0
        col_x = 40.0 if idx % 2 == 0 else 305.0
        cmds.append(
            "0.15 0.15 0.15 rg BT /F1 9 Tf "
            f"{col_x:.1f} {y_cur:.1f} Td ({_pdf_escape(f'{k}: {v}'[:52])}) Tj ET"
        )
        if idx % 2 == 1:
            y_cur -= 14.0
    if len(items) % 2 == 1:
        y_cur -= 14.0

    # Paginated Trade Log (Latest 100 chronologically sorted, no silent 18-row cap!)
    tail_trades, total_trades = _sort_and_tail_trades(req.trades, max_rows=100)
    y_cur -= 10.0
    if y_cur < 80.0:
        pages_cmds.append(cmds)
        cmds = []
        y_cur = 800.0
    cmds.append(
        "0.10 0.10 0.10 rg BT /F2 11 Tf "
        f"40 {y_cur:.1f} Td (Trades: Latest {len(tail_trades)} of {total_trades}) Tj ET"
    )
    y_cur -= 14.0
    for tr in tail_trades:
        if y_cur < 44.0:
            pages_cmds.append(cmds)
            cmds = [
                "0.10 0.10 0.10 rg BT /F2 10 Tf 40 800 Td "
                f"(Trades (cont. {len(tail_trades)} of {total_trades})) Tj ET"
            ]
            y_cur = 780.0
        side_txt = tr.get("side", tr.get("action", ""))
        qty_txt = tr.get("quantity", tr.get("suggested_qty", ""))
        px_txt = tr.get("price", tr.get("latest_price", ""))
        row_txt = (
            f"{tr.get('trade_date', '')}  {tr.get('symbol', '')}  "
            f"{side_txt}  qty={qty_txt}  px={px_txt}  {tr.get('status', '')}"
        )
        cmds.append(
            "0.20 0.20 0.20 rg BT /F1 8 Tf "
            f"40 {y_cur:.1f} Td ({_pdf_escape(row_txt[:104])}) Tj ET"
        )
        y_cur -= 12.0
    pages_cmds.append(cmds)

    # Assemble multi-page PDF object graph:
    # 1: Catalog, 2: Pages, 3: F1, 4: F2, then pairs of (Page, Content)
    num_pages = len(pages_cmds)
    page_obj_ids = [5 + i * 2 for i in range(num_pages)]
    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_ref}] /Count {num_pages} >>\nendobj\n".encode(
            "ascii"
        ),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
    ]
    for i, p_cmds in enumerate(pages_cmds):
        p_id = 5 + i * 2
        c_id = p_id + 1
        footer = (
            f"0.45 0.45 0.45 rg BT /F1 7 Tf 40 22 Td "
            f"(Page {i + 1} / {num_pages}  |  "
            f"Showing {len(tail_trades)} of {total_trades} trades) Tj ET"
        )
        stream_bytes = ("\n".join(p_cmds + [footer]) + "\n").encode("latin-1", "replace")
        objects.append(
            (
                f"{p_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                f"/Contents {c_id} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{c_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        )

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer_str = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    )
    buf.extend(trailer_str.encode("ascii"))
    return bytes(buf), total_trades, len(tail_trades), export_warning


def export_research_report(req: ResearchReportExportRequest) -> GeneratedReportPayload:
    """Build deterministic offline Markdown, HTML, PDF, or CSV research report payload."""
    version = APP_VERSION
    generated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    id_part = req.run_id or _safe_filename_stem(req.symbol)[:16]
    stem = _safe_filename_stem(f"mie_{req.report_type}_{id_part}_{version}")
    warning = ""
    cjk_ok = True

    if req.format == "csv":
        raw_bytes = export_trades_csv_bytes(req.trades)
        total_tr = len(req.trades)
        shown_tr = total_tr
        ext, media_type = "csv", "text/csv; charset=utf-8"
    elif req.format == "markdown":
        raw_bytes, total_tr, shown_tr = _export_markdown(req, version, generated_at)
        ext, media_type = "md", "text/markdown; charset=utf-8"
    elif req.format == "html":
        raw_bytes, total_tr, shown_tr = _export_html(req, version, generated_at)
        ext, media_type = "html", "text/html; charset=utf-8"
    else:
        raw_bytes, total_tr, shown_tr, warning = _export_pdf(req, version, generated_at)
        cjk_ok = not bool(warning)
        ext, media_type = "pdf", "application/pdf"

    digest = hashlib.sha256(raw_bytes).hexdigest()
    return GeneratedReportPayload(
        filename=f"{stem}.{ext}",
        media_type=media_type,
        content_bytes=raw_bytes,
        sha256=digest,
        version=req.engine_version or version,
        cjk_font_available=cjk_ok,
        export_warning=warning,
        total_trades=total_tr,
        displayed_trades=shown_tr,
    )
