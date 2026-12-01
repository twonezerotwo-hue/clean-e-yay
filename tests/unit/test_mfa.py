"""op_access: TOTP iki adımlı giriş — RFC 6238 test vektörü, kurulumdan önce kilit yok,
kod tekrar kullanılamaz, yanlış kodlarda geçici kilit, kapatma kod ister."""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from packages.ops import mfa


@pytest.fixture(autouse=True)
def _path(tmp_path, monkeypatch):
    monkeypatch.setenv("MFA_PATH", str(tmp_path / "mfa.json"))


def test_rfc6238_vector():
    secret = base64.b32encode(b"12345678901234567890").decode()      # RFC 6238 SHA1 anahtarı
    assert mfa.totp(secret, 59 // 30) == "287082"                     # 94287082'nin son 6 hanesi
    assert mfa.totp(secret, 1111111109 // 30) == "081804"


def test_enroll_confirm_verify_and_lockout():
    assert mfa.status() == {"enrolled": False, "pending": False}
    assert mfa.verify("123456") == "not_enrolled"                     # kurulmadan kilit yok
    secret = mfa.enroll()["secret"]
    assert mfa.status() == {"enrolled": False, "pending": True}
    now = 1_800_000_000.0
    assert not mfa.confirm("000000" if mfa.totp(secret, int(now // 30)) != "000000" else "111111", now)
    assert mfa.confirm(mfa.totp(secret, int(now // 30)), now)
    with pytest.raises(PermissionError):
        mfa.enroll()                                                  # kuruluyken yeniden kurulmaz
    code = mfa.totp(secret, int(now // 30) + 1)
    assert mfa.verify(code, now + 30) == "ok"
    assert mfa.verify(code, now + 31) == "wrong"                      # aynı kod ikinci kez geçmez
    for _ in range(4):
        mfa.verify("999999" if code != "999999" else "888888", now + 32)
    assert mfa.verify(mfa.totp(secret, int((now + 33) // 30) + 1), now + 33) == "locked"
    assert mfa.verify(mfa.totp(secret, int((now + 400) // 30)), now + 400) == "ok"   # kilit süresi doldu
    assert mfa.disable(mfa.totp(secret, int((now + 430) // 30)), now + 430) == "ok"
    assert mfa.status()["enrolled"] is False


def test_mfa_routes():
    from apps.api.main import app

    c = TestClient(app)
    assert c.get("/api/v1/system/mfa").json() == {"enrolled": False, "pending": False}
    assert c.post("/api/v1/system/mfa/verify", json={"code": "123456"}).json()["result"] == "not_enrolled"
    secret = c.post("/api/v1/system/mfa/enroll").json()["secret"]
    import time

    assert c.post("/api/v1/system/mfa/confirm", json={"code": "abc"}).status_code == 400
    assert c.post("/api/v1/system/mfa/confirm",
                  json={"code": mfa.totp(secret, int(time.time() // 30))}).json()["enrolled"] is True
    assert c.post("/api/v1/system/mfa/enroll").status_code == 409
    assert c.post("/api/v1/system/mfa/verify", json={"code": "12"}).json()["result"] == "wrong"
