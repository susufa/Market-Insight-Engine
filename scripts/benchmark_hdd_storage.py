"""
scripts/benchmark_hdd_storage.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Full-scale reproducible performance benchmark & CI regression gate (`v0.9.12`).

Runs entirely inside an isolated temporary directory (auto-cleaned on exit;
never touches workspace `/data/`) across:
- `--scale full`: 1,000 symbols x 120 daily bars + 10,000 bilingual news items
  + multi-trade portfolio ledger + 5-symbol A-share constrained backtest basket
- `--scale quick`: 80 symbols x 90 daily bars + 300 news items (fast smoke)

Measures exact `P50 / P95 / P99` latency (ms) and pass/fail status against
configurable CI thresholds for all 8 core scenarios:
1. `quote`
2. `indices_summary`
3. `breadth`
4. `indicators`
5. `news_hybrid_rrf`
6. `event_study`
7. `portfolio_nav`
8. `backtest_multi_symbol`

Usage:
    .\\.cache\\.venv\\Scripts\\python.exe scripts/benchmark_hdd_storage.py ^
        --scale full --check-thresholds
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
for _p in (str(_SRC_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from analysis.backtest import (  # noqa: E402
    BacktestAllocationInput,
    BacktestRunRequest,
    run_vectorized_backtest,
)
from analysis.breadth import StockSnapshot, compute_market_breadth  # noqa: E402
from analysis.indicators.engine import IndicatorEngine  # noqa: E402
from core.entities import (  # noqa: E402
    AdjustType,
    DataOrigin,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.version import APP_VERSION  # noqa: E402
from news.event_study import run_event_study  # noqa: E402
from news.semantic_search import get_news_semantic_index_manager  # noqa: E402
from portfolio.engine import PortfolioLedgerEngine  # noqa: E402
from portfolio.entities import (  # noqa: E402
    PortfolioAccountCreateRequest,
    PortfolioTradeCreateRequest,
)
from portfolio.nav import compute_portfolio_nav  # noqa: E402
from storage.composite_engine import CompositeStorageEngine  # noqa: E402

DEFAULT_P95_THRESHOLDS_MS: dict[str, float] = {
    "quote": 150.0,
    "indices_summary": 250.0,
    "breadth": 200.0,
    "indicators": 150.0,
    "news_hybrid_rrf": 500.0,
    "event_study": 2000.0,
    "portfolio_nav": 1000.0,
    "backtest_multi_symbol": 3000.0,
}

_NEWS_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    (
        "半导体晶圆代工产能利用率回升",
        "AI 芯片与算力需求带动先进制程订单增长，季度毛利率预计稳步改善。",
        "ai",
    ),
    (
        "央行维持流动性合理充裕",
        "公开市场逆回购操作平滑季末资金面，银行间利率中枢保持稳定。",
        "finance",
    ),
    (
        "Federal Reserve signals data-dependent rate path",
        "FOMC policymakers highlight inflation moderation and resilient payroll momentum.",
        "finance",
    ),
    (
        "新能源汽车出口量同比大幅提升",
        "海外电池产业链布局加速，头部整车及储能企业交付量创新高。",
        "finance",
    ),
    (
        "地缘贸易关税预期升温引发大宗波动",
        "全球供应链再平衡加速，避险资产与航运价格出现阶段性上行。",
        "geopolitics",
    ),
    (
        "Large language model inference cost declines sharply",
        "Enterprise software adoption accelerates as quantized GPU clusters lift throughput.",
        "ai",
    ),
)


def _pct(ordered: list[float], p: float) -> float:
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * max(0.0, min(1.0, p))
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo), 3)


def summarize_samples(samples_ms: list[float]) -> dict[str, Any]:
    ordered = sorted(max(0.0, float(x)) for x in samples_ms)
    total_s = sum(ordered) / 1000.0
    return {
        "iterations": len(ordered),
        "avg_ms": round(statistics.mean(ordered), 3) if ordered else 0.0,
        "p50_ms": _pct(ordered, 0.50),
        "p95_ms": _pct(ordered, 0.95),
        "p99_ms": _pct(ordered, 0.99),
        "max_ms": round(ordered[-1], 3) if ordered else 0.0,
        "ops_per_sec": round(len(ordered) / total_s, 2) if total_s > 0 else 0.0,
    }


def evaluate_thresholds(
    scenarios: dict[str, dict[str, Any]],
    thresholds_ms: dict[str, float] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Compare measured P95 values against CI latency gates."""
    limits = thresholds_ms or DEFAULT_P95_THRESHOLDS_MS
    checks: list[dict[str, Any]] = []
    all_ok = True
    for name, limit in limits.items():
        row = scenarios.get(name)
        if row is None:
            checks.append(
                {
                    "scenario": name,
                    "p95_ms": None,
                    "threshold_ms": limit,
                    "passed": False,
                    "reason": "missing_scenario",
                }
            )
            all_ok = False
            continue
        p95 = float(row.get("p95_ms", 0.0))
        ok = p95 <= limit
        if not ok:
            all_ok = False
        checks.append(
            {
                "scenario": name,
                "p95_ms": p95,
                "threshold_ms": limit,
                "passed": ok,
            }
        )
    return all_ok, checks


