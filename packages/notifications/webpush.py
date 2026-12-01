"""Web Push (ui_voice; owner kararı 1 Aralık 2026: kur).

Telefonda sekme kapalıyken de kritik/yüksek bildirim ve kâğıt pozisyon açılış/kapanışı
işletim sistemi bildirimine düşer (ekrandaki ölçütün aynısı). Standart Web Push:
VAPID imzası (RFC 8292) ve aes128gcm şifreli yük (RFC 8291). Yük uçtan uca şifreli;
tarayıcının push servisi (ör. Google FCM) içeriği okuyamaz.

VAPID anahtarı her sunucuda ilk kullanımda üretilir ve data/runtime'da saklanır
(yerel ve AWS ayrı anahtar; ayrı bir sır gerekmez). Abonelikler aynı klasörde, en çok
20 cihaz; yalnız bilinen push servislerine gönderilir. Gönderim arka planda; hata
bildirim akışını asla durdurmaz. 404/410 dönen abonelik silinir.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packages.ops.store import write_text_atomic

TTL_SEC = 6 * 3600
MAX_SUBSCRIPTIONS = 20
PUSH_HOSTS = (".googleapis.com", ".mozilla.com", ".windows.com", ".apple.com")
_KEY_LOCK = threading.Lock()
_SUBS_LOCK = threading.Lock()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def subs_path() -> Path:
    return Path(os.environ.get("PUSH_SUBSCRIPTIONS_PATH", "data/runtime/push_subscriptions.json"))


def key_path() -> Path:
    return Path(os.environ.get("VAPID_KEY_PATH", "data/runtime/vapid_private.pem"))


def _private_key() -> Any:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    p = key_path()
    with _KEY_LOCK:
        if p.exists():
            return serialization.load_pem_private_key(p.read_bytes(), password=None)
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, pem.decode())
        return key


def _raw_public(key: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key() -> str:
    """Tarayıcının abonelikte kullandığı uygulama sunucusu anahtarı (base64url, 65 bayt)."""
    return _b64(_raw_public(_private_key()))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload: bytes, p256dh: str, auth: str, *, as_key: Any = None, salt: bytes | None = None) -> bytes:
    """RFC 8291 aes128gcm: tek kayıt (salt | rs | idlen | keyid | şifreli metin)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ua_pub = _unb64(p256dh)
    as_key = as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _raw_public(as_key)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = _hkdf(_unb64(auth), shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + AESGCM(cek).encrypt(nonce, payload + b"\x02", None)


def vapid_header(endpoint: str, key: Any, now: float) -> str:
    """RFC 8292: ES256 JWT (aud = push servisinin kökü, 12 saat geçerli) + açık anahtar."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    u = urlsplit(endpoint)
    head = _b64(b'{"typ":"JWT","alg":"ES256"}')
    claims = _b64(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(now) + 12 * 3600,
                              "sub": "mailto:push@localhost"},
                             separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{claims}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={_b64(_raw_public(key))}"


def subscriptions() -> list[dict]:
    try:
        data = json.loads(subs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [s for s in data if isinstance(s, dict) and s.get("endpoint")] if isinstance(data, list) else []


def _save(items: list[dict]) -> None:
    subs_path().parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(subs_path(), json.dumps(items, indent=1))


def _allowed(endpoint: str) -> bool:
    u = urlsplit(endpoint)
    return u.scheme == "https" and any((u.hostname or "").endswith(h) for h in PUSH_HOSTS)


def subscribe(endpoint: str, p256dh: str, auth: str) -> int:
    """Cihaz aboneliğini kaydet (aynı uç nokta yenilenir). Geçersizse ValueError."""
    if not _allowed(endpoint):
        raise ValueError("unknown push service")
    try:
        ok = len(_unb64(p256dh)) == 65 and len(_unb64(auth)) == 16
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("invalid subscription keys")
    with _SUBS_LOCK:
        items = [s for s in subscriptions() if s["endpoint"] != endpoint]
        items.append({"endpoint": endpoint, "p256dh": p256dh, "auth": auth, "created_at": time.time()})
        items = items[-MAX_SUBSCRIPTIONS:]
        _save(items)
    return len(items)


def unsubscribe(endpoint: str) -> bool:
    with _SUBS_LOCK:
        items = subscriptions()
        kept = [s for s in items if s["endpoint"] != endpoint]
        if len(kept) != len(items):
            _save(kept)
        return len(kept) != len(items)


def _post(sub: dict, data: bytes, key: Any, now: float) -> int:
    req = urllib.request.Request(sub["endpoint"], method="POST", data=encrypt(data, sub["p256dh"], sub["auth"]),
                                 headers={"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                                          "TTL": str(TTL_SEC), "Urgency": "high",
                                          "Authorization": vapid_header(sub["endpoint"], key, now)})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return 0


def send(title: str, body: str, tag: str) -> dict[str, int]:
    """Bütün abonelere gönder; test/fikstür modunda ağa çıkmaz."""
    from packages.data.providers.ohlcv import is_fixture_mode

    items = [s for s in subscriptions() if _allowed(s["endpoint"])]
    if not items or is_fixture_mode():
        return {"sent": 0, "removed": 0, "subscriptions": len(items)}
    key, now = _private_key(), time.time()
    data = json.dumps({"title": title[:120], "body": body[:300], "tag": tag[:80]}, ensure_ascii=False).encode()
    sent, gone = 0, []
    for sub in items:
        code = _post(sub, data, key, now)
        if code in (404, 410):
            gone.append(sub["endpoint"])
        elif 200 <= code < 300:
            sent += 1
    for endpoint in gone:
        unsubscribe(endpoint)
    return {"sent": sent, "removed": len(gone), "subscriptions": len(items)}


def message_for(event_type: str, p: dict) -> tuple[str, str, str] | None:
    """Ekrandaki sistem bildirimiyle aynı ölçüt ve aynı etiket (aynı etiket üst üste binmez)."""
    if event_type == "notification.new" and p.get("priority") in {"critical", "high"}:
        return str(p.get("title") or "E-yAy"), str(p.get("body_short") or ""), f"notif-{p.get('id')}"
    if event_type in {"position.opened", "position.closed"}:
        head = f"{p.get('symbol', '')} {str(p.get('side', '')).upper()} {p.get('timeframe', '')}".strip()
        if event_type == "position.opened":
            return f"Paper açıldı · {head}", f"Boyut ${p.get('size_usd')}", f"pos-opened-{p.get('id')}"
        return f"Paper kapandı · {head}", f"PnL ${p.get('pnl_usd')} · {p.get('reason')}", f"pos-closed-{p.get('id')}"
    return None


def _safe_send(title: str, body: str, tag: str) -> None:
    try:
        send(title, body, tag)
    except Exception:  # push asla bildirim akışını durdurmaz
        pass


def on_event(event_type: str, payload: dict | None) -> None:
    """Olay yolundan çağrılır (bir kez yazılan olay); uygun olayda arka planda gönderir."""
    msg = message_for(event_type, payload or {})
    if msg is not None and subscriptions():
        threading.Thread(target=_safe_send, args=msg, daemon=True, name="webpush").start()


__all__ = ["encrypt", "message_for", "on_event", "public_key", "send", "subscribe", "subscriptions",
           "unsubscribe", "vapid_header"]
