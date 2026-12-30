"""
src/acquisition/global_catalog.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Official exchange security directory parsers & multi-region catalog synchronizers:
- US: NASDAQ Trader (`nasdaqlisted.txt` + `otherlisted.txt`) / SEC EDGAR failover
- TW: TWSE (`t187ap03_L` + `STOCK_DAY_ALL` ETFs) + TPEx (`mopsfin_t187ap03_O` + mainboard ETFs)
- HK: AKShare Sina HK full board (`stock_hk_spot_sina`) / HKEX official list failover
- JP: JPX official listed companies & ETFs Excel (`data_e.xlsx`)
- KR: KRX KIND listed corporations (`corpList.do` KOSPI `.KS` + KOSDAQ/KONEX `.KQ`)
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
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
_TWSE_DAILY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
_TPEX_LISTED_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
_TPEX_DAILY_ALL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
_HKEX_LIST_URL = (
    "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"
)
_JPX_INDEX_URL = "https://www.jpx.co.jp/english/markets/statistics-equities/misc/01.html"
_JPX_DEFAULT_XLSX_URL = (
    "https://www.jpx.co.jp/english/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_e.xlsx"
)
_KRX_KIND_URL = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"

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


def parse_twse_tpex_daily_etfs(
    twse_daily_rows: list[dict[str, Any]] | None = None,
    tpex_daily_rows: list[dict[str, Any]] | None = None,
) -> list[Security]:
    """Extract listed TWSE/TPEx equities & ETFs (excluding warrants) from OpenAPI daily quotes."""
    by_sym: dict[str, Security] = {}
    tw_eq_re = re.compile(r"^(?:\d{4}|00\d{2,4}[A-Z]?|02\d{3,4}[A-Z]?)$")

    for row in twse_daily_rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("Code") or "").strip().upper()
        name = str(row.get("Name") or "").strip()
        if not code or not tw_eq_re.fullmatch(code):
            continue
        try:
            canonical = validate_symbol(f"{code}.TW")
        except Exception:
            continue
        disp = name or canonical
        is_etf = code.startswith("00")
        by_sym[canonical] = Security(
            symbol=canonical,
            name=disp,
            en_name=disp,
            pinyin_initials=compute_pinyin_initials(disp, canonical),
            industry="ETF" if is_etf else "",
            market=Market.TW,
            region="TW",
            exchange="TWSE",
            asset_type=AssetType.ETF if is_etf else AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="TWD",
        )

    for row in tpex_daily_rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip().upper()
        name = str(row.get("CompanyName") or row.get("Name") or "").strip()
        if not code or not tw_eq_re.fullmatch(code):
            continue
        try:
            canonical = validate_symbol(f"{code}.TWO")
        except Exception:
            continue
        disp = name or canonical
        is_etf = code.startswith("00")
        by_sym[canonical] = Security(
            symbol=canonical,
            name=disp,
            en_name=disp,
            pinyin_initials=compute_pinyin_initials(disp, canonical),
            industry="ETF" if is_etf else "",
            market=Market.TW,
            region="TW",
            exchange="TPEX",
            asset_type=AssetType.ETF if is_etf else AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="TWD",
        )

    return list(by_sym.values())


def parse_hk_sina_records(rows: list[dict[str, Any]]) -> list[Security]:
    """Parse AKShare `stock_hk_spot_sina` rows into canonical `.HK` `Security` entries."""
    by_sym: dict[str, Security] = {}
    for row in rows:
        raw_code = str(row.get("代码") or row.get("symbol") or "").strip().upper()
        if not raw_code or not re.fullmatch(r"\d{1,5}", raw_code):
            continue
        padded = raw_code.zfill(5)
        try:
            canonical = validate_symbol(f"{padded}.HK")
        except Exception:
            continue
        zh_name = str(row.get("中文名称") or row.get("name") or "").strip()
        en_name = str(row.get("英文名称") or row.get("en_name") or "").strip()
        sec_type = str(row.get("交易类型") or "").strip().upper()
        disp = zh_name or en_name or canonical
        is_etf = "ETF" in sec_type or "ETF" in en_name.upper()
        by_sym[canonical] = Security(
            symbol=canonical,
            name=disp,
            en_name=en_name or disp,
            pinyin_initials=compute_pinyin_initials(disp, canonical),
            industry="ETF" if is_etf else "",
            market=Market.CN_HK,
            region="HK",
            exchange="HKEX",
            asset_type=AssetType.ETF if is_etf else AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="HKD",
        )
    return list(by_sym.values())


def parse_hkex_xlsx_bytes(raw_bytes: bytes) -> list[Security]:
    """Parse HKEX official `ListOfSecurities.xlsx` bytes into `.HK` `Security` records."""
    import openpyxl  # noqa: PLC0415

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    ws = wb.active
    if ws is None:
        return []
    by_sym: dict[str, Security] = {}
    code_idx = 0
    name_idx = 1
    cat_idx = 2
    header_found = False

    for row in ws.iter_rows(values_only=True):
        cells = [str(c).strip() if c is not None else "" for c in row]
        if not any(cells):
            continue
        if not header_found:
            lower = [c.lower() for c in cells]
            if any("stock code" in c for c in lower):
                header_found = True
                for i, col in enumerate(lower):
                    if "stock code" in col:
                        code_idx = i
                    elif "name of securities" in col:
                        name_idx = i
                    elif "category" in col:
                        cat_idx = i
            continue

        if len(cells) <= max(code_idx, name_idx):
            continue
        raw_code = cells[code_idx].strip()
        if not re.fullmatch(r"\d{1,5}", raw_code):
            continue
        padded = raw_code.zfill(5)
        cat = cells[cat_idx].upper() if cat_idx < len(cells) else ""
        if cat and not any(k in cat for k in ("EQUIT", "EXCHANGE TRADED", "REIT", "STAPLED")):
            continue
        try:
            canonical = validate_symbol(f"{padded}.HK")
        except Exception:
            continue
        sec_name = cells[name_idx].strip() or canonical
        is_etf = "EXCHANGE TRADED" in cat
        by_sym[canonical] = Security(
            symbol=canonical,
            name=sec_name,
            en_name=sec_name,
            pinyin_initials=compute_pinyin_initials(sec_name, canonical),
            industry="ETF" if is_etf else "",
            market=Market.CN_HK,
            region="HK",
            exchange="HKEX",
            asset_type=AssetType.ETF if is_etf else AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="HKD",
        )
    with contextlib.suppress(Exception):
        wb.close()
    return list(by_sym.values())


def extract_jpx_xlsx_url(html_text: str) -> str:
    """Resolve official JPX `data_e.xlsx` download URL from the JPX listings page."""
    matches = re.findall(r'[^\s"\']+data_e\.xlsx[^\s"\']*', html_text or "")
    if not matches:
        return _JPX_DEFAULT_XLSX_URL
    href = str(matches[0])
    if href.startswith("http"):
        return href
    return f"https://www.jpx.co.jp{href if href.startswith('/') else '/' + href}"


def parse_jpx_excel_bytes(raw_bytes: bytes) -> list[Security]:
    """Parse JPX official `data_e.xlsx` into canonical `.T` `Security` records."""
    import openpyxl  # noqa: PLC0415

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    ws = wb.active
    if ws is None:
        return []
    rows_iter = ws.iter_rows(values_only=True)
    header = next(rows_iter, None)
    col_map: dict[str, int] = {}
    if header:
        for i, h in enumerate(header):
            col_map[str(h or "").strip().lower()] = i
    code_col = col_map.get("local code", 1)
    name_col = col_map.get("name (english)", 2)
    section_col = col_map.get("section/products", 3)
    sector_col = col_map.get("33 sector(name)", 5)

    by_sym: dict[str, Security] = {}
    for row in rows_iter:
        if not row or len(row) <= max(code_col, name_col):
            continue
        raw_code = row[code_col]
        if raw_code is None:
            continue
        if isinstance(raw_code, (int, float)) and not isinstance(raw_code, bool):
            code = str(int(raw_code)).upper()
        else:
            code = str(raw_code).strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{4,5}", code):
            continue
        try:
            canonical = validate_symbol(f"{code}.T")
        except Exception:
            continue
        name = str(row[name_col] or "").strip() or canonical
        section = str(row[section_col] or "").strip() if section_col < len(row) else ""
        sector = str(row[sector_col] or "").strip() if sector_col < len(row) else ""
        if sector == "-":
            sector = ""
        is_etf = any(k in section.upper() for k in ("ETF", "ETN", "PRO MARKET"))
        by_sym[canonical] = Security(
            symbol=canonical,
            name=name,
            en_name=name,
            pinyin_initials=compute_pinyin_initials(name, canonical),
            industry=sector or ("ETF" if is_etf else ""),
            market=Market.JP,
            region="JP",
            exchange="TSE",
            asset_type=AssetType.ETF if "ETF" in section.upper() else AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="JPY",
        )
    with contextlib.suppress(Exception):
        wb.close()
    return list(by_sym.values())


class _KrxKindTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor for KRX KIND `corpList.do`."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cur_cell = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._cur_row.append("".join(self._cur_cell).strip())
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if self._cur_row:
                self.rows.append(self._cur_row)


def parse_krx_kind_html(html_text: str) -> list[Security]:
    """Parse KRX KIND corporation table into `.KS` (KOSPI) & `.KQ` (KOSDAQ/KONEX) records."""
    parser = _KrxKindTableParser()
    parser.feed(html_text or "")
    if len(parser.rows) < 2:
        return []
    header = [h.strip() for h in parser.rows[0]]
    name_idx = next((i for i, h in enumerate(header) if "회사명" in h), 0)
    mkt_idx = next((i for i, h in enumerate(header) if "시장구분" in h), 1)
    code_idx = next((i for i, h in enumerate(header) if "종목코드" in h), 2)
    ind_idx = next((i for i, h in enumerate(header) if "업종" in h), 3)

    by_sym: dict[str, Security] = {}
    for row in parser.rows[1:]:
        if len(row) <= max(name_idx, mkt_idx, code_idx):
            continue
        raw_code = row[code_idx].strip().upper()
        if not raw_code or not re.fullmatch(r"[A-Z0-9]{4,8}", raw_code):
            continue
        code = raw_code.zfill(6) if raw_code.isdigit() and len(raw_code) < 6 else raw_code
        mkt_label = row[mkt_idx].strip()
        suffix = "KS" if "유가" in mkt_label or "KOSPI" in mkt_label.upper() else "KQ"
        try:
            canonical = validate_symbol(f"{code}.{suffix}")
        except Exception:
            continue
        sec_name = row[name_idx].strip() or canonical
        industry = row[ind_idx].strip() if ind_idx < len(row) else ""
        by_sym[canonical] = Security(
            symbol=canonical,
            name=sec_name,
            en_name=sec_name,
            pinyin_initials=compute_pinyin_initials(sec_name, canonical),
            industry=industry,
            market=Market.KR,
            region="KR",
            exchange="KRX",
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="KRW",
        )
    return list(by_sym.values())


def _fetch_hk_sina_sync() -> list[Security]:
    import akshare as ak  # noqa: PLC0415

    fn = getattr(ak, "stock_hk_spot_sina", None)
    if fn is None:
        return []
    df = fn()
    if df is None or getattr(df, "empty", True):
        return []
    records = df.to_dict("records")
    return parse_hk_sina_records(records)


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
    sync_note = ""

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
                    sync_note = "US full common stocks & ETFs from NASDAQ Trader directory."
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
                        sync_note = "US listed companies from SEC EDGAR ticker registry."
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
        twse_daily: list[dict[str, Any]] = []
        tpex_daily: list[dict[str, Any]] = []
        async with httpx.AsyncClient(**base_client_kwargs, **tw_proxy_kwargs) as client:
            for url, target_ref, label in (
                (_TWSE_LISTED_URL, "twse", "TWSE"),
                (_TPEX_LISTED_URL, "tpex", "TPEx"),
                (_TWSE_DAILY_ALL_URL, "twse_day", "TWSE STOCK_DAY_ALL"),
                (_TPEX_DAILY_ALL_URL, "tpex_day", "TPEx daily"),
            ):
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list):
                            if target_ref == "twse":
                                twse_rows = data
                            elif target_ref == "tpex":
                                tpex_rows = data
                            elif target_ref == "twse_day":
                                twse_daily = data
                            else:
                                tpex_daily = data
                except Exception as exc:
                    logger.warning("%s OpenAPI catalog fetch failed: %s", label, exc)

        parsed_tw = parse_twse_tpex_stocks(twse_rows, tpex_rows)
        parsed_daily = parse_twse_tpex_daily_etfs(twse_daily, tpex_daily)
        by_tw: dict[str, Security] = {s.symbol: s for s in parsed_daily}
        # Rich corporate metadata (`t187ap03_L` / `mopsfin_t187ap03_O`) overrides daily summary
        for stock_sec in parsed_tw:
            by_tw[stock_sec.symbol] = stock_sec

        if by_tw:
            synced_items = list(by_tw.values())
            source_used = "twse_tpex_openapi"
            sync_note = "TWSE & TPEx listed equities + ETFs (warrants excluded)."
        else:
            synced_items = list(seed_for_region)
            source_used = "builtin_seed_fallback"
            sync_note = "TWSE/TPEx OpenAPI unreachable; kept built-in TW catalog seed."
    elif reg == "HK":
        try:
            hk_sina = await asyncio.to_thread(_fetch_hk_sina_sync)
            if hk_sina:
                synced_items = hk_sina
                source_used = "akshare_sina_hk"
                sync_note = "HKEX full equities/ETFs synced via Sina HK spot feed (keyless)."
        except Exception as exc:
            logger.warning("Sina HK catalog sync failed (%s); trying HKEX official xlsx.", exc)

        if not synced_items:
            hk_proxy_kwargs = resolve_httpx_proxy_kwargs(_HKEX_LIST_URL, proxy_url)
            async with httpx.AsyncClient(**base_client_kwargs, **hk_proxy_kwargs) as client:
                try:
                    r_hk = await client.get(_HKEX_LIST_URL)
                    if r_hk.status_code == 200 and r_hk.content:
                        parsed_hk = parse_hkex_xlsx_bytes(r_hk.content)
                        if parsed_hk:
                            synced_items = parsed_hk
                            source_used = "hkex_official_list"
                            sync_note = (
                                "HKEX official securities master list (.HK equities & ETFs)."
                            )
                except Exception as hk_exc:
                    logger.warning("HKEX official xlsx sync failed: %s", hk_exc)

        if not synced_items:
            synced_items = list(seed_for_region)
            source_used = "builtin_seed_fallback"
            sync_note = "Upstream HK catalog unreachable; kept built-in representative HK leaders."
    elif reg == "JP":
        jp_proxy_kwargs = resolve_httpx_proxy_kwargs(_JPX_INDEX_URL, proxy_url)
        async with httpx.AsyncClient(**base_client_kwargs, **jp_proxy_kwargs) as client:
            try:
                r_idx = await client.get(_JPX_INDEX_URL)
                xlsx_url = (
                    extract_jpx_xlsx_url(r_idx.text)
                    if r_idx.status_code == 200
                    else _JPX_DEFAULT_XLSX_URL
                )
                r_xls = await client.get(xlsx_url)
                if r_xls.status_code == 200 and r_xls.content:
                    parsed_jp = parse_jpx_excel_bytes(r_xls.content)
                    if parsed_jp:
                        synced_items = parsed_jp
                        source_used = "jpx_official"
                        sync_note = (
                            "Tokyo Stock Exchange official listed equities & ETFs (`data_e.xlsx`)."
                        )
            except Exception as jp_exc:
                logger.warning("JPX official catalog sync failed: %s", jp_exc)

        if not synced_items:
            synced_items = list(seed_for_region)
            source_used = "builtin_seed_fallback"
            sync_note = "JPX official list unreachable; kept built-in core JP leaders."
    elif reg == "KR":
        kr_proxy_kwargs = resolve_httpx_proxy_kwargs(_KRX_KIND_URL, proxy_url)
        async with httpx.AsyncClient(**base_client_kwargs, **kr_proxy_kwargs) as client:
            try:
                r_kr = await client.get(_KRX_KIND_URL)
                if r_kr.status_code == 200 and r_kr.content:
                    decoded = r_kr.content.decode("euc-kr", errors="replace")
                    parsed_kr = parse_krx_kind_html(decoded)
                    if parsed_kr:
                        synced_items = parsed_kr
                        source_used = "krx_kind"
                        sync_note = (
                            "KRX KIND listed corporations (KOSPI `.KS` & KOSDAQ/KONEX `.KQ`)."
                        )
            except Exception as kr_exc:
                logger.warning("KRX KIND catalog sync failed: %s", kr_exc)

        if not synced_items:
            synced_items = list(seed_for_region)
            source_used = "builtin_seed_fallback"
            sync_note = "KRX KIND unreachable; kept built-in core KR leaders."
    else:
        synced_items = list(seed_for_region)
        source_used = "builtin_seed"
        sync_note = f"No external catalog fetcher defined for region {reg}; used built-in seed."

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
        "note": sync_note,
        "synced_at": datetime.now(UTC).isoformat(),
    }
