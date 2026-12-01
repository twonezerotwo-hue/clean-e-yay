"""İki adımlı giriş (op_access; owner kararı 1 Aralık 2026: mfa).

Uzaktan (ngrok) panel girişinde yazma anahtarına ek olarak doğrulayıcı uygulamanın
6 haneli zaman kodu istenir (TOTP, RFC 6238: HMAC-SHA1, 30 sn, ±1 adım tolerans).
Owner anahtarı uygulamaya ekleyip ilk kodu doğrulayana kadar zorunlu değildir
(kilitlenme yok). Aynı kod ikinci kez kabul edilmez; 5 dakikada 5 yanlış koddan sonra
5 dakika kilit. Kapatmak ya da yeniden kurmak geçerli kod ister. Anahtar
data/runtime/mfa.json'da (git dışı).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from packages.ops.store import write_text_atomic

STEP_SEC = 30
WINDOW = 1
MAX_FAILS = 5
LOCK_SEC = 300
_LOCK = threading.Lock()


def path() -> Path:
    return Path(os.environ.get("MFA_PATH", "data/runtime/mfa.json"))


def _load() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict[str, Any]) -> None:
    path().parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path(), json.dumps(data))


def totp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def _match(secret: str, code: str, now: float, last: int) -> int | None:
    code = str(code or "").replace(" ", "").strip()
    if len(code) != 6 or not code.isdigit():
        return None
    cur = int(now // STEP_SEC)
    for step in range(cur - WINDOW, cur + WINDOW + 1):
        if step > last and hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def status() -> dict[str, bool]:
    data = _load()
    return {"enrolled": bool(data.get("secret")), "pending": bool(data.get("pending"))}


def enroll() -> dict[str, str]:
    """Yeni anahtar (bekleyen); kurulu MFA varken PermissionError (önce kapatılmalı)."""
    with _LOCK:
        data = _load()
        if data.get("secret"):
            raise PermissionError("already enrolled")
        secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        _save({"pending": secret})
    uri = f"otpauth://totp/{quote('E-yAy:owner')}?secret={secret}&issuer=E-yAy&digits=6&period={STEP_SEC}"
    return {"secret": secret, "otpauth_uri": uri}


def confirm(code: str, now: float | None = None) -> bool:
    """Bekleyen anahtarın ilk kodu doğruysa MFA kurulur."""
    now = time.time() if now is None else now
    with _LOCK:
        pending = _load().get("pending")
        step = _match(pending, code, now, -1) if pending else None
        if step is None:
            return False
        _save({"secret": pending, "last_step": step, "enrolled_at": now})
        return True


def verify(code: str, now: float | None = None) -> str:
    """ok | wrong | locked | not_enrolled."""
    now = time.time() if now is None else now
    with _LOCK:
        data = _load()
        if not data.get("secret"):
            return "not_enrolled"
        fails = [t for t in data.get("fails") or [] if now - float(t) < LOCK_SEC]
        if len(fails) >= MAX_FAILS:
            return "locked"
        step = _match(data["secret"], code, now, int(data.get("last_step", -1)))
        if step is None:
            data["fails"] = [*fails, now]
            _save(data)
            return "wrong"
        data.update(last_step=step, fails=[])
        _save(data)
        return "ok"


def disable(code: str, now: float | None = None) -> str:
    result = verify(code, now)
    if result == "ok":
        with _LOCK:
            _save({})
    return result


__all__ = ["confirm", "disable", "enroll", "status", "totp", "verify"]
