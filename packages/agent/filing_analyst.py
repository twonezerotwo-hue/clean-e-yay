"""Dosya özetleyici (kh_fund: "haber analisti dosyayı özetler, rakamlar koddan gelir").

Temel olay defterindeki (fund_events.jsonl) rehberlik bildirimi parçalarını yerel/ücretsiz
modelle 1–2 cümlelik Türkçe özete çevirir. Özetteki HER sayı kaynak parçalarda geçmek
zorunda; geçmeyen sayı varsa özet atılır (``ungrounded``). Yön ve güç kodla hesaplanır
(fundamentals.signal); özet yalnız açıklamadır, karara girmez. Orkestratörden geçer.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from packages.ops.store import read_jsonl_tail, write_text_atomic

PER_RUN = 2
SYSTEM = (
    "Sen bir şirket bildirimi özetçisisin. Yalnız verilen parçalara dayan. 1-2 cümlelik sade Türkçe özet "
    'yaz ve yalnız JSON döndür: {"summary": "..."}. Parçalarda olmayan hiçbir sayı yazma; yatırım tavsiyesi verme.'
)
_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def path() -> Path:
    return Path(os.environ.get("FILING_SUMMARIES_PATH", "data/runtime/filing_summaries.json"))


def _load() -> dict[str, dict]:
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _norm_num(n: str) -> str:
    return n.replace(",", ".").rstrip("0").rstrip(".") if "." in n.replace(",", ".") else n


def grounded(summary: str, source: str) -> bool:
    """Özetteki her sayı kaynakta da geçiyor mu (binlik/ondalık ayırıcı farkı yok sayılır)."""
    have = {_norm_num(n) for n in _NUM.findall(source.replace(",", ""))} | {_norm_num(n) for n in _NUM.findall(source)}
    return all(_norm_num(n) in have or _norm_num(n.replace(",", "")) in have for n in _NUM.findall(summary))


def run(client: Any = None, limit: int = PER_RUN) -> dict[str, Any]:
    from packages.agent import orchestrator
    from packages.data.providers import fundamentals

    done = _load()
    todo = [e for e in reversed(read_jsonl_tail(fundamentals.events_path(), 500))
            if e.get("snippets") and e.get("key") not in done][:limit]
    if not todo:
        return {"status": "OK", "summaries": 0}
    wrote = 0
    for ev in todo:
        source = " ".join(str(s) for s in ev.get("snippets") or [])[:2500]
        user = f"ŞİRKET: {ev.get('symbol')}\nTÜR: {ev.get('type')} ({ev.get('direction')})\nPARÇALAR:\n{source}"
        res = orchestrator.call("filing_analyst", SYSTEM, user, untrusted=source, client=client)
        if res.outcome in {"no_model", "over_budget", "error"}:
            break
        summary = str((res.data or {}).get("summary") or "").strip() if isinstance(res.data, dict) else ""
        ok = res.outcome == "ok" and 20 <= len(summary) <= 600 and grounded(summary, source)
        done[str(ev.get("key"))] = {"symbol": ev.get("symbol"), "type": ev.get("type"), "filed": ev.get("filed"),
                                    "summary": summary if ok else None,
                                    "status": "ok" if ok else ("blocked" if res.outcome == "blocked_input"
                                                               else "ungrounded" if summary else res.outcome),
                                    "model": res.model, "at": time.time()}
        wrote += int(ok)
    path().parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path(), json.dumps(done, ensure_ascii=False))
    return {"status": "OK", "summaries": wrote}


def by_symbol(last: int = 2) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in sorted(_load().values(), key=lambda r: float(r.get("at") or 0), reverse=True):
        if row.get("summary") and len(out.setdefault(str(row.get("symbol")), [])) < last:
            out[str(row["symbol"])].append({k: row.get(k) for k in ("type", "filed", "summary")})
    return out


__all__ = ["by_symbol", "grounded", "run"]
