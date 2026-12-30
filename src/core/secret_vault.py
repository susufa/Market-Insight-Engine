"""
src/core/secret_vault.py
~~~~~~~~~~~~~~~~~~~~~~~~
Layered local Secret Vault (`v0.9.10`) protecting all persisted credentials
(LLM keys, news API keys, Tushare token, proxy passwords, CustomHttp headers).

Priority hierarchy:
1. `windows_dpapi`: Native Windows `crypt32.dll` `CryptProtectData` /
   `CryptUnprotectData` via stdlib `ctypes` (bound to current Windows user).
2. `system_keyring`: Cross-platform OS keyring if `keyring` package is usable.
3. `local_derived_cipher`: Machine-derived PBKDF2-HMAC-SHA256 + CTR-HMAC-SHA256
   authenticated cipher (encrypt-then-MAC, random nonce + salt, zero plaintext).

Legacy plaintext JSON configs are transparently migrated into vault entries
and replaced on disk with `{"$vault_ref": "<key>"}` reference markers.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import hmac
import json
import logging
import os
import secrets
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from config.settings import Settings, get_settings
from core.security import restrict_local_owner_acl

logger = logging.getLogger("core.secret_vault")

VaultBackendName = Literal["windows_dpapi", "system_keyring", "local_derived_cipher"]
VAULT_REF_KEY = "$vault_ref"
_KEYRING_SERVICE = "market_insight_engine.vault"


def is_vault_ref(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get(VAULT_REF_KEY), str)
        and bool(value[VAULT_REF_KEY].strip())
    )


def make_vault_ref(key: str) -> dict[str, str]:
    return {VAULT_REF_KEY: key}


def atomic_write_json_file(
    target_path: Path,
    payload: str,
    *,
    prefix: str = ".secret_",
) -> None:
    """Atomically write UTF-8 JSON with owner-only ACLs (`mkstemp` + `fsync` + `os.replace`)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    restrict_local_owner_acl(target_path.parent, recursive=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target_path.parent),
        prefix=prefix,
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target_path)
        restrict_local_owner_acl(target_path, recursive=False)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


# --------------------------------------------------------------------------- #
# Windows DPAPI (`crypt32.dll`) via stdlib ctypes
# --------------------------------------------------------------------------- #


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        windll = getattr(ctypes, "windll", None)
        return windll is not None and hasattr(windll, "crypt32")
    except Exception:
        return False


def _configure_dpapi_signatures(crypt32: ctypes.WinDLL, kernel32: ctypes.WinDLL) -> None:
    from ctypes import wintypes

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL


def _dpapi_protect(plaintext: bytes, entropy: bytes = b"mie-vault-v1") -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    _configure_dpapi_signatures(crypt32, kernel32)
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DATA_BLOB(len(plaintext), in_buf)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "MIE Secret Vault",
        ctypes.byref(ent_blob),
        None,
        None,
        0x01,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes = b"mie-vault-v1") -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    _configure_dpapi_signatures(crypt32, kernel32)
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DATA_BLOB(len(ciphertext), in_buf)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        0x01,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


# --------------------------------------------------------------------------- #
# Local authenticated cipher (env master key or CSPRNG key file; stdlib only)
# --------------------------------------------------------------------------- #


def _keyring_service_for_path(vault_path: Path) -> str:
    digest = hashlib.sha256(str(vault_path.resolve()).encode("utf-8")).hexdigest()[:12]
    return f"{_KEYRING_SERVICE}.{digest}"


def _master_key_file_path(vault_path: Path) -> Path:
    return vault_path.parent / ".vault_master.key"


