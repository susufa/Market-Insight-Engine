"""
src/acquisition/catalog_seed.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Lightweight compressed offline full-market security catalog seed & Chinese name repair helpers.

Contains 5,500+ CN_A equities plus benchmark indices/HK tickers so cold-start
or offline launches immediately display full-market searchable securities with
authentic Chinese names (`平安银行`, `贵州茅台`, etc.) instead of symbol placeholders.
"""

from __future__ import annotations

import gzip
import json
import re
from functools import lru_cache
from pathlib import Path

from core.entities import (
    AssetType,
    ListingStatus,
    Market,
    Security,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)

_SEED_DATA_PATH = Path(__file__).resolve().parent / "data" / "cn_a_catalog_seed.json.gz"

_FULLWIDTH_TO_ASCII = str.maketrans(
    "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"
    "０１２３４５６７８９",
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
)


def clean_security_display_name(raw_name: str | None, symbol: str = "") -> str:
    """Normalize fullwidth ASCII/whitespace artifacts and repeated symbol prefixes in names."""
    text = str(raw_name or "").replace("\u3000", " ").strip()
    if not text or text.lower() == "nan":
        return ""
    text = text.translate(_FULLWIDTH_TO_ASCII)
    sym_clean = symbol.upper().strip()
    if sym_clean:
        bare_code = sym_clean.split(".", 1)[0]
        prefix_re = (
            rf"^(?:{re.escape(sym_clean)}[\s\-:/]*|{re.escape(bare_code)}[\s\-:/]+)(.+)$"
        )
        m = re.match(prefix_re, text, flags=re.IGNORECASE)
        if m and m.group(1).strip():
            text = m.group(1).strip()
    # Collapse internal spaces (e.g. '万  科A' -> '万科A')
    text = re.sub(r"\s+", "", text)
    if sym_clean and text.upper() == sym_clean:
        return text.upper()
    return text


def is_placeholder_security_name(symbol: str, name: str | None) -> bool:
    """Return True when `name` is empty or just repeats the symbol / ticker code."""
    clean_name = str(name or "").strip()
    if not clean_name or clean_name.lower() == "nan":
        return True
    upper_name = clean_name.upper()
    upper_sym = symbol.upper().strip()
    bare_code = upper_sym.split(".", 1)[0]
    return upper_name in (upper_sym, bare_code)


@lru_cache(maxsize=1)
def load_builtin_catalog_seed() -> tuple[Security, ...]:
    """Load built-in compressed full-market catalog seed cleanly into immutable Securities."""
    if not _SEED_DATA_PATH.is_file():
        return ()
    with gzip.open(_SEED_DATA_PATH, "rt", encoding="utf-8") as fh:
        raw_rows = json.load(fh)

    items: list[Security] = []
    for row in raw_rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        sym = str(row[0]).upper().strip()
        name = clean_security_display_name(str(row[1]), sym) or sym
        py = str(row[2]) if len(row) > 2 and row[2] else compute_pinyin_initials(name, sym)
        en = str(row[3]) if len(row) > 3 and row[3] else infer_security_en_name(name, sym)
        ind = str(row[4]) if len(row) > 4 and row[4] else infer_security_industry(sym)
        market_val = str(row[5]) if len(row) > 5 and row[5] else "CN_A"
        asset_val = str(row[6]) if len(row) > 6 and row[6] else "stock"
        currency = "HKD" if market_val == "CN_HK" else "CNY"
        items.append(
            Security(
                symbol=sym,
                name=name,
                en_name=en,
                pinyin_initials=py,
                industry=ind,
                market=Market(market_val),
                asset_type=AssetType(asset_val),
                listing_status=ListingStatus.LISTED,
                currency=currency,
            )
        )
    return tuple(items)


@lru_cache(maxsize=1)
def get_builtin_seed_map() -> dict[str, Security]:
    """Return O(1) lookup dictionary mapping `SYMBOL` -> built-in `Security`."""
    return {sec.symbol: sec for sec in load_builtin_catalog_seed()}
