"""sv_command: ekran ve sohbet aynı öneri→onay servisinden geçer; kod tek kullanımlık,
süreli ve yalnız önerildiği kanaldan kabul edilir."""
from __future__ import annotations

from fastapi.testclient import TestClient

from packages import commands


def test_code_is_single_use_channel_bound_and_expires(monkeypatch):
    monkeypatch.setattr(commands, "_PROPOSALS", {})
    ran = []
    commands.register("t_kind", lambda p: ran.append(p) or "done")
    code = commands.prepare("t_kind", {"x": 1}, source="screen", message="deneme")
    assert commands.peek(code, source="chat") is None                  # başka kanal göremez
    assert commands.confirm(code, source="chat") is None and ran == []
    prop, result = commands.confirm(code, source="screen")
    assert result == "done" and ran == [{"x": 1}] and prop["message"] == "deneme"
    assert commands.confirm(code, source="screen") is None            # ikinci onay işlem yapmaz
    code = commands.prepare("t_kind", {"x": 2}, source="screen")
    commands._PROPOSALS[code]["ts"] -= commands.TTL_SEC + 1
    assert commands.confirm(code, source="screen") is None and len(ran) == 1


def test_screen_command_routes():
    from apps.api.main import app

    c = TestClient(app)
    r = c.post("/api/v1/commands/prepare", json={"kind": "close_position", "position_id": "yok"})
    assert r.status_code == 404
    assert c.post("/api/v1/commands/prepare", json={"kind": "open", "position_id": "x"}).status_code == 422
    assert c.post("/api/v1/commands/confirm", json={"code": "0000"}).status_code == 410
    assert c.post("/api/v1/commands/confirm", json={"code": "abc"}).status_code == 422
