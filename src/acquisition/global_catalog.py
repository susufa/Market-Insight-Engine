"""
src/acquisition/global_catalog.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Official exchange security directory parsers & multi-region catalog synchronizers:
- US: NASDAQ Trader (`nasdaqlisted.txt` + `otherlisted.txt`) / SEC EDGAR failover
- TW: TWSE + TPEx OpenAPI security master lists (`.TW` + `.TWO`)
- HK/JP/KR: Built-in global catalog seed refresh
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from acquisition.catalog_seed import load_global_catalog_seed
from core.entities import (
    AssetType,
    ListingRegion,
    ListingStatus,
    Market,
    Security,
    compute_pinyin_initials,
)
from core.exceptions import DataSourceUnavailableError
from core.market_profile import infer_exchange_code, infer_listing_region
from core.network_proxy import resolve_httpx_proxy_kwargs
from core.security import validate_symbol
from core.version import APP_VERSION

logger = logging.getLogger("GlobalCatalogSync")

_NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
_OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
_SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

_TWSE_LISTED_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
_TPEX_LISTED_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"

_DEFAULT_HTTP_HEADERS = {
    "User-Agent": f"MarketInsightEngine/{APP_VERSION} (desktop-quant-terminal)",
    "Accept": "text/plain, application/json, */*",
}


def parse_nasdaq_trader_listed(
    nasdaq_text: str = "",
    other_text: str = "",
) -> list[Security]:
    """Parse NASDAQ Trader pipe-delimited master files into canonical `Security` objects."""
    by_sym: dict[str, Security] = {}

    def _consume(raw_text: str, is_other: bool) -> None:
        lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
        if len(lines) < 2:
            return
        headers = [h.strip() for h in lines[0].split("|")]
        idx_map = {name: i for i, name in enumerate(headers)}
        sym_col = idx_map.get("ACT Symbol" if is_other else "Symbol", 0)
        name_col = idx_map.get("Security Name", 1)
        test_col = idx_map.get("Test Issue", 6 if is_other else 3)
        etf_col = idx_map.get("ETF", 4 if is_other else 6)
        ex_col = idx_map.get("Exchange", -1)

        for row_str in lines[1:]:
            if row_str.startswith("File Creation Time:"):
                continue
            parts = row_str.split("|")
            if len(parts) <= max(sym_col, name_col):
                continue
            raw_sym = parts[sym_col].strip().upper()
            if not raw_sym or raw_sym in ("SYMBOL", "ACT SYMBOL"):
                continue
            if test_col < len(parts) and parts[test_col].strip().upper() == "Y":
                continue

            # Exclude non-standard derivative markers (units/rights/warrants often contain $, ^, /)
            if any(ch in raw_sym for ch in ("$", "^", "/", " ")):
                continue
            norm_ticker = raw_sym
            try:
                canonical = validate_symbol(f"{norm_ticker}.US")
            except Exception:
                continue

            sec_name = parts[name_col].strip() or canonical
            is_etf = etf_col < len(parts) and parts[etf_col].strip().upper() == "Y"
            exch = "NASDAQ" if not is_other else "NYSE"
            if is_other and 0 <= ex_col < len(parts):
                ex_code = parts[ex_col].strip().upper()
                if ex_code == "N":
                    exch = "NYSE"
                elif ex_code in ("A", "P"):
                    exch = "NYSE_ARCA"
                elif ex_code == "Z":
                    exch = "BATS"

            by_sym[canonical] = Security(
                symbol=canonical,
                name=sec_name,
                en_name=sec_name,
                pinyin_initials=compute_pinyin_initials(sec_name, canonical),
                industry="ETF" if is_etf else "",
                market=Market.US,
                region="US",
                exchange=exch,
                asset_type=AssetType.ETF if is_etf else AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                currency="USD",
            )

    _consume(nasdaq_text, is_other=False)
    _consume(other_text, is_other=True)
    return list(by_sym.values())


def parse_sec_edgar_tickers(payload: dict[str, Any]) -> list[Security]:
    """Parse SEC EDGAR `company_tickers.json` dictionary into `Security` list."""
    if not isinstance(payload, dict):
        return []
    by_sym: dict[str, Security] = {}
    for entry in payload.values():
        if not isinstance(entry, dict):
            continue
        raw_ticker = str(entry.get("ticker") or "").strip().upper()
        title = str(entry.get("title") or "").strip()
        if not raw_ticker or not title:
            continue
        # SEC uses hyphen in BRK-B -> convert to BRK.B.US
        clean_ticker = raw_ticker.replace("-", ".")
        try:
            canonical = validate_symbol(f"{clean_ticker}.US")
        except Exception:
            continue
        by_sym[canonical] = Security(
            symbol=canonical,
            name=title,
            en_name=title,
            pinyin_initials=compute_pinyin_initials(title, canonical),
            industry="",
            market=Market.US,
            region="US",
            exchange="US",
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="USD",
        )
    return list(by_sym.values())


def parse_twse_tpex_stocks(
    twse_rows: list[dict[str, Any]] | None = None,
    tpex_rows: list[dict[str, Any]] | None = None,
) -> list[Security]:
    """Parse TWSE & TPEx OpenAPI JSON rows into `.TW` and `.TWO` `Security` entries."""
    by_sym: dict[str, Security] = {}

    def _consume_rows(rows: list[dict[str, Any]] | None, suffix: str, exchange: str) -> None:
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            code = str(
                row.get("公司代號")
                or row.get("SecuritiesCompanyCode")
                or row.get("Code")
                or ""
            ).strip()
            name = str(
                row.get("公司名稱")
                or row.get("公司簡稱")
                or row.get("CompanyName")
                or row.get("Name")
                or ""
            ).strip()
            industry = str(row.get("產業別") or row.get("Industry") or "").strip()
            if not code or not re.fullmatch(r"[A-Za-z0-9]{4,8}", code):
                continue
            try:
                canonical = validate_symbol(f"{code.upper()}.{suffix}")
            except Exception:
                continue
            disp = name or canonical
            by_sym[canonical] = Security(
                symbol=canonical,
                name=disp,
                en_name=disp,
                pinyin_initials=compute_pinyin_initials(disp, canonical),
                industry=industry,
                market=Market.TW,
                region="TW",
                exchange=exchange,
                asset_type=AssetType.ETF if canonical.startswith("00") else AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                currency="TWD",
            )

    _consume_rows(twse_rows, "TW", "TWSE")
    _consume_rows(tpex_rows, "TWO", "TPEX")
    return list(by_sym.values())


async def sync_region_exchange_catalog(
    region: ListingRegion,
    storage: Any,
    *,
    proxy_url: str | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Synchronize latest exchange security directory for `region` into local SQLite."""
    reg = str(region or "US").strip().upper()
    seed_for_region = [
        sec
        for sec in load_global_catalog_seed()
        if infer_listing_region(sec.symbol, sec.market.value) == reg
    ]
    base_client_kwargs: dict[str, Any] = {
        "timeout": float(timeout_seconds),
        "headers": _DEFAULT_HTTP_HEADERS,
        "follow_redirects": True,
    }
    us_proxy_kwargs = resolve_httpx_proxy_kwargs(_NASDAQ_LISTED_URL, proxy_url)
    tw_proxy_kwargs = resolve_httpx_proxy_kwargs(_TWSE_LISTED_URL, proxy_url)

    synced_items: list[Security] = []
    source_used = "builtin_seed"

    if reg == "US":
        nasdaq_txt = ""
        other_txt = ""
        async with httpx.AsyncClient(**base_client_kwargs, **us_proxy_kwargs) as client:
            try:
                r1 = await client.get(_NASDAQ_LISTED_URL)
                if r1.status_code == 200 and "Symbol|" in r1.text:
                    nasdaq_txt = r1.text
                r2 = await client.get(_OTHER_LISTED_URL)
                if r2.status_code == 200 and "ACT Symbol|" in r2.text:
                    other_txt = r2.text
                parsed = parse_nasdaq_trader_listed(nasdaq_txt, other_txt)
                if parsed:
                    synced_items = parsed
                    source_used = "nasdaq_trader"
            except Exception as exc:
                logger.warning("NASDAQ Trader catalog sync failed (%s); trying SEC EDGAR.", exc)

            if not synced_items:
                try:
                    r_sec = await client.get(_SEC_TICKERS_URL)
                    r_sec.raise_for_status()
                    parsed_sec = parse_sec_edgar_tickers(r_sec.json())
                    if parsed_sec:
                        synced_items = parsed_sec
                        source_used = "sec_edgar"
                except Exception as sec_exc:
                    logger.warning("SEC EDGAR catalog sync failed: %s", sec_exc)

        if not synced_items:
            raise DataSourceUnavailableError(
                "global_catalog_sync",
                "Failed to fetch US catalog from both NASDAQ Trader and SEC EDGAR.",
            )
    elif reg == "TW":
        twse_rows: list[dict[str, Any]] = []
        tpex_rows: list[dict[str, Any]] = []
        async with httpx.AsyncClient(**base_client_kwargs, **tw_proxy_kwargs) as client:
            try:
                r_twse = await client.get(_TWSE_LISTED_URL)
                if r_twse.status_code == 200:
                    data = r_twse.json()
                    if isinstance(data, list):
                        twse_rows = data
            except Exception as exc:
                logger.warning("TWSE OpenAPI catalog fetch failed: %s", exc)
            try:
                r_tpex = await client.get(_TPEX_LISTED_URL)
                if r_tpex.status_code == 200:
                    data = r_tpex.json()
                    if isinstance(data, list):
                        tpex_rows = data
            except Exception as exc:
                logger.warning("TPEx OpenAPI catalog fetch failed: %s", exc)

        parsed_tw = parse_twse_tpex_stocks(twse_rows, tpex_rows)
        if parsed_tw:
            synced_items = parsed_tw
            source_used = "twse_tpex_openapi"
        else:
            synced_items = list(seed_for_region)
            source_used = "builtin_seed_fallback"
    else:
        synced_items = list(seed_for_region)
        source_used = "builtin_seed"

    # Merge built-in localized entries so curated names (e.g. ANT.US / 2330.TW) win cleanly
    merged: dict[str, Security] = {s.symbol: s for s in synced_items}
    for curated in seed_for_region:
        if curated.symbol not in merged:
            merged[curated.symbol] = curated
        else:
            ext = merged[curated.symbol]
            merged[curated.symbol] = Security(
                symbol=ext.symbol,
                name=curated.name or ext.name,
                en_name=curated.en_name or ext.en_name,
                pinyin_initials=curated.pinyin_initials or ext.pinyin_initials,
                industry=curated.industry or ext.industry,
                market=curated.market,
                region=curated.region,
                exchange=ext.exchange or infer_exchange_code(ext.symbol),
                asset_type=curated.asset_type,
                listing_status=ext.listing_status,
                currency=curated.currency,
            )

    final_list = list(merged.values())
    written = await storage.sqlite.upsert_securities(final_list) if final_list else 0
    total_rows = await storage.sqlite.list_all_securities(regions=[reg])
    return {
        "region": reg,
        "synced_count": written,
        "total_in_region": len(total_rows),
        "source": source_used,
        "synced_at": datetime.now(UTC).isoformat(),
    }
