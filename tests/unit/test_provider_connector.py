"""dp_connect: tek bağlayıcı — devre kesici, tek yeniden deneme, süreç bölümlü durum."""
from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.request

import pytest

from packages.data.providers import connector

URL = "https://api.example.test/v1/x"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "err", {}, io.BytesIO(b""))


def _script(monkeypatch, outcomes):
    """Her çağrıda sıradaki sonucu ver: istisna ise at, değilse yanıt dön."""
    calls = []

    def fake(req, timeout=None):
        calls.append(req)
        out = outcomes[min(len(calls) - 1, len(outcomes) - 1)]
        if isinstance(out, BaseException):
            raise out
        return _Resp(out)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return calls


def test_success_passes_response_through(monkeypatch):
    calls = _script(monkeypatch, [b'{"a": 1}'])
    with connector.urlopen(urllib.request.Request(URL), timeout=5) as resp:
        assert json.load(resp) == {"a": 1}
    assert len(calls) == 1
    row = connector.status()["hosts"]["api.example.test"]
    assert row["ok"] == 1 and row["failures"] == 0 and row["state"] == "closed"


def test_transient_get_is_retried_once(monkeypatch):
    calls = _script(monkeypatch, [_http_error(503), b"ok"])
    with connector.urlopen(URL, timeout=5) as resp:
        assert resp.read() == b"ok"
    assert len(calls) == 2
    row = connector.status()["hosts"]["api.example.test"]
    assert row["retries"] == 1 and row["failures"] == 1 and row["ok"] == 1


@pytest.mark.parametrize("exc", [_http_error(429), _http_error(404), urllib.error.URLError(TimeoutError("t"))])
def test_no_retry_on_rate_limit_client_error_or_timeout(monkeypatch, exc):
    calls = _script(monkeypatch, [exc, b"never"])
    with pytest.raises(type(exc)):
        connector.urlopen(URL, timeout=5)
    assert len(calls) == 1


def test_post_is_never_retried(monkeypatch):
    calls = _script(monkeypatch, [_http_error(502), b"never"])
    req = urllib.request.Request(URL, data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError):
        connector.urlopen(req, timeout=5)
    assert len(calls) == 1


def test_breaker_opens_after_five_failures_and_skips_network(monkeypatch):
    calls = _script(monkeypatch, [urllib.error.URLError(TimeoutError("t"))])
    for _ in range(connector.FAIL_THRESHOLD):
        with pytest.raises(urllib.error.URLError):
            connector.urlopen(URL, timeout=5)
    assert len(calls) == connector.FAIL_THRESHOLD
    with pytest.raises(connector.CircuitOpen) as info:
        connector.urlopen(URL, timeout=5)
    assert isinstance(info.value, urllib.error.URLError)      # çağıranlar ağ hatası gibi yakalar
    assert len(calls) == connector.FAIL_THRESHOLD              # açık devrede ağa çıkılmadı
    st = connector.status()
    assert st["open"] == ["api.example.test"]
    assert st["hosts"]["api.example.test"]["short_circuited"] == 1
    # başka host etkilenmez
    _script(monkeypatch, [b"ok"])
    with connector.urlopen("https://other.example.test/", timeout=5) as resp:
        assert resp.read() == b"ok"


def test_client_errors_keep_breaker_closed(monkeypatch):
    _script(monkeypatch, [_http_error(404)])
    for _ in range(connector.FAIL_THRESHOLD * 2):
        with pytest.raises(urllib.error.HTTPError):
            connector.urlopen(URL, timeout=5)
    row = connector.status()["hosts"]["api.example.test"]
    assert row["state"] == "closed" and row["client_errors"] == connector.FAIL_THRESHOLD * 2


def test_half_open_trial_closes_or_doubles_cooldown(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(connector, "_clock", lambda: clock[0])
    _script(monkeypatch, [urllib.error.URLError(ConnectionResetError())])
    for _ in range(3):  # 3 çağrı × (1 + 1 yeniden deneme) = 6 hata ≥ 5
        with pytest.raises(urllib.error.URLError):
            connector.urlopen(URL, timeout=5)
    assert connector.status()["open"] == ["api.example.test"]
    clock[0] += connector.BASE_COOLDOWN_SEC + 1                # süre doldu: yarı açık
    with pytest.raises(urllib.error.URLError):
        connector.urlopen(URL, timeout=5)                      # deneme düştü
    snap = connector._snapshot()["api.example.test"]
    assert snap["state"] == "open" and snap["cooldown_sec"] == 2 * connector.BASE_COOLDOWN_SEC
    clock[0] += 2 * connector.BASE_COOLDOWN_SEC + 1
    _script(monkeypatch, [b"ok"])
    with connector.urlopen(URL, timeout=5) as resp:
        assert resp.read() == b"ok"
    snap = connector._snapshot()["api.example.test"]
    assert snap["state"] == "closed" and snap["cooldown_sec"] == 0 and snap["consecutive"] == 0


def test_status_merges_process_sections(monkeypatch, tmp_path):
    path = tmp_path / "provider_connector.json"
    monkeypatch.setenv("PROVIDER_CONNECTOR_PATH", str(path))
    other = {"updated_epoch": time.time(), "process": "apps/tick_worker/main.py",
             "hosts": {"api.example.test": {"calls": 7, "ok": 2, "failures": 5, "state": "open",
                                            "last_error": "http_503", "last_error_at": "2026-12-01T10:00:00+00:00"}}}
    stale = {"updated_epoch": time.time() - connector.STALE_SECTION_SEC - 10, "hosts": {}}
    path.write_text(json.dumps({"processes": {"1": other, "2": stale}}), encoding="utf-8")
    _script(monkeypatch, [b"ok"])
    with connector.urlopen(URL, timeout=5):
        pass
    connector.flush()
    saved = json.loads(path.read_text(encoding="utf-8"))["processes"]
    assert "2" not in saved and "1" in saved                   # bayat bölüm atıldı
    st = connector.status()
    row = st["hosts"]["api.example.test"]
    assert row["calls"] == 8 and row["failures"] == 5 and row["state"] == "open"
    assert row["open_in"] == ["apps/tick_worker/main.py"] and st["open"] == ["api.example.test"]
    assert "quota" in st


def test_every_provider_request_goes_through_connector():
    """Sağlayıcı kodunda doğrudan urllib.request.urlopen kalmaz (tek bağlayıcı)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    offenders = []
    for base in ("packages/data/providers", "packages/discovery", "packages/agent/llm/web_search.py"):
        target = root / base
        files = [target] if target.is_file() else sorted(target.rglob("*.py"))
        for f in files:
            if f.name == "connector.py":
                continue
            if "urllib.request.urlopen(" in f.read_text(encoding="utf-8"):
                offenders.append(str(f.relative_to(root)))
    assert offenders == []
