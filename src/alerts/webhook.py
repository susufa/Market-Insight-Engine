"""
src/alerts/webhook.py
~~~~~~~~~~~~~~~~~~~~~
Local-first optional outbound webhook notifier (`v0.10.5`, hardened `v0.11.1`).
- Strictly **disabled by default** (`enabled: False`) to respect local offline privacy.
- Supports DingTalk, Feishu, Telegram, and Bark.
- URL / bot token / signing secret are encrypted via `SecretVault` (`$vault_ref`).
- Enforces HTTPS + DNS-pinned SSRF guard on both save and async delivery.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import json
import logging
import re
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.network_proxy import send_with_pinned_ssrf_guard
from core.provider_config import validate_external_api_url
from core.secret_vault import atomic_write_json_file, get_secret_vault
from core.security import (
    register_sensitive_secret,
    sanitize_public_error,
    unregister_sensitive_secret,
)

logger = logging.getLogger("alerts.webhook")

WebhookChannel = Literal["dingtalk", "feishu", "telegram", "bark"]
VALID_WEBHOOK_CHANNELS: tuple[WebhookChannel, ...] = ("dingtalk", "feishu", "telegram", "bark")

_VAULT_URL_KEY = "alerts.webhook.url"
_VAULT_SECRET_KEY = "alerts.webhook.secret"
_TELEGRAM_BOT_RE = re.compile(r"/bot([^/]+)/", re.IGNORECASE)
_DINGTALK_TOKEN_RE = re.compile(r"[?&]access_token=([^&\s]+)", re.IGNORECASE)


def _webhook_config_path(settings: Settings | None = None) -> Path:
    cfg = settings or get_settings()
    return (cfg.cache_root / "runtime" / "alert_webhook.json").resolve()


def _mask_secret(raw: str | None) -> str:
    if not raw:
        return ""
    s = str(raw)
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def _is_masked_placeholder(incoming: str, existing: str) -> bool:
    clean = incoming.strip()
    if not clean or not existing:
        return False
    if clean == "****" or "..." in clean and clean == _mask_secret(existing):
        return True
    return clean == _mask_secret(existing)


def _extract_embedded_webhook_secrets(url: str, channel: str) -> list[str]:
    """Extract Telegram bot tokens, DingTalk access tokens, and Bark keys for redaction."""
    found: list[str] = []
    if not url:
        return found
    found.append(url)
    for m in _TELEGRAM_BOT_RE.finditer(url):
        tok = m.group(1).strip()
        if tok:
            found.append(tok)
            if ":" in tok:
                secret_part = tok.split(":", 1)[1].strip()
                if secret_part:
                    found.append(secret_part)
    for m in _DINGTALK_TOKEN_RE.finditer(url):
        tok = m.group(1).strip()
        if tok:
            found.append(tok)
    if channel == "bark":
        try:
            parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
            if parts:
                found.append(parts[0])
        except ValueError:
            pass
    return found


def _register_webhook_secrets(url: str, secret: str, channel: str) -> None:
    for item in _extract_embedded_webhook_secrets(url, channel):
        register_sensitive_secret(item)
    if secret:
        register_sensitive_secret(secret)


def _unregister_webhook_secrets(url: str, secret: str, channel: str) -> None:
    for item in _extract_embedded_webhook_secrets(url, channel):
        unregister_sensitive_secret(item)
    if secret:
        unregister_sensitive_secret(secret)


def _write_webhook_disk(cfg: dict[str, Any], settings: Settings | None = None) -> None:
    """Write normalized webhook config to disk & SecretVault WITHOUT re-reading config."""
    vault = get_secret_vault(settings)
    url = str(cfg.get("url") or "").strip()
    secret = str(cfg.get("secret") or "").strip()
    channel = str(cfg.get("channel") or "dingtalk").strip().lower()
    if channel not in VALID_WEBHOOK_CHANNELS:
        channel = "dingtalk"
    now_iso = str(cfg.get("updated_at") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))

    disk_obj = {
        "schema_version": 1,
        "enabled": bool(cfg.get("enabled", False)),
        "channel": channel,
        "url": vault.store_secret_or_ref(_VAULT_URL_KEY, url or None),
        "secret": vault.store_secret_or_ref(_VAULT_SECRET_KEY, secret or None),
        "chat_id": str(cfg.get("chat_id") or "").strip(),
        "updated_at": now_iso,
    }
    atomic_write_json_file(
        _webhook_config_path(settings),
        json.dumps(disk_obj, indent=2, ensure_ascii=False),
        prefix=".alert_webhook_",
    )


def load_webhook_config(settings: Settings | None = None) -> dict[str, Any]:
    """Load persisted webhook config (defaults to strictly disabled)."""
    path = _webhook_config_path(settings)
    base: dict[str, Any] = {
        "enabled": False,
        "channel": "dingtalk",
        "url": "",
        "secret": "",
        "chat_id": "",
        "updated_at": None,
    }
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except Exception as exc:
        logger.warning("Failed to read alert_webhook.json: %s", exc, exc_info=True)
        return base

    vault = get_secret_vault(settings)
    url_val, migrated_u = vault.load_and_migrate_secret(_VAULT_URL_KEY, raw.get("url"))
    sec_val, migrated_s = vault.load_and_migrate_secret(_VAULT_SECRET_KEY, raw.get("secret"))
    ch = str(raw.get("channel") or "dingtalk").strip().lower()
    if ch not in VALID_WEBHOOK_CHANNELS:
        ch = "dingtalk"

    cfg: dict[str, Any] = {
        "enabled": bool(raw.get("enabled", False)),
        "channel": ch,
        "url": str(url_val or ""),
        "secret": str(sec_val or ""),
        "chat_id": str(raw.get("chat_id") or "").strip(),
        "updated_at": raw.get("updated_at"),
    }
    _register_webhook_secrets(str(cfg["url"]), str(cfg["secret"]), ch)
    if migrated_u or migrated_s:
        _write_webhook_disk(cfg, settings=settings)
    return cfg


def get_public_webhook_config(settings: Settings | None = None) -> dict[str, Any]:
    """Return masked webhook config safe for API GET responses."""
    cfg = load_webhook_config(settings)
    return {
        "enabled": bool(cfg["enabled"]),
        "channel": cfg["channel"],
        "has_url": bool(cfg["url"]),
        "url_preview": _mask_secret(cfg["url"]),
        "has_secret": bool(cfg["secret"]),
        "secret_preview": _mask_secret(cfg["secret"]),
        "chat_id": cfg["chat_id"],
        "updated_at": cfg["updated_at"],
    }


def save_webhook_config(
    payload: dict[str, Any], settings: Settings | None = None
) -> dict[str, Any]:
    """Validate and persist webhook config with secrets encrypted in `SecretVault`."""
    existing = load_webhook_config(settings)
    ch = str(payload.get("channel", existing["channel"]) or "dingtalk").strip().lower()
    if ch not in VALID_WEBHOOK_CHANNELS:
        raise ValueError(f"Unsupported webhook channel '{ch}'.")

    raw_url = payload.get("url")
    if raw_url is None:
        eff_url = existing["url"]
    else:
        cand_url = str(raw_url).strip()
        if not cand_url:
            eff_url = ""
        elif _is_masked_placeholder(cand_url, existing["url"]):
            eff_url = existing["url"]
        else:
            eff_url = validate_external_api_url(cand_url)

    raw_sec = payload.get("secret")
    if raw_sec is None:
        eff_sec = existing["secret"]
    else:
        cand_sec = str(raw_sec).strip()
        if not cand_sec:
            eff_sec = ""
        elif _is_masked_placeholder(cand_sec, existing["secret"]):
            eff_sec = existing["secret"]
        else:
            eff_sec = cand_sec

    eff_chat = (
        existing["chat_id"]
        if payload.get("chat_id") is None
        else str(payload.get("chat_id") or "").strip()
    )
    eff_enabled = bool(payload.get("enabled", existing["enabled"]))
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    if existing["url"] != eff_url or existing["secret"] != eff_sec:
        _unregister_webhook_secrets(existing["url"], existing["secret"], existing["channel"])
    _register_webhook_secrets(eff_url, eff_sec, ch)

    new_cfg = {
        "enabled": eff_enabled,
        "channel": ch,
        "url": eff_url,
        "secret": eff_sec,
        "chat_id": eff_chat,
        "updated_at": now_iso,
    }
    _write_webhook_disk(new_cfg, settings=settings)
    return get_public_webhook_config(settings)


def _sign_dingtalk_url(url: str, secret: str) -> str:
    if not secret:
        return url
    ts = str(round(time.time() * 1000))
    string_to_sign = f"{ts}\n{secret}".encode()
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={ts}&sign={sign}"


def _prepare_webhook_request(
    *,
    title: str,
    message: str,
    symbol: str | None,
    force_send: bool,
    settings: Settings | None,
) -> tuple[dict[str, Any] | None, tuple[str, str, dict[str, Any]] | None]:
    cfg = load_webhook_config(settings)
    if not force_send and not cfg["enabled"]:
        return {"sent": False, "skipped": "disabled"}, None
    url = str(cfg["url"] or "").strip()
    if not url:
        return {"sent": False, "skipped": "missing_url"}, None
    try:
        validated_url = validate_external_api_url(url)
    except InvalidRequestError as exc:
        return {
            "sent": False,
            "channel": cfg["channel"],
            "error": sanitize_public_error(str(exc)),
        }, None

    ch: str = cfg["channel"]
    secret: str = cfg["secret"]
    body_text = f"[{symbol}] {title}\n{message}" if symbol else f"{title}\n{message}"

    target_url = validated_url
    payload: dict[str, Any]
    if ch == "dingtalk":
        target_url = _sign_dingtalk_url(validated_url, secret)
        payload = {"msgtype": "text", "text": {"content": body_text}}
    elif ch == "feishu":
        payload = {"msg_type": "text", "content": {"text": body_text}}
        if secret:
            ts = str(int(time.time()))
            to_sign = f"{ts}\n{secret}".encode()
            sign = base64.b64encode(
                hmac.new(to_sign, b"", digestmod=hashlib.sha256).digest()
            ).decode("utf-8")
            payload["timestamp"] = ts
            payload["sign"] = sign
    elif ch == "telegram":
        payload = {"chat_id": cfg["chat_id"], "text": body_text}
    else:  # bark
        payload = {"title": title, "body": message, "group": "MIE"}

    return None, (ch, target_url, payload)


async def send_webhook_message(
    *,
    title: str,
    message: str,
    symbol: str | None = None,
    force_send: bool = False,
    settings: Settings | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send a formatted webhook notification asynchronously with pinned SSRF protection."""
    skip_res, prepared = _prepare_webhook_request(
        title=title,
        message=message,
        symbol=symbol,
        force_send=force_send,
        settings=settings,
    )
    if skip_res is not None or prepared is None:
        return skip_res or {"sent": False, "error": "Webhook preparation failed."}

    ch, target_url, payload = prepared
    try:
        resp = await send_with_pinned_ssrf_guard(
            "POST",
            target_url,
            headers={"Content-Type": "application/json; charset=utf-8"},
            json_body=payload,
            timeout_seconds=timeout,
            max_redirects=0,
        )
        code = int(resp.status_code)
        return {"sent": 200 <= code < 300, "status_code": code, "channel": ch}
    except InvalidRequestError as exc:
        logger.warning("Webhook delivery blocked by SSRF guard (%s).", ch)
        return {
            "sent": False,
            "channel": ch,
            "error": sanitize_public_error(str(exc)),
        }
    except Exception as exc:
        logger.warning("Webhook delivery failed (%s): %s", ch, type(exc).__name__)
        return {
            "sent": False,
            "channel": ch,
            "error": f"Webhook delivery failed ({type(exc).__name__}).",
        }


def send_webhook_message_sync(
    *,
    title: str,
    message: str,
    symbol: str | None = None,
    force_send: bool = False,
    settings: Settings | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Backward-compatible synchronous wrapper around `send_webhook_message()`."""
    skip_res, _prepared = _prepare_webhook_request(
        title=title,
        message=message,
        symbol=symbol,
        force_send=force_send,
        settings=settings,
    )
    if skip_res is not None:
        return skip_res

    coro = send_webhook_message(
        title=title,
        message=message,
        symbol=symbol,
        force_send=force_send,
        settings=settings,
        timeout=timeout,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=max(2.0, timeout + 5.0))
