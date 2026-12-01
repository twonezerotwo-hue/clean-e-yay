"""Sohbetin kart cevabı tick worker'ın kart dosyasından okur (29 Kasım 2026)."""
from __future__ import annotations

from packages.agent.llm import chat


def test_tickets_answer_reads_ticket_store(monkeypatch):
    from packages.paper import ticket

    monkeypatch.setattr(ticket, "load_last", lambda: {"tickets": [
        {"id": "t1", "status": "active", "symbol": "BTCUSD", "side": "long", "timeframe": "1h",
         "summary": {"entry_price": 100.0, "stop_loss": 98.0, "take_profit": 104.0,
                     "rr_ratio": 2.0, "confidence_calibrated": 0.55}},
        {"id": "t2", "status": "insufficient_rr", "symbol": "ETHUSD", "side": "short", "timeframe": "4h"},
    ]})
    text, ev = chat._tickets_answer()
    assert text.startswith("Aktif Trade Ticket'lar: BTCUSD AL 1H")
    assert ev == ["ticket:t1"]


def test_tickets_answer_without_active_card_mentions_no_broker(monkeypatch):
    from packages.paper import ticket

    monkeypatch.setattr(ticket, "load_last", lambda: {"tickets": []})
    text, ev = chat._tickets_answer()
    assert ev == ["tickets:none"]
    assert "broker" not in text.lower()