def _build_bars(
    symbol: str,
    start_dt: datetime,
    days: int,
    *,
    seed_offset: int,
    adj_type: AdjustType = AdjustType.QFQ,
) -> list[MarketBar]:
    bars: list[MarketBar] = []
    price = 15.0 + float(seed_offset % 120)
    for d in range(days):
        ts = start_dt + timedelta(days=d)
        drift = math.sin((d + seed_offset) * 0.13) * 0.015 + 0.001
        price = max(1.0, round(price * (1.0 + drift), 4))
        vol = float(10000 + ((seed_offset + d) % 400) * 50)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=adj_type,
                ts=ts,
                open=round(price * 0.996, 4),
                high=round(price * 1.012, 4),
                low=round(price * 0.988, 4),
                close=price,
                volume=vol,
                amount=round(price * vol, 4),
                source_id="benchmark",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


async def _seed_news_bulk(
    storage: CompositeStorageEngine,
    news_count: int,
    symbols: list[str],
    anchor_dt: datetime,
) -> None:
    batch_size = 500
    event_types = ("earnings", "policy", "product", "macro")
    sentiments = ("positive", "neutral", "negative")
    sql_item = """
        INSERT OR IGNORE INTO news_items (
            news_id, url_hash, title, summary, source_name, source_tier,
            category, published_at, related_symbols_json, raw_url,
            provider_id, language, created_at, latest_analysis_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    sql_sym = "INSERT OR IGNORE INTO news_item_symbols (news_id, symbol) VALUES (?, ?)"
    sql_ana = """
        INSERT OR IGNORE INTO news_analyses (
            analysis_id, news_id, model_provider, model_name,
            authenticity_score, importance_level, sentiment_polarity,
            price_reaction_json, summary_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    async with storage.sqlite._acquire_write_lock():
        conn = storage.sqlite.conn
        for offset in range(0, news_count, batch_size):
            end = min(news_count, offset + batch_size)
            item_rows: list[tuple[Any, ...]] = []
            sym_rows: list[tuple[str, str]] = []
            ana_rows: list[tuple[Any, ...]] = []
            for i in range(offset, end):
                title_base, summary_base, cat = _NEWS_TEMPLATES[i % len(_NEWS_TEMPLATES)]
                sym = symbols[i % min(len(symbols), 40)]
                pub_dt = anchor_dt - timedelta(days=(i % 60) + 6, hours=i % 20)
                pub_iso = pub_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                nid = f"nws_bench_{i:06d}"
                uh = hashlib.sha256(f"https://example.invalid/news/{i}".encode()).hexdigest()
                title = f"{title_base} [{sym}] #{i}"
                summary = f"{summary_base} 相关标的 {sym}，序号 {i}。"
                lang = "en" if title_base.isascii() else "zh"
                has_ana = i < min(news_count, 240)
                aid = f"ana_bench_{i:06d}" if has_ana else None
                item_rows.append(
                    (
                        nid,
                        uh,
                        title,
                        summary,
                        "BenchWire",
                        "tier1_wire",
                        cat,
                        pub_iso,
                        json.dumps([sym]),
                        f"https://example.invalid/news/{i}",
                        "bench_seed",
                        lang,
                        pub_iso,
                        aid,
                    )
                )
                sym_rows.append((nid, sym))
                if has_ana and aid is not None:
                    ana_rows.append(
                        (
                            aid,
                            nid,
                            "offline",
                            "bench-offline",
                            0.88,
                            "P1",
                            sentiments[i % len(sentiments)],
                            "{}",
                            json.dumps(
                                {
                                    "event_type": event_types[i % len(event_types)],
                                    "summary_zh": summary,
                                },
                                ensure_ascii=False,
                            ),
                            pub_iso,
                        )
                    )
            await conn.executemany(sql_item, item_rows)
            await conn.executemany(sql_sym, sym_rows)
            if ana_rows:
                await conn.executemany(sql_ana, ana_rows)
        await conn.commit()
        if storage.sqlite._fts_tokenizer != "none":
            await conn.execute("INSERT INTO news_fts(news_fts) VALUES('rebuild');")
            await conn.commit()


async def run_benchmark(*, scale: str = "full", io_profile: str = "ssd") -> dict[str, Any]:
    if scale == "full":
        symbol_count = 1000
        hist_days = 120
        news_count = 10000
        quote_iters = 50
        index_iters = 20
        breadth_iters = 15
        ind_iters = 25
        search_iters = 20
        es_iters = 5
        nav_iters = 6
        bt_iters = 5
    else:
        symbol_count = 80
        hist_days = 90
        news_count = 300
        quote_iters = 15
        index_iters = 6
        breadth_iters = 6
        ind_iters = 10
        search_iters = 8
        es_iters = 3
        nav_iters = 3
        bt_iters = 3

    rng = random.Random(20260912)
    symbols = [f"{600000 + i:06d}.SH" for i in range(symbol_count)]
    bench_symbol = "000300.SH"
    index_symbols = ["000300.SH", "000001.SH", "399001.SZ"]
    basket = symbols[:5]
    end_anchor = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start_dt = end_anchor - timedelta(days=hist_days)

    with tempfile.TemporaryDirectory(prefix="mie_bench_0912_") as tmp_str:
        tmp_root = Path(tmp_str)
        engine = CompositeStorageEngine(data_root=tmp_root / "data", io_profile=io_profile)
        await engine.initialise()
        try:
            # 1. Seed securities metadata & bars across 1,000+ symbols (Cold/Hot tiered Parquet)
            t_seed0 = time.perf_counter()
            sec_objs = [
                Security(
                    symbol=sym,
                    name=f"Synth {sym}",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="stock",
                    industry=f"Sector-{idx % 12}",
                    currency="CNY",
                )
                for idx, sym in enumerate(symbols)
            ]
            for isym in index_symbols:
                sec_objs.append(
                    Security(
                        symbol=isym,
                        name=f"Index {isym}",
                        market=Market.INDEX,
                        region="CN",
                        exchange="SSE",
                        asset_type="index",
                        industry="Index",
                        currency="CNY",
                    )
                )
            await engine.sqlite.upsert_securities(sec_objs)

            # Write all symbols' bars efficiently via batched write queue + compaction
            engine.write_queue.start()
            snapshots: list[StockSnapshot] = []
            for idx, sym in enumerate(symbols):
                bars = _build_bars(sym, start_dt, hist_days, seed_offset=idx)
                engine.write_queue.submit(bars, immediate=False)
                last_b = bars[-1]
                prev_b = bars[-2]
                snapshots.append(
                    StockSnapshot(
                        symbol=sym,
                        close=last_b.close,
                        prev_close=prev_b.close,
                        volume=last_b.volume,
                    )
                )
            for idx, isym in enumerate(index_symbols):
                engine.write_queue.submit(
                    _build_bars(isym, start_dt, hist_days, seed_offset=5000 + idx),
                    immediate=False,
                )
            await engine.flush_writes()
            await engine.compact_storage(force=True)

            # 2. Seed 10,000+ bilingual news & build offline semantic index
            await _seed_news_bulk(engine, news_count, symbols, end_anchor)
            sem_mgr = get_news_semantic_index_manager(engine.sqlite.db_path)
            await sem_mgr.ensure_index(engine.sqlite, force=True)

            # 3. Seed multi-trade portfolio ledger
            ledger = PortfolioLedgerEngine(storage=engine)
            acc = await ledger.create_account(
                PortfolioAccountCreateRequest(
                    name="BenchPortfolio",
                    base_currency="CNY",
                    initial_cash="1000000",
                )
            )
            acc_id = acc.account_id
            for offset_idx, sym in enumerate(basket):
                d_buy = (start_dt + timedelta(days=5 + offset_idx * 4)).strftime("%Y-%m-%d")
                await ledger.create_trade(
                    PortfolioTradeCreateRequest(
                        account_id=acc_id,
                        trade_type="BUY",
                        symbol=sym,
                        quantity="1000",
                        price=str(25.0 + offset_idx * 3.0),
                        trade_date=d_buy,
                        fee="5",
                    )
                )
            seed_s = round(time.perf_counter() - t_seed0, 3)

            # ---- Scenario 1: quote (read_tail + coverage lookup) ----
            quote_ms: list[float] = []
            sample_syms = [rng.choice(symbols) for _ in range(quote_iters)]
            for sym in sample_syms:
                t0 = time.perf_counter()
                df_q = await engine.aread_tail(sym, Timeframe.D1, 2)
                await engine.sqlite.get_coverage(sym, Timeframe.D1)
                quote_ms.append((time.perf_counter() - t0) * 1000.0)
                assert not df_q.is_empty()

            # ---- Scenario 2: indices/summary (multi-index tail batch) ----
            idx_ms: list[float] = []
            for _ in range(index_iters):
                t0 = time.perf_counter()
                batch = await engine.aread_tail_batch(index_symbols, Timeframe.D1, 2)
                idx_ms.append((time.perf_counter() - t0) * 1000.0)
                assert len(batch) == len(index_symbols)

            # ---- Scenario 3: breadth (full cross-section) ----
            breadth_ms: list[float] = []
            for _ in range(breadth_iters):
                t0 = time.perf_counter()
                rpt = compute_market_breadth(snapshots, end_anchor)
                breadth_ms.append((time.perf_counter() - t0) * 1000.0)
                assert rpt.total_universe_count == symbol_count

            # ---- Scenario 4: indicators (IndicatorEngine.compute_all) ----
            ind_engine = IndicatorEngine()
            ind_bars_cache = await engine.read_bars(
                symbols[0],
                Timeframe.D1,
                start_dt - timedelta(days=1),
                end_anchor + timedelta(days=1),
            )
            ind_ms: list[float] = []
            for _ in range(ind_iters):
                t0 = time.perf_counter()
                ind_df = ind_engine.compute_all(ind_bars_cache)
                ind_ms.append((time.perf_counter() - t0) * 1000.0)
                assert not ind_df.is_empty()

            # ---- Scenario 5: News FTS5 + offline semantic hybrid RRF ----
            queries = (
                "AI 算力 半导体",
                "央行 流动性 利率",
                "Federal Reserve inflation",
                "新能源汽车 出口",
                "地缘 关税 供应链",
            )
            news_ms: list[float] = []
            for i in range(search_iters):
                q = queries[i % len(queries)]
                t0 = time.perf_counter()
                res = await sem_mgr.search(engine.sqlite, q=q, mode="hybrid", limit=20)
                news_ms.append((time.perf_counter() - t0) * 1000.0)
                assert len(res["items"]) > 0

            # ---- Scenario 6: T-1 ~ T+5 Event Study ----
            es_ms: list[float] = []
            for _ in range(es_iters):
                t0 = time.perf_counter()
                es_res = await run_event_study(engine, benchmark=bench_symbol)
                es_ms.append((time.perf_counter() - t0) * 1000.0)
                assert es_res.valid_sample_count >= 0

            # ---- Scenario 7: Portfolio TWR / MWR (XIRR) historical NAV ----
            nav_ms: list[float] = []
            for i in range(nav_iters):
                if i > 0:
                    engine.bump_write_epoch()
                t0 = time.perf_counter()
                nav_res = await compute_portfolio_nav(
                    engine,
                    ledger,
                    account_id=acc_id,
                    cost_method="fifo",
                    benchmark=bench_symbol,
                )
                nav_ms.append((time.perf_counter() - t0) * 1000.0)
                assert len(nav_res.series) > 0

            # ---- Scenario 8: Multi-symbol vectorized strategy backtest ----
            bt_req = BacktestRunRequest(
                allocations=[BacktestAllocationInput(symbol=s, weight=1.0) for s in basket],
                template="dual_ma",
                rebalance_freq="weekly",
                benchmark=bench_symbol,
                a_share_constraints=True,
                enforce_lot_size=True,
                years=1,
            )
            bt_ms: list[float] = []
            for _ in range(bt_iters):
                t0 = time.perf_counter()
                bt_res = await run_vectorized_backtest(engine, bt_req)
                bt_ms.append((time.perf_counter() - t0) * 1000.0)
                assert len(bt_res.equity_curve) > 0

            scenarios = {
                "quote": summarize_samples(quote_ms),
                "indices_summary": summarize_samples(idx_ms),
                "breadth": summarize_samples(breadth_ms),
                "indicators": summarize_samples(ind_ms),
                "news_hybrid_rrf": summarize_samples(news_ms),
                "event_study": summarize_samples(es_ms),
                "portfolio_nav": summarize_samples(nav_ms),
                "backtest_multi_symbol": summarize_samples(bt_ms),
            }
            passed, checks = evaluate_thresholds(scenarios)
            return {
                "app_version": APP_VERSION,
                "scale": scale,
                "io_profile": io_profile,
                "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "dataset": {
                    "symbols": symbol_count,
                    "bars_per_symbol": hist_days,
                    "total_bars": symbol_count * hist_days,
                    "news_items": news_count,
                    "portfolio_trades": len(basket),
                    "backtest_basket": len(basket),
                    "seed_seconds": seed_s,
                },
                "scenarios": scenarios,
                "threshold_checks": checks,
                "all_thresholds_passed": passed,
            }
        finally:
            await engine.close()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Market Insight Engine full-scale 8-scenario performance benchmark gate."
    )
    parser.add_argument("--scale", choices=("full", "quick"), default="full")
    parser.add_argument("--io-profile", choices=("ssd", "hdd"), default="ssd")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--check-thresholds", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    report = asyncio.run(run_benchmark(scale=args.scale, io_profile=args.io_profile))
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(rendered, encoding="utf-8")
    print(rendered)
    if args.check_thresholds and not report["all_thresholds_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
