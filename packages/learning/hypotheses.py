"""Hipotez üretici (hedef mimari rs_hypo) — karneden ve geri bildirimden sınanabilir fikir.

Mevcut ölçümlerden deterministik olarak hipotez çıkarır ve her birine onu kabul ya da
ret edecek ölçümü yazar; YETKİSİ YOKTUR: hiçbir ağırlığa, eşiğe, kapıya dokunmaz, kapı
gevşetmeyi önermez (Iron Law 2: engellenen adayların kârlı görünmesi yalnız "ölç"
hipotezidir). Kaynaklar:
- alt-sinyal karnesi: EDGE hükmü alan sinyal × TF (oy adayı) ve INVERSE (ters sinyal);
- kapı karşı-olgu (7 gün): engellediği adaylar ortalamada kârlı görünen ilk engel;
- owner geri bildirimi: bakılmadan süresi dolan adayların yönü tutuyorsa;
- şampiyon/aday replay: bekleyen ağırlık önerisinin hükmü.
Çıktı: kimlik (içerikten), kaynak, iddia, kanıt sayıları, önerilen sınama.
"""
from __future__ import annotations

import hashlib
from typing import Any

MIN_N = 30


def _hid(*parts: Any) -> str:
    return "hyp_" + hashlib.sha1("|".join(map(str, parts)).encode("utf-8")).hexdigest()[:10]


def from_scorecard(card: dict) -> list[dict]:
    out = []
    for tf, block in sorted((card.get("per_timeframe") or {}).items()):
        for name, s in sorted((block.get("signals") or {}).items()):
            verdict, n = s.get("verdict"), int(s.get("n") or 0)
            if n < MIN_N or verdict not in {"EDGE", "INVERSE"}:
                continue
            claim = (f"{name} {tf}'de yön bilgisi taşıyor (isabet {s.get('hit_rate')}, edge {s.get('edge_pct')}%)"
                     if verdict == "EDGE" else
                     f"{name} {tf}'de ters çalışıyor (isabet {s.get('hit_rate')}); oyu yön bilgisini bozuyor olabilir")
            out.append({
                "id": _hid("scorecard", tf, name, verdict), "source": "subsignal_scorecard", "claim": claim,
                "evidence": {"n": n, "hit_rate": s.get("hit_rate"), "edge_pct": s.get("edge_pct"),
                             "stable": s.get("stable"), "verdict": verdict},
                "test": "Aynı çıkışla rastgele yön plasebosuna karşı gerçek zamanlı, maliyetli sınama; "
                        "iki dönemde de geçerse owner'a oy önerisi (ağırlık owner onayıyla).",
            })
    return out


def from_gates(gates: dict) -> list[dict]:
    out = []
    for blocker, s in sorted((gates.get("by_first_blocker") or {}).items()):
        if blocker == "opened" or int(s.get("n") or 0) < MIN_N or (s.get("mean_net_r") or 0) <= 0:
            continue
        out.append({
            "id": _hid("gate", blocker), "source": "gate_counterfactual",
            "claim": f"'{blocker}' engelinin durdurduğu adaylar son {gates.get('window_days')} günde ortalama "
                     f"+{s['mean_net_r']} net R yaptı",
            "evidence": {"n": s["n"], "mean_net_r": s["mean_net_r"]},
            "test": "Gün kümeli %95 aralık ve ikinci dönemde tekrar; kapı yalnız kısıtlayıcıdır — "
                    "sonuç gevşetme değil, owner'a bilgi (Iron Law 2).",
        })
    return out


def from_feedback(fb: dict) -> list[dict]:
    exp = (fb.get("decisions") or {}).get("expired") or {}
    if int(exp.get("fwd_scored") or 0) < MIN_N or (exp.get("fwd_hit_share") or 0) <= 0.5:
        return []
    return [{
        "id": _hid("feedback", "expired"), "source": "owner_feedback",
        "claim": f"Bakılmadan süresi dolan onay adaylarının %{round(exp['fwd_hit_share'] * 100, 1)}'i yönünde gitti",
        "evidence": {"n": exp["fwd_scored"], "mean_fwd_ret_pct": exp.get("mean_fwd_ret_pct"),
                     "fwd_hit_share": exp["fwd_hit_share"]},
        "test": "Aynı adayların aynı ufukta 'hep aşağı' ve yön-dengeli plaseboya karşı isabeti; "
                "geçerse onay kuyruğu bildirimi önceliklendirilir (owner kararı).",
    }]


def from_replay(rep: dict) -> list[dict]:
    if not rep or rep.get("verdict") in {None, "INSUFFICIENT"}:
        return []
    return [{
        "id": _hid("replay", rep.get("candidate_version"), rep.get("verdict")), "source": "champion_replay",
        "claim": f"Bekleyen ağırlık {rep.get('candidate_version')} canlı {rep.get('champion_version')}'e göre: "
                 f"{rep.get('verdict')}",
        "evidence": {"samples": rep.get("samples"), "ci95": rep.get("candidate_minus_champion_ci95")},
        "test": "Yürüyen testte örneklem dışı kazanç > 0 ve aşırı uyum farkı küçükse owner'a terfi paketi.",
    }]


def generate(sections: dict[str, Any]) -> dict[str, Any]:
    hyps = (from_scorecard(sections.get("subsignal_scorecard") or {})
            + from_gates(sections.get("gate_counterfactual") or {})
            + from_feedback(sections.get("owner_feedback") or {})
            + from_replay(sections.get("champion_replay") or {}))
    return {"count": len(hyps), "authority": "none", "hypotheses": hyps}


__all__ = ["generate"]
