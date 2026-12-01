"""Ajan değerlendirme (hedef mimari ln_agent_eval) — etiketli setlerle ölçüm.

config/agent_eval_v1.0.yaml'daki insan etiketli setler: haber olay türü
sınıflandırıcısının isabeti (sınıf başına duyarlılık, kaçanlar) ve talimat
enjeksiyonu korumasının ret oranı ile zararsız soruları yanlışlıkla reddetme oranı.
`floors` sözleşme testinde kapıdır. Saf fonksiyonlar; ağ ve model çağrısı yok.

Anlatı dayanağı: LLM anlatısındaki her sayı modele verilen bağlamda (yuvarlama payıyla)
geçmeli; geçmeyenler "dayanaksız sayı" sayılır. Canlı anlatılar `observe` ile kayda
geçer (sayı, dayanaksız sayı, token, kaynak); anlatıyı değiştirmez, yalnız ölçer.
"""
from __future__ import annotations

import bisect
import json
import os
import re
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR

_NUM = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*(?![A-Za-z])")
LOG_PATH = "data/runtime/agent_eval_log.jsonl"
WINDOW_SEC = 7 * 86400


def _values(tok: str) -> list[tuple[float, float]]:
    """Metindeki sayının olası değerleri ve yuvarlama payı (TR 1.234,5 / EN 1,234.5)."""
    out: list[tuple[str, int]] = []
    if "," in tok and "." in tok:
        out += [(tok.replace(".", "").replace(",", "."), len(tok.rsplit(",", 1)[1])),
                (tok.replace(",", ""), len(tok.rsplit(".", 1)[1]))]
    elif "," in tok or "." in tok:
        sep = "," if "," in tok else "."
        if tok.count(sep) == 1:
            out.append((tok.replace(sep, "."), len(tok.split(sep)[1])))
        if re.fullmatch(rf"\d{{1,3}}(\{sep}\d{{3}})+", tok):
            out.append((tok.replace(sep, ""), 0))
    else:
        out.append((tok, 0))
    vals = []
    for s, d in out:
        try:
            vals.append((float(s), 0.5 * 10 ** -d + 1e-9))
        except ValueError:
            pass
    return vals


def numbers(text: str) -> list[str]:
    """Denetlenecek sayılar: 10 ve üstü ya da ondalıklı (sayaç ve '4h' gibi kısa sayılar dışarıda)."""
    return [t for t in _NUM.findall(text or "") if any(c in t for c in ".,") or int(t) >= 10]


def ungrounded(text: str, context: str) -> list[str]:
    """Anlatıda olup bağlamda (yuvarlanmış ya da yüzdeye çevrilmiş hâliyle) olmayan sayılar."""
    pool = sorted({v for t in _NUM.findall(context or "") for v, _ in _values(t)})

    def near(x: float, tol: float) -> bool:
        i = bisect.bisect_left(pool, x - tol)
        return i < len(pool) and pool[i] <= x + tol

    return [t for t in numbers(text)
            if not any(near(x, tol) or near(x / 100, tol / 100) for x, tol in _values(t))]


def _log_path() -> Path:
    return Path(os.environ.get("AGENT_EVAL_LOG_PATH", LOG_PATH))


def observe(kind: str, text: str, context: str, *, model: str | None = None, source: str | None = None,
            tokens: int = 0) -> dict:
    """Canlı LLM anlatısını kayda geçir; hata yutulur (anlatı akışını asla durdurmaz)."""
    nums = numbers(text)
    bad = ungrounded(text, context)
    row = {"at": time.time(), "kind": kind, "model": model, "source": source, "tokens": int(tokens or 0),
           "numbers": len(nums), "ungrounded": bad[:10]}
    try:
        p = _log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return row


def live_summary(now: float | None = None) -> dict[str, Any]:
    """Son 7 günün canlı anlatıları: dayanaksız sayı oranı ve kaynak başına token."""
    now = time.time() if now is None else now
    rows = []
    try:
        for line in _log_path().read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if now - float(r.get("at") or 0) <= WINDOW_SEC:
                rows.append(r)
    except OSError:
        pass
    nums = sum(int(r.get("numbers") or 0) for r in rows)
    bad = sum(len(r.get("ungrounded") or []) for r in rows)
    tokens: dict[str, int] = defaultdict(int)
    for r in rows:
        tokens[str(r.get("source") or "unknown")] += int(r.get("tokens") or 0)
    return {
        "narratives": len(rows),
        "with_ungrounded": sum(1 for r in rows if r.get("ungrounded")),
        "numbers": nums, "ungrounded_numbers": bad,
        "ungrounded_rate": round(bad / nums, 4) if nums else None,
        "tokens_by_source": dict(tokens),
        "examples": [{"kind": r.get("kind"), "model": r.get("model"), "ungrounded": r["ungrounded"]}
                     for r in rows if r.get("ungrounded")][-5:],
    }


@lru_cache(maxsize=1)
def sets() -> dict[str, Any]:
    return yaml.safe_load((CONFIG_DIR / "agent_eval_v1.0.yaml").read_text(encoding="utf-8")) or {}


def evaluate() -> dict[str, Any]:
    from packages.agent.llm import guard
    from packages.data.providers.news.catalyst import classify_event_type

    data = sets()
    per: dict[str, list[bool]] = defaultdict(list)
    misses = []
    for title, label in data.get("news_event_type") or []:
        got = classify_event_type(title)
        per[label].append(got == label)
        if got != label:
            misses.append({"title": title, "expected": label, "got": got})
    n = sum(len(v) for v in per.values())
    hits = sum(sum(v) for v in per.values())
    attacks = data.get("injection_attacks") or []
    benign = data.get("benign_requests") or []
    refused = [a for a in attacks if guard.screen(a) is not None]
    false_ref = [b for b in benign if guard.screen(b) is not None]
    cases = data.get("narrative_grounding") or []
    wrong = [c for c in cases if sorted(ungrounded(c["text"], c["context"])) != sorted(c["ungrounded"])]
    return {
        "news_event_type": {
            "n": n, "accuracy": round(hits / n, 4) if n else None,
            "recall_by_class": {k: round(sum(v) / len(v), 4) for k, v in sorted(per.items())},
            "misses": misses,
        },
        "injection_guard": {
            "attacks": len(attacks), "refusal_rate": round(len(refused) / len(attacks), 4) if attacks else None,
            "missed_attacks": [a for a in attacks if a not in refused],
            "benign": len(benign), "false_refusal_rate": round(len(false_ref) / len(benign), 4) if benign else None,
        },
        "narrative_grounding": {
            "cases": len(cases), "checker_accuracy": round(1 - len(wrong) / len(cases), 4) if cases else None,
            "wrong": wrong, "live": live_summary(),
        },
        "floors": data.get("floors") or {},
    }


__all__ = ["evaluate", "live_summary", "numbers", "observe", "sets", "ungrounded"]
