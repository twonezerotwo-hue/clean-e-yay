"""ui_voice Web Push: RFC 8291 şifreli yük cihazda çözülür, VAPID imzası doğrulanır,
yalnız bilinen push servisleri kabul edilir, 404/410 abonelik silinir."""
from __future__ import annotations

import base64
import json
import struct
import urllib.error

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from packages.notifications import webpush

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _device() -> tuple[ec.EllipticCurvePrivateKey, str, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return key, _b64(pub), b"0123456789abcdef"


def _decrypt(body: bytes, ua_key, ua_pub: str, auth: bytes) -> bytes:
    """Tarayıcının yaptığı çözme (RFC 8291) — sunucu kodundan bağımsız yazıldı."""
    salt, (rs, idlen) = body[:16], struct.unpack("!IB", body[16:21])
    as_pub = body[21:21 + idlen]
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = webpush._hkdf(auth, shared, b"WebPush: info\x00" + base64.urlsafe_b64decode(ua_pub + "==") + as_pub, 32)
    cek = webpush._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = webpush._hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
    assert rs == 4096 and plain.endswith(b"\x02")
    return plain[:-1]


def test_payload_decrypts_on_device_and_vapid_signature_verifies():
    ua_key, ua_pub, auth = _device()
    body = webpush.encrypt(b'{"title":"x"}', ua_pub, _b64(auth))
    assert _decrypt(body, ua_key, ua_pub, auth) == b'{"title":"x"}'
    header = webpush.vapid_header(ENDPOINT, webpush._private_key(), 1_000_000.0)
    token, k = header.removeprefix("vapid t=").split(", k=")
    head, claims, sig = token.split(".")
    assert json.loads(base64.urlsafe_b64decode(claims + "=="))["aud"] == "https://fcm.googleapis.com"
    raw = base64.urlsafe_b64decode(sig + "==")
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.urlsafe_b64decode(k + "=="))
    pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert k == webpush.public_key()                                  # anahtar kalıcı, her çağrıda aynı


def test_only_known_push_services_and_valid_keys_are_accepted():
    _, ua_pub, auth = _device()
    assert webpush.subscribe(ENDPOINT, ua_pub, _b64(auth)) == 1
    assert webpush.subscribe(ENDPOINT, ua_pub, _b64(auth)) == 1        # aynı cihaz yenilenir
    for bad in ("https://evil.example.com/x", "http://fcm.googleapis.com/x"):
        try:
            webpush.subscribe(bad, ua_pub, _b64(auth))
            raise AssertionError(bad)
        except ValueError:
            pass
    try:
        webpush.subscribe(ENDPOINT + "2", ua_pub[:20], _b64(auth))
        raise AssertionError("short key")
    except ValueError:
        pass
    assert webpush.unsubscribe(ENDPOINT) and webpush.subscriptions() == []


def test_send_delivers_and_drops_expired_devices(monkeypatch):
    ua_key, ua_pub, auth = _device()
    webpush.subscribe(ENDPOINT, ua_pub, _b64(auth))
    webpush.subscribe("https://updates.push.services.mozilla.com/wpush/v2/gone", ua_pub, _b64(auth))
    got = []

    class _Resp:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=None):
        if req.full_url.endswith("gone"):
            raise urllib.error.HTTPError(req.full_url, 410, "Gone", {}, None)
        got.append((req.headers, req.data))
        return _Resp()

    monkeypatch.setattr("packages.data.providers.ohlcv.is_fixture_mode", lambda: False)
    monkeypatch.setattr(webpush.urllib.request, "urlopen", fake)
    out = webpush.send("Paper açıldı · BTCUSD LONG 1h", "Boyut $1000", "pos-opened-p1")
    assert out == {"sent": 1, "removed": 1, "subscriptions": 2}
    headers, data = got[0]
    assert headers["Content-encoding"] == "aes128gcm" and headers["Authorization"].startswith("vapid t=")
    msg = json.loads(_decrypt(data, ua_key, ua_pub, auth))
    assert msg == {"title": "Paper açıldı · BTCUSD LONG 1h", "body": "Boyut $1000", "tag": "pos-opened-p1"}
    assert [s["endpoint"] for s in webpush.subscriptions()] == [ENDPOINT]


def test_push_criteria_match_the_screen():
    assert webpush.message_for("notification.new", {"priority": "medium", "id": "n1"}) is None
    assert webpush.message_for("notification.new", {"priority": "high", "id": "n1", "title": "T",
                                                    "body_short": "B"}) == ("T", "B", "notif-n1")
    closed = webpush.message_for("position.closed", {"id": "p1", "symbol": "XAUUSD", "side": "short",
                                                     "timeframe": "4h", "pnl_usd": -12.5, "reason": "SL"})
    assert closed == ("Paper kapandı · XAUUSD SHORT 4h", "PnL $-12.5 · SL", "pos-closed-p1")
    assert webpush.message_for("tick.done", {}) is None


def test_push_routes():
    from apps.api.main import app

    c = TestClient(app)
    key = c.get("/api/v1/notifications/push/key").json()
    assert len(base64.urlsafe_b64decode(key["public_key"] + "==")) == 65 and key["subscriptions"] == 0
    _, ua_pub, auth = _device()
    body = {"endpoint": ENDPOINT, "keys": {"p256dh": ua_pub, "auth": _b64(auth)}}
    assert c.post("/api/v1/notifications/push/subscribe", json=body).json()["subscriptions"] == 1
    bad = {**body, "endpoint": "https://evil.example.com/x"}
    assert c.post("/api/v1/notifications/push/subscribe", json=bad).status_code == 422
    assert c.post("/api/v1/notifications/push/test").json()["subscriptions"] == 1
    assert c.post("/api/v1/notifications/push/unsubscribe", json={"endpoint": ENDPOINT}).json()["subscriptions"] == 0