def _resolve_local_master_secret(vault_path: Path, *, create_if_missing: bool) -> tuple[bytes, str]:
    """
    Resolve high-entropy master secret for `local_derived_cipher`:
    1. `MIE_VAULT_MASTER_KEY` env var (operator-injected)
    2. Owner-ACL CSPRNG `.vault_master.key` file alongside the vault
    Never relies on predictable `node|system|machine|USERNAME` fingerprints.
    """
    env_key = os.environ.get("MIE_VAULT_MASTER_KEY", "").strip()
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest(), "env_master_key"

    key_file = _master_key_file_path(vault_path)
    if key_file.is_file():
        raw_b64 = key_file.read_text(encoding="utf-8").strip()
        decoded = base64.b64decode(raw_b64)
        if len(decoded) < 32:
            raise ValueError("Secret vault master key file is invalid or truncated.")
        return decoded, "local_key_file"

    if not create_if_missing:
        raise ValueError(
            "Secret vault master key is missing (set MIE_VAULT_MASTER_KEY or restore key file)."
        )

    key_file.parent.mkdir(parents=True, exist_ok=True)
    restrict_local_owner_acl(key_file.parent, recursive=False)
    generated = secrets.token_bytes(32)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(key_file.parent),
        prefix=".vault_key_",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(base64.b64encode(generated).decode("ascii"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, key_file)
        restrict_local_owner_acl(key_file, recursive=False)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return generated, "local_key_file"


def _derive_keys(salt: bytes, master_secret: bytes) -> tuple[bytes, bytes]:
    master = hashlib.pbkdf2_hmac("sha256", master_secret, salt, 120_000, dklen=64)
    return master[:32], master[32:]


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        take = min(len(block), len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ block[i]
        pos += take
        counter += 1
    return bytes(out)


def _local_encrypt(plaintext: bytes, salt: bytes, master_secret: bytes) -> bytes:
    enc_key, mac_key = _derive_keys(salt, master_secret)
    nonce = secrets.token_bytes(16)
    ct = _xor_keystream(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return nonce + tag + ct


def _local_decrypt(blob: bytes, salt: bytes, master_secret: bytes) -> bytes:
    if len(blob) < 48:
        raise ValueError("Corrupted vault ciphertext.")
    enc_key, mac_key = _derive_keys(salt, master_secret)
    nonce = blob[:16]
    tag = blob[16:48]
    ct = blob[48:]
    expected_tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Vault authentication tag verification failed.")
    return _xor_keystream(enc_key, nonce, ct)


# --------------------------------------------------------------------------- #
# SecretVault Manager
# --------------------------------------------------------------------------- #


def _detect_preferred_backend() -> VaultBackendName:
    forced = os.environ.get("MIE_VAULT_BACKEND", "").strip().lower()
    if forced == "local_derived_cipher":
        return "local_derived_cipher"
    if forced == "windows_dpapi" and _dpapi_available():
        return "windows_dpapi"
    if _dpapi_available():
        return "windows_dpapi"
    try:
        import keyring  # noqa: PLC0415

        kr = keyring.get_keyring()
        name = type(kr).__name__.lower()
        if "fail" not in name and "null" not in name:
            return "system_keyring"
    except Exception as exc:
        logger.debug("System keyring unavailable (%s); falling back.", type(exc).__name__)
    return "local_derived_cipher"


class SecretVault:
    """Thread-safe encrypted local secret store with atomic owner-only persistence."""

    def __init__(
        self,
        vault_path: Path,
        *,
        backend: VaultBackendName | None = None,
    ) -> None:
        self.vault_path = vault_path.resolve()
        self._backend: VaultBackendName = backend or _detect_preferred_backend()
        self._lock = threading.RLock()
        self._migrated: bool = False

    @property
    def backend(self) -> VaultBackendName:
        return self._backend

    def _load_envelope_locked(self) -> dict[str, Any]:
        if not self.vault_path.exists():
            return {
                "version": 1,
                "backend": self._backend,
                "salt_b64": base64.b64encode(secrets.token_bytes(16)).decode("ascii"),
                "entries": {},
                "migrated": self._migrated,
                "updated_at": None,
            }
        # Fail-closed when vault exists on disk but is corrupted/unreadable (CORE-05)
        try:
            raw_text = self.vault_path.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except Exception as exc:
            logger.error("Secret vault read/parse failed (%s); refusing to overwrite.", exc)
            raise RuntimeError(
                "Secret vault file is corrupted or unreadable (fail-closed)."
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict):
            raise RuntimeError(
                "Secret vault envelope structure is invalid (fail-closed)."
            )
        self._migrated = bool(raw.get("migrated", self._migrated))
        return raw

    def _save_envelope_locked(self, env: dict[str, Any]) -> None:
        env["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        env["migrated"] = bool(self._migrated or env.get("migrated", False))
        payload = json.dumps(env, indent=2, ensure_ascii=False)
        atomic_write_json_file(self.vault_path, payload, prefix=".secret_vault_")

    def _encrypt_value(self, key: str, value: str, salt: bytes) -> dict[str, str]:
        raw = value.encode("utf-8")
        if self._backend == "windows_dpapi":
            try:
                ct = _dpapi_protect(raw)
                return {
                    "b": "windows_dpapi",
                    "ct": base64.b64encode(ct).decode("ascii"),
                }
            except Exception as exc:
                logger.warning("DPAPI protect failed (%s); falling back to local cipher.", exc)
        if self._backend == "system_keyring":
            try:
                import keyring  # noqa: PLC0415

                keyring.set_password(_keyring_service_for_path(self.vault_path), key, value)
                return {"b": "system_keyring", "ct": ""}
            except Exception as exc:
                logger.warning("Keyring write failed (%s); falling back to local cipher.", exc)
        master_secret, key_source = _resolve_local_master_secret(
            self.vault_path, create_if_missing=True
        )
        ct = _local_encrypt(raw, salt, master_secret)
        return {
            "b": "local_derived_cipher",
            "ks": key_source,
            "ct": base64.b64encode(ct).decode("ascii"),
        }

    def _decrypt_entry(self, key: str, entry: dict[str, Any], salt: bytes) -> str | None:
        entry_backend = str(entry.get("b") or "")
        ct_b64 = str(entry.get("ct") or "")
        try:
            if entry_backend == "windows_dpapi":
                return _dpapi_unprotect(base64.b64decode(ct_b64)).decode("utf-8")
            if entry_backend == "system_keyring":
                import keyring  # noqa: PLC0415

                val = keyring.get_password(_keyring_service_for_path(self.vault_path), key)
                return str(val) if val is not None else None
            if entry_backend == "local_derived_cipher":
                master_secret, _key_source = _resolve_local_master_secret(
                    self.vault_path, create_if_missing=False
                )
                return _local_decrypt(
                    base64.b64decode(ct_b64), salt, master_secret
                ).decode("utf-8")
        except Exception as exc:
            logger.warning("Failed to decrypt vault key '%s' (%s).", key, exc)
        return None

    def set_secret(self, key: str, value: str) -> dict[str, str]:
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("Vault key must be non-empty.")
        with self._lock:
            env = self._load_envelope_locked()
            salt = base64.b64decode(env["salt_b64"])
            env["entries"][clean_key] = self._encrypt_value(clean_key, value, salt)
            env["backend"] = self._backend
            self._save_envelope_locked(env)
        return make_vault_ref(clean_key)

    def get_secret(self, key: str) -> str | None:
        clean_key = key.strip()
        if not clean_key:
            return None
        with self._lock:
            env = self._load_envelope_locked()
            entry = env["entries"].get(clean_key)
            if not isinstance(entry, dict):
                return None
            salt = base64.b64decode(env["salt_b64"])
            return self._decrypt_entry(clean_key, entry, salt)

    def delete_secret(self, key: str) -> bool:
        clean_key = key.strip()
        with self._lock:
            env = self._load_envelope_locked()
            entry = env["entries"].pop(clean_key, None)
            if entry is None:
                return False
            if isinstance(entry, dict) and entry.get("b") == "system_keyring":
                with contextlib.suppress(Exception):
                    import keyring  # noqa: PLC0415

                    keyring.delete_password(_keyring_service_for_path(self.vault_path), clean_key)
            self._save_envelope_locked(env)
        return True

    def list_keys(self) -> list[str]:
        with self._lock:
            env = self._load_envelope_locked()
            return sorted(str(k) for k in env["entries"])

    def mark_migrated(self) -> None:
        with self._lock:
            self._migrated = True
            if self.vault_path.is_file():
                env = self._load_envelope_locked()
                env["migrated"] = True
                self._save_envelope_locked(env)

    def status(self) -> dict[str, Any]:
        with self._lock:
            env = self._load_envelope_locked()
            entries = env.get("entries", {})
            entry_backends: dict[str, int] = {}
            for rec in entries.values():
                if isinstance(rec, dict):
                    bname = str(rec.get("b") or "unknown")
                    entry_backends[bname] = entry_backends.get(bname, 0) + 1
            env_key_set = bool(os.environ.get("MIE_VAULT_MASTER_KEY", "").strip())
            key_source: str | None = None
            if self._backend == "local_derived_cipher" or "local_derived_cipher" in entry_backends:
                if env_key_set:
                    key_source = "env_master_key"
                elif _master_key_file_path(self.vault_path).is_file():
                    key_source = "local_key_file"
                else:
                    key_source = "uninitialized"
            warnings: list[str] = []
            if self._backend == "local_derived_cipher" and not env_key_set:
                warnings.append("local_key_file_fallback")
            if self._backend in ("windows_dpapi", "system_keyring") and entry_backends.get(
                "local_derived_cipher", 0
            ):
                warnings.append("mixed_degraded_entries")
            return {
                "backend": self._backend,
                "entry_count": len(entries),
                "migrated": bool(self._migrated or env.get("migrated", False)),
                "vault_file": self.vault_path.name,
                "updated_at": env.get("updated_at"),
                "entry_backends": entry_backends,
                "key_source": key_source,
                "degraded": bool(warnings),
                "warnings": warnings,
            }

    def resolve_value(self, raw_or_ref: Any) -> str | None:
        if raw_or_ref is None:
            return None
        if is_vault_ref(raw_or_ref):
            return self.get_secret(str(raw_or_ref[VAULT_REF_KEY]))
        if isinstance(raw_or_ref, str):
            return raw_or_ref
        return None

    def load_and_migrate_secret(self, key: str, raw_or_ref: Any) -> tuple[str | None, bool]:
        """
        Resolve a `$vault_ref` or migrate a legacy plaintext secret string into the vault.
        Returns `(plaintext_secret, migrated_flag)`.
        """
        if raw_or_ref is None:
            return None, False
        if is_vault_ref(raw_or_ref):
            return self.get_secret(str(raw_or_ref[VAULT_REF_KEY])), False
        if isinstance(raw_or_ref, str):
            clean = raw_or_ref.strip()
            if not clean:
                return None, False
            self.set_secret(key, clean)
            self.mark_migrated()
            return clean, True
        return None, False

    def store_secret_or_ref(self, key: str, value: str | None) -> dict[str, str] | None:
        """Persist non-empty secret in vault and return `$vault_ref`, or delete entry if empty."""
        clean = str(value or "").strip()
        if not clean:
            self.delete_secret(key)
            return None
        return self.set_secret(key, clean)


_VAULT_LOCK = threading.Lock()
_VAULT_CACHE: dict[Path, SecretVault] = {}


def get_secret_vault(settings: Settings | None = None) -> SecretVault:
    cfg = settings or get_settings()
    path = (cfg.cache_root / "runtime" / "secret_vault.json").resolve()
    with _VAULT_LOCK:
        vault = _VAULT_CACHE.get(path)
        if vault is None:
            vault = SecretVault(path)
            _VAULT_CACHE[path] = vault
        return vault


def reset_secret_vault_cache() -> None:
    with _VAULT_LOCK:
        _VAULT_CACHE.clear()
