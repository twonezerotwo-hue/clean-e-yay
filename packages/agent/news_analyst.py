"""Haber analisti ajanı (ag_news; owner kararı 1 Aralık 2026: ücretsiz modelle başla).

Tam metni çekilmiş makaleleri (news_article_cache, status OK) okur ve yapılandırılmış
etiket üretir: hangi işlem varlığı, yön (bullish/bearish/neutral), güç (0–1) ve
metinden AYNEN alıntı. Alıntısı metinde bulunmayan, evren dışı ya da biçimi bozuk
etiket atılır (uydurma kanıt girmez). Ücretsiz model: önce yerel (Ollama), yoksa
ücretsiz uzak sağlayıcı (ortak bütçe kapısıyla). Kamu haberi olduğu için uzak modele
gidebilir. KARAR VERMEZ: etiketler kalıcı kanıt defterine yazılır, karar zincirine
bağlı değildir.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from packages.ops.store import write_text_atomic

PER_RUN = 4
MIN_WORDS = 60
# Alıntı bir cümle olmalı: sayfadaki fiyat bandı ("BTC $61,180 + 2.8%") kanıt değildir
# (1 Aralık 2026: 112 etiketin 39'u böyleydi).
MIN_QUOTE_WORDS = 6
MAX_TEXT_CHARS = 3500
SYSTEM = (
    "Sen bir piyasa haber analistisin. Yalnız verilen makale metnine dayan. Sadece JSON döndür: "
    '{"labels": [{"symbol": "<listeden>", "direction": "bullish|bearish|neutral", '
    '"strength": 0.0-1.0, "duration_h": <etkinin sürmesi beklenen saat, 1-720>, '
    '"quote": "<metinden kelimesi kelimesine 1 cümle>"}]}. '
    "Makale listedeki varlıkları etkilemiyorsa boş liste döndür. Karar ya da işlem önerme."
)
# Bilgi grafiği doğrulaması (kh_newstag): etiketin sembolü metinde ya doğrudan (takma ad)
# ya da grafikte o sembole bağlı bir varlık (ülke, boğaz, boru hattı…) üzerinden geçmeli.
SYMBOL_ALIASES = {
    "BTCUSD": ["bitcoin", "btc", "crypto", "cryptocurrency"], "ETHUSD": ["ethereum", "ether", "eth", "crypto"],
    "XAUUSD": ["gold", "bullion", "altın"], "XAGUSD": ["silver", "gümüş"], "BRENT": ["brent", "oil", "crude", "petrol"],
    "WTI": ["wti", "oil", "crude", "petrol"], "COPPER": ["copper", "bakır"], "XLE": ["energy", "exxon", "chevron"],
    "XLK": ["tech", "technology", "semiconductor", "chip", "software"], "XLV": ["health", "pharma", "biotech", "drug"],
    "XLP": ["consumer staples", "staples", "grocer"], "NVDA": ["nvidia"], "TEM": ["tempus"], "CLNN": ["clene"],
    "SPCX": ["spacex"], "DODO": ["dodo"], "SKYAI": ["skyai"],
}
MAX_DURATION_H = 720


def path() -> Path:
    return Path(os.environ.get("NEWS_AGENT_LABELS_PATH", "data/runtime/news_agent_labels.jsonl"))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def graph_support(symbol: str, text: str) -> str | None:
    """Etiketin dayanağı: ``direct:<takma ad>`` / ``graph:<varlık>``; yoksa None."""
    t = str(text or "").casefold()
    for alias in SYMBOL_ALIASES.get(symbol, [symbol.lower()]):
        if re.search(rf"(?<!\w){re.escape(alias)}", t):
            return f"direct:{alias}"
    try:
        from packages.world_graph.engine import load_graph

        entities = load_graph().entities
    except Exception:
        entities = ()
    for e in entities:
        if symbol in ((e.attributes or {}).get("asset_symbols") or []) and any(
                re.search(rf"(?<!\w){re.escape(a)}(?!\w)", t) for a in e.aliases):
            return f"graph:{e.entity_id}"
    return None


def quote_words(quote: str) -> int:
    """Alıntıdaki harfli kelime sayısı (rakam, para ve yüzde sayılmaz)."""
    return len(re.findall(r"[^\W\d_]{2,}", quote or ""))


def validate(raw: Any, text: str, universe: set[str]) -> tuple[list[dict], int]:
    """Model çıktısını süz: (geçerli etiketler, atılan sayısı)."""
    labels = (raw or {}).get("labels") if isinstance(raw, dict) else None
    if not isinstance(labels, list):
        return [], 0
    body = _norm(text)
    ok, dropped = [], 0
    for item in labels:
        try:
            sym = str(item["symbol"]).upper().strip()
            direction = str(item["direction"]).lower().strip()
            strength = max(0.0, min(1.0, float(item.get("strength", 0.5))))
            quote = str(item.get("quote") or "").strip()
            raw_dur = item.get("duration_h")
            duration = int(float(raw_dur)) if raw_dur is not None else None
        except (KeyError, TypeError, ValueError):
            dropped += 1
            continue
        if sym not in universe or direction not in {"bullish", "bearish", "neutral"} or len(quote) < 20 \
                or quote_words(quote) < MIN_QUOTE_WORDS or _norm(quote) not in body:
            dropped += 1
            continue
        support = graph_support(sym, text)
        if support is None:                      # metin bu varlığa ne doğrudan ne grafikle bağlı
            dropped += 1
            continue
        if duration is not None and not 1 <= duration <= MAX_DURATION_H:
            duration = None
        ok.append({"symbol": sym, "direction": direction, "strength": round(strength, 2), "quote": quote[:300],
                   "duration_h": duration, "support": support})
    return ok, dropped


def _parse(text: str) -> Any:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def _seen() -> set[str]:
    try:
        return {json.loads(line).get("key") for line in path().read_text(encoding="utf-8").splitlines() if line}
    except (OSError, ValueError):
        return set()


def run(client: Any = None, limit: int = PER_RUN) -> dict[str, Any]:
    """Etiketlenmemiş en yeni makaleleri etiketle; özet döndür. Çağrı orkestratörden
    geçer (model, bütçe, enjeksiyon süzgeci, şema, çalışma kaydı)."""
    from packages.agent import orchestrator
    from packages.agent.llm import client as llm_client
    from packages.data.providers.news import article_enrichment
    from packages.data.registry import assets as asset_registry

    client = client if client is not None else llm_client.get_client()
    if client is None:
        return {"status": "NO_MODEL"}
    universe = set(asset_registry.trade_symbols())
    items = (article_enrichment._load().get("items") or {}).values()
    seen = _seen()
    todo = sorted((v for v in items if v.get("status") == "OK" and int(v.get("word_count") or 0) >= MIN_WORDS
                   and v.get("key") not in seen), key=lambda v: str(v.get("fetched_at") or ""), reverse=True)[:limit]
    written = labels = dropped = 0
    rows = []
    for art in todo:
        text = str(art.get("excerpt") or art.get("description") or "")[:MAX_TEXT_CHARS]
        user = (f"VARLIK LİSTESİ: {', '.join(sorted(universe))}\nBAŞLIK: {art.get('title') or ''}\n"
                f"MAKALE METNİ:\n{text}")
        res = orchestrator.call("news_analyst", SYSTEM, user, untrusted=text, client=client)
        if res.outcome in {"no_model", "over_budget", "error"}:
            continue
        # Süzgece takılan metin etiketlenmez ama defterde işaretlenir (yeniden denenmez).
        ok, bad = validate(res.data, text, universe) if res.outcome != "blocked_input" else ([], 0)
        labels += len(ok)
        dropped += bad
        rows.append({"key": art.get("key"), "url": art.get("url"), "source": art.get("source"),
                     "title": art.get("title"), "labeled_at": time.time(), "model": res.model,
                     "labels": ok, "dropped": bad, **({"blocked": True} if res.outcome == "blocked_input" else {})})
        written += 1
    if rows:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        old = p.read_text(encoding="utf-8") if p.exists() else ""
        write_text_atomic(p, old + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        _announce(rows)
    return {"status": "OK", "articles": written, "labels": labels, "dropped": dropped}


STRONG = 0.6


def _announce(rows: list[dict]) -> None:
    """Güçlü yönlü etiket olay günlüğüne (kh_trigger: tick erken koşar). Makale başına bir kez."""
    try:
        from packages.events import log as event_log
    except Exception:
        return
    for r in rows:
        strong = [lab for lab in r.get("labels") or []
                  if lab.get("direction") != "neutral" and float(lab.get("strength") or 0) >= STRONG]
        if strong:
            try:
                event_log.append("news.labeled", {"title": str(r.get("title") or "")[:160],
                                                  "symbols": sorted({lab["symbol"] for lab in strong})},
                                 key=f"news.labeled:{r.get('key')}")
            except Exception:
                pass


def report(last: int = 50) -> dict[str, Any]:
    try:
        rows = [json.loads(x) for x in path().read_text(encoding="utf-8").splitlines() if x][-last:]
    except (OSError, ValueError):
        return {"status": "NO_DATA"}
    labels = [lab for r in rows for lab in r.get("labels") or []]
    dropped = sum(int(r.get("dropped") or 0) for r in rows)
    return {"status": "OK", "articles": len(rows), "labels": len(labels),
            "grounded_share": round(len(labels) / (len(labels) + dropped), 4) if labels or dropped else None,
            "recent": [{"title": r.get("title"), "labels": r.get("labels")} for r in rows[-5:]]}


__all__ = ["graph_support", "quote_words", "report", "run", "validate"]
