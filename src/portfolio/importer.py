"""
src/portfolio/importer.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Broker CSV / Excel trade batch import parser, field mapper, deduplicator,
and strict `Decimal` dry-run replay validator (`v0.10.5`, B-3).
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from core.exceptions import InvalidRequestError
from core.market_profile import get_market_profile, infer_listing_region
from core.security import validate_symbol
from portfolio.engine import PortfolioLedgerEngine, _get_shared_account_lock
from portfolio.entities import CurrencyCode, PortfolioTradeView, normalize_currency
from portfolio.replay import replay_account_trades

MAX_IMPORT_ROWS = 2000
MAX_IMPORT_TEXT_CHARS = 5_000_000
MAX_IMPORT_DECODED_BYTES = 10 * 1024 * 1024
MAX_XLSX_ENTRIES = 64
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024

# Bilingual broker column aliases mapped to canonical trade fields
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "trade_date": ("trade_date", "date", "日期", "成交日期", "委托日期", "交易日期"),
    "symbol": ("symbol", "ticker", "code", "代码", "证券代码", "股票代码", "标的"),
    "trade_type": (
        "trade_type", "type", "action", "side", "方向", "买卖", "买卖方向", "操作", "交易类型"
    ),
    "price": ("price", "avg_price", "成交价", "成交均价", "价格", "单价"),
    "quantity": ("quantity", "qty", "shares", "volume", "数量", "成交数量", "股数"),
    "fee": ("fee", "commission", "fees", "手续费", "佣金", "交易费用", "费用"),
    "currency": ("currency", "ccy", "币种", "货币"),
    "notes": ("notes", "note", "memo", "remark", "备注", "说明"),
    "external_id": ("external_id", "order_id", "deal_id", "成交编号", "单号", "合同编号", "订单号"),
}

_BUY_TOKENS = frozenset({"buy", "b", "买入", "证券买入", "买", "建仓", "加仓", "bot"})
_SELL_TOKENS = frozenset({"sell", "s", "卖出", "证券卖出", "卖", "减仓", "清仓", "sld"})
_DIV_TOKENS = frozenset({"dividend", "div", "分红", "股息", "红利"})
_DEP_TOKENS = frozenset({"deposit", "cash_in", "入金", "银证转入", "存入"})
_WD_TOKENS = frozenset({"withdraw", "cash_out", "出金", "银证转出", "取出"})


def detect_field_mapping(headers: list[str]) -> dict[str, str]:
    """Best-effort auto-mapping from canonical field -> CSV/Excel column header."""
    mapping: dict[str, str] = {}
    lower_lookup = {h.strip().lower(): h for h in headers if str(h or "").strip()}
    for field, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            key = alias.lower()
            if key in lower_lookup:
                mapping[field] = lower_lookup[key]
                break
        if field not in mapping:
            for norm_h, orig_h in lower_lookup.items():
                if any(alias.lower() in norm_h for alias in aliases):
                    mapping[field] = orig_h
                    break
    return mapping


def _decode_bytes_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _safe_b64decode(raw_b64: str) -> bytes:
    if len(raw_b64) > MAX_IMPORT_TEXT_CHARS:
        raise InvalidRequestError(
            f"Uploaded file payload exceeds limit ({MAX_IMPORT_TEXT_CHARS:,} characters)."
        )
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidRequestError(f"Malformed Base64 file payload: {exc}") from exc
    if len(decoded) > MAX_IMPORT_DECODED_BYTES:
        raise InvalidRequestError(
            f"Decoded file exceeds size limit ({MAX_IMPORT_DECODED_BYTES // (1024 * 1024)} MB)."
        )
    return decoded


def _validate_xlsx_zip(raw: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_XLSX_ENTRIES:
                raise InvalidRequestError(
                    f"Excel archive contains too many entries ({len(infos)} > {MAX_XLSX_ENTRIES})."
                )
            total_uncompressed = sum(max(0, int(info.file_size)) for info in infos)
            if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise InvalidRequestError(
                    "Excel archive uncompressed size exceeds safety limit."
                )
    except zipfile.BadZipFile as exc:
        raise InvalidRequestError(f"Invalid Excel (.xlsx) archive: {exc}") from exc


def parse_tabular_content(
    *,
    filename: str = "trades.csv",
    csv_text: str | None = None,
    file_base64: str | None = None,
    max_rows: int = MAX_IMPORT_ROWS,
) -> tuple[list[str], list[dict[str, str]]]:
    """Parse CSV text or base64-encoded CSV/XLSX into `(headers, rows)` with strict row limit."""
    ext = (filename or "trades.csv").strip().lower().rsplit(".", 1)[-1]
    rows_out: list[dict[str, str]] = []

    if ext in ("xlsx", "xlsm") and file_base64:
        try:
            import openpyxl  # noqa: PLC0415
        except ImportError as exc:
            raise InvalidRequestError(
                "Excel (.xlsx) import requires 'openpyxl' to be installed; please export as CSV."
            ) from exc
        raw = _safe_b64decode(file_base64)
        _validate_xlsx_zip(raw)
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                return [], []
            row_iter = ws.iter_rows(values_only=True)
            header_row = next(row_iter, None)
            if header_row is None:
                return [], []
            headers = [
                str(c if c is not None else f"col_{i}").strip() for i, c in enumerate(header_row)
            ]
            for r in row_iter:
                if not any(cell is not None and str(cell).strip() != "" for cell in r):
                    continue
                if len(rows_out) >= max_rows:
                    raise InvalidRequestError(
                        f"File exceeds the maximum limit of {max_rows:,} non-empty data rows. "
                        "No rows were imported; please split the file chronologically."
                    )
                rows_out.append(
                    {
                        headers[i]: ("" if i >= len(r) or r[i] is None else str(r[i]).strip())
                        for i in range(len(headers))
                    }
                )
            return headers, rows_out
        finally:
            wb.close()

    text = csv_text
    if text is not None and len(text) > MAX_IMPORT_TEXT_CHARS:
        raise InvalidRequestError(
            f"CSV text exceeds limit ({MAX_IMPORT_TEXT_CHARS:,} characters)."
        )
    if text is None and file_base64:
        text = _decode_bytes_text(_safe_b64decode(file_base64))
    if not text or not text.strip():
        return [], []

    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    headers = [str(h or "").strip() for h in (reader.fieldnames or [])]
    for r in reader:
        cleaned = {
            str(k or "").strip(): str(v if v is not None else "").strip()
            for k, v in r.items()
            if k is not None
        }
        if any(cleaned.values()):
            if len(rows_out) >= max_rows:
                raise InvalidRequestError(
                    f"File exceeds the maximum limit of {max_rows:,} non-empty data rows. "
                    "No rows were imported; please split the file chronologically."
                )
            rows_out.append(cleaned)
    return headers, rows_out


def _normalize_trade_type(raw: str) -> str | None:
    tok = str(raw or "").strip().lower()
    if tok in _BUY_TOKENS or "买入" in tok:
        return "BUY"
    if tok in _SELL_TOKENS or "卖出" in tok:
        return "SELL"
    if tok in _DIV_TOKENS or "分红" in tok or "股息" in tok:
        return "DIVIDEND"
    if tok in _DEP_TOKENS or "入金" in tok or "转入" in tok:
        return "CASH_IN"
    if tok in _WD_TOKENS or "出金" in tok or "转出" in tok:
        return "CASH_OUT"
    return None


def _parse_decimal_str(raw: str, *, allow_zero: bool = False) -> Decimal:
    cleaned = str(raw or "").replace(",", "").replace("¥", "").replace("$", "").strip()
    if not cleaned:
        return Decimal("0") if allow_zero else Decimal("-1")
    try:
        val = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal '{raw}'") from exc
    if not allow_zero and val <= 0:
        raise ValueError(f"Value must be > 0, got '{raw}'")
    if allow_zero and val < 0:
        raise ValueError(f"Value must be >= 0, got '{raw}'")
    return val


def _trade_dedup_key(t: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(t.get("trade_date") or "")[:10],
        str(t.get("symbol") or "").upper().strip(),
        str(t.get("trade_type") or "").upper().strip(),
        str(Decimal(str(t.get("quantity") or "0")).normalize()),
        str(Decimal(str(t.get("price") or "0")).normalize()),
    )


def _extract_ext_tag(notes: str) -> str | None:
    marker = "[ext:"
    idx = notes.find(marker)
    if idx < 0:
        return None
    end = notes.find("]", idx + len(marker))
    if end < 0:
        return None
    return notes[idx + len(marker) : end].strip() or None


def _infer_trade_currency(
    raw_ccy: str, symbol: str, trade_type: str, base_cur: CurrencyCode
) -> CurrencyCode:
    """Resolve trade currency consistently with manual entry (`D05`)."""
    cleaned = str(raw_ccy or "").strip().upper()
    if cleaned:
        return normalize_currency(cleaned, default=base_cur)
    if trade_type in ("BUY", "SELL", "DIVIDEND") and symbol:
        region = infer_listing_region(symbol)
        profile_ccy = get_market_profile(region).currency
        if profile_ccy:
            return normalize_currency(profile_ccy, default=base_cur)
    return base_cur


def _format_notes_with_ext_tag(raw_notes: str, ext_id: str, max_len: int = 200) -> str:
    """Append `[ext:<id>]` without ever truncating the external ID tag (`D04`)."""
    clean_notes = str(raw_notes or "").strip()
    clean_ext = str(ext_id or "").strip()
    if not clean_ext:
        return clean_notes[:max_len]
    tag = f"[ext:{clean_ext}]"
    if tag in clean_notes:
        if len(clean_notes) <= max_len:
            return clean_notes
        # Preserve tag at end when existing notes exceed max_len
        body = clean_notes.replace(tag, "").strip()
        budget = max(0, max_len - len(tag) - 1)
        return f"{body[:budget].strip()} {tag}".strip() if budget > 0 else tag[:max_len]
    if len(tag) >= max_len:
        return tag[:max_len]
    budget = max_len - len(tag) - 1
    if not clean_notes or budget <= 0:
        return tag
    return f"{clean_notes[:budget].strip()} {tag}".strip()


def _compute_preview_revision(
    *,
    account_id: str,
    account_updated_at: str,
    existing_count: int,
    mapping: dict[str, str],
    sort_order: str,
    rows: list[dict[str, str]],
) -> str:
    digest_input = json.dumps(
        {
            "account_id": account_id,
            "account_updated_at": account_updated_at,
            "existing_count": existing_count,
            "sort_order": sort_order,
            "mapping": dict(sorted(mapping.items())),
            "rows": rows,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:24]


def _normalize_candidate_rows(
    *,
    rows: list[dict[str, str]],
    mapping: dict[str, str],
    account: dict[str, Any],
    existing_trades: list[dict[str, Any]],
    engine: PortfolioLedgerEngine,
    sort_order: Literal["asc", "desc"] = "asc",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    base_cur = normalize_currency(account["base_currency"])
    existing_keys = {_trade_dedup_key(t) for t in existing_trades}
    existing_ext = {
        tag for t in existing_trades if (tag := _extract_ext_tag(str(t.get("notes") or "")))
    }
    seen_keys = set(existing_keys)
    seen_ext = set(existing_ext)

    report_rows: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    base_dt = datetime.now(UTC)

    def _get_field(row: dict[str, Any], field: str) -> str:
        col = mapping.get(field)
        return str(row.get(col, "") if col else "").strip()

    indexed_rows = list(enumerate(rows, start=1))
    if sort_order == "desc":
        indexed_rows.reverse()

    for seq_idx, (idx, raw_row) in enumerate(indexed_rows):
        raw_date = _get_field(raw_row, "trade_date")
        raw_sym = _get_field(raw_row, "symbol")
        raw_type = _get_field(raw_row, "trade_type")
        raw_price = _get_field(raw_row, "price")
        raw_qty = _get_field(raw_row, "quantity")
        raw_fee = _get_field(raw_row, "fee")
        raw_ccy = _get_field(raw_row, "currency")
        raw_notes = _get_field(raw_row, "notes")
        ext_id = _get_field(raw_row, "external_id")

        t_type = _normalize_trade_type(raw_type)
        if t_type is None:
            report_rows.append(
                {
                    "row_index": idx,
                    "status": "error",
                    "error": f"Unknown trade type: '{raw_type}'",
                    "raw": raw_row,
                }
            )
            continue
        try:
            clean_date = raw_date.replace("/", "-")[:10]
            datetime.strptime(clean_date, "%Y-%m-%d")
            clean_sym = validate_symbol(raw_sym) if t_type in ("BUY", "SELL", "DIVIDEND") else ""
            resolved_ccy = _infer_trade_currency(raw_ccy, clean_sym, t_type, base_cur)
            price_dec = _parse_decimal_str(
                raw_price, allow_zero=t_type in ("DIVIDEND", "CASH_IN", "CASH_OUT")
            )
            qty_dec = _parse_decimal_str(
                raw_qty, allow_zero=t_type in ("DIVIDEND", "CASH_IN", "CASH_OUT")
            )
            fee_dec = _parse_decimal_str(raw_fee, allow_zero=True)
            norm = engine._normalize_trade_fields(
                trade_type=t_type,
                symbol=clean_sym,
                currency=resolved_ccy,
                price=str(price_dec),
                quantity=str(qty_dec),
                fee=str(fee_dec),
                fx_rate_override=None,
                trade_date=clean_date,
                account_base_currency=base_cur,
            )
        except Exception as exc:
            report_rows.append(
                {"row_index": idx, "status": "error", "error": str(exc), "raw": raw_row}
            )
            continue

        note_text = _format_notes_with_ext_tag(raw_notes, ext_id, max_len=200)
        # Deterministic monotonic microsecond timestamp preserves file order independent of UUIDs.
        row_ts = (base_dt + timedelta(microseconds=seq_idx * 10)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        candidate = {
            "trade_id": f"trd_{uuid.uuid4().hex[:12]}",
            "account_id": str(account["account_id"]),
            **norm,
            "notes": note_text,
            "created_at": row_ts,
            "updated_at": row_ts,
        }
        dup_key = _trade_dedup_key(candidate)
        if ext_id:
            # Distinct external_id means a separate execution/fill even at identical price & qty.
            if ext_id in seen_ext:
                report_rows.append(
                    {
                        "row_index": idx,
                        "status": "duplicate",
                        "trade": candidate,
                        "error": f"Duplicate external_id '{ext_id}'",
                    }
                )
                continue
            seen_ext.add(ext_id)
        else:
            if dup_key in seen_keys:
                report_rows.append(
                    {
                        "row_index": idx,
                        "status": "duplicate",
                        "trade": candidate,
                        "error": "Duplicate trade detected (matching date/symbol/type/qty/price)",
                    }
                )
                continue

        seen_keys.add(dup_key)
        candidates.append(candidate)
        report_rows.append({"row_index": idx, "status": "valid", "trade": candidate, "error": None})

    report_rows.sort(key=lambda r: int(r["row_index"]))
    return report_rows, candidates


async def preview_or_commit_trade_import(
    engine: PortfolioLedgerEngine,
    *,
    account_id: str,
    rows: list[dict[str, str]],
    mapping: dict[str, str],
    commit: bool = False,
    sort_order: Literal["asc", "desc"] = "asc",
    expected_preview_revision: str | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Dry-run replay trades with Decimal precision; optionally commit atomically."""
    if len(rows) > MAX_IMPORT_ROWS:
        raise InvalidRequestError(
            f"Import batch has {len(rows):,} rows, exceeding maximum limit of "
            f"{MAX_IMPORT_ROWS:,}. No rows were written."
        )
    eff_order: Literal["asc", "desc"] = "desc" if sort_order == "desc" else "asc"
    rates, _, _ = await engine._resolve_rates()
    db_key = str(engine._sqlite.db_path)

    async with _get_shared_account_lock(db_key, account_id):
        account = await engine._sqlite.get_portfolio_account(account_id)
        if account is None:
            raise InvalidRequestError(f"Portfolio account '{account_id}' not found.")
        existing_trades = await engine._sqlite.list_portfolio_trades(account_id=account_id)
        account_rev = str(account.get("updated_at") or "")
        preview_rev = _compute_preview_revision(
            account_id=account_id,
            account_updated_at=account_rev,
            existing_count=len(existing_trades),
            mapping=mapping,
            sort_order=eff_order,
            rows=rows,
        )
        if commit and expected_preview_revision and expected_preview_revision != preview_rev:
            raise InvalidRequestError(
                "Import preview is stale (account, rows, mapping, or order changed). "
                "Please re-preview before committing."
            )

        report_rows, candidates = _normalize_candidate_rows(
            rows=rows,
            mapping=mapping,
            account=account,
            existing_trades=existing_trades,
            engine=engine,
            sort_order=eff_order,
        )

        replay_error: str | None = None
        outcome = None
        if candidates:
            try:
                outcome = replay_account_trades(account, [*existing_trades, *candidates], rates)
            except Exception as exc:
                replay_error = str(exc)

        valid_count = sum(1 for r in report_rows if r["status"] == "valid")
        dup_count = sum(1 for r in report_rows if r["status"] == "duplicate")
        err_count = sum(1 for r in report_rows if r["status"] == "error")

        committed: list[dict[str, Any]] = []
        if commit:
            if err_count > 0 and not allow_partial:
                raise InvalidRequestError(
                    f"Batch import aborted: {err_count} invalid row(s) detected. "
                    "Zero rows were written."
                )
            if replay_error is not None:
                raise InvalidRequestError(f"Batch import aborted by ledger replay: {replay_error}")
            if candidates:
                async with engine._sqlite.batch_transaction(immediate=True):
                    for cand in candidates:
                        inserted = await engine._sqlite.insert_portfolio_trade(cand)
                        committed.append(PortfolioTradeView(**inserted).model_dump(mode="json"))
                    await engine.recompute_account(
                        account_id,
                        rates_override=rates,
                        precomputed_outcome=outcome,
                    )

        return {
            "account_id": account_id,
            "account_revision": account_rev,
            "preview_revision": preview_rev,
            "total_rows": len(rows),
            "truncated": False,
            "committed": bool(commit and replay_error is None and len(committed) > 0),
            "imported_count": len(committed),
            "valid_count": valid_count,
            "duplicate_count": dup_count,
            "error_count": err_count,
            "replay_ok": replay_error is None,
            "replay_error": replay_error,
            "projected_cash": str(outcome.available_cash) if outcome is not None else None,
            "projected_positions": len(outcome.positions) if outcome is not None else None,
            "rows": report_rows,
            "trades": committed,
        }
