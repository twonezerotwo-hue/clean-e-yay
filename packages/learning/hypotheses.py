"""Hipotez üretici (hedef mimari rs_hypo) — karneden ve geri bildirimden sınanabilir fikir.

Mevcut ölçümlerden deterministik olarak hipotez çıkarır ve her birine onu kabul ya da
ret edecek ölçümü yazar; YETKİSİ YOKTUR: hiçbir ağırlığa, eşiğe, kapıya dokunmaz, kapı
gevşetmeyi önermez (Iron Law 2: engellenen adayların kârlı görünmesi yalnız "ölç"
hipotezidir). Kaynaklar:
- alt-sinyal karnesi: EDGE hükmü alan sinyal × TF (oy adayı) ve INVERSE (ters sinyal);
- kapı karşı-olgu (7 gün): engellediği adaylar ortalamada kârlı görünen ilk engel;
- owner geri bildirimi: bakılmadan süresi dolan adayların yönü tutuyorsa;
- şampiyon/aday replay: bekleyen ağırlık önerisinin hükmü.
Çıktı: kimlik (içerikten), kaynak, iddia, kanıt sayıları, önerilen sınama ve sınamanın
kendiliğinden koşulmuş sonucu (``result``): SUPPORTED / REJECTED / UNCONFIRMED /
INSUFFICIENT. Sonuç da yetkisizdir; owner kararına girdi olur.
"""
from __future__ import annotations

import hashlib
import math
from statistics import mean, stdev
from typing import Any

MIN_N = 30
MIN_DAYS = 5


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


# ── sınamalar (rs_hypo): her hipotez kendi yazılı sınamasından otomatik geçer ──
def test_gate(blocker: str, gates: dict) -> dict:
    """Gün kümeli %95 aralık + iki yarıda tekrar. Kapı yine de yalnız kısıtlayıcıdır."""
    days = ((gates.get("by_first_blocker") or {}).get(blocker) or {}).get("day_means") or {}
    vals = [float(v) for _, v in sorted(days.items())]
    if len(vals) < MIN_DAYS:
        return {"verdict": "INSUFFICIENT", "n_days": len(vals), "need_days": MIN_DAYS}
    m, se = mean(vals), stdev(vals) / math.sqrt(len(vals))
    lo, hi = m - 1.96 * se, m + 1.96 * se
    half = len(vals) // 2
    h1, h2 = mean(vals[:half]), mean(vals[half:])
    verdict = ("SUPPORTED" if lo > 0 and h1 > 0 and h2 > 0
               else "REJECTED" if hi < 0 or (h1 <= 0 and h2 <= 0) else "UNCONFIRMED")
    return {"verdict": verdict, "n_days": len(vals), "mean_day_net_r": round(m, 4),
            "ci95": [round(lo, 4), round(hi, 4)], "halves": [round(h1, 4), round(h2, 4)]}


def test_feedback(fb: dict) -> dict:
    """Bakılmadan dolan adayların isabeti, 'hep aşağı' ve yön-dengeli plaseboya karşı."""
    exp = (fb.get("decisions") or {}).get("expired") or {}
    n, hit, up, longs = (exp.get("fwd_scored") or 0, exp.get("fwd_hit_share"), exp.get("fwd_up_share"),
                         exp.get("fwd_long_share"))
    if n < MIN_N or hit is None or up is None or longs is None:
        return {"verdict": "INSUFFICIENT", "n": n}
    always_down = 1.0 - up
    balanced = longs * up + (1.0 - longs) * (1.0 - up)
    base = max(always_down, balanced)
    z = (hit - base) / math.sqrt(max(base * (1.0 - base), 1e-9) / n)
    verdict = "SUPPORTED" if z > 1.96 else "REJECTED" if hit <= base else "UNCONFIRMED"
    return {"verdict": verdict, "n": n, "hit_share": hit, "always_down": round(always_down, 4),
            "balanced_placebo": round(balanced, 4), "z": round(z, 2)}


def test_scorecard(s: dict) -> dict:
    """Karne hükmü plasebo ve maliyetle verilir; ikinci dönem tutarlılığı 'stable'."""
    if s.get("stable") and (s.get("edge_pct") or 0) > 0 and s.get("verdict") == "EDGE":
        return {"verdict": "SUPPORTED", "stable": True}
    if s.get("verdict") == "INVERSE" and s.get("stable"):
        return {"verdict": "SUPPORTED", "stable": True, "note": "ters çalışma iki dönemde de"}
    return {"verdict": "UNCONFIRMED", "stable": bool(s.get("stable")), "note": "ikinci dönemde tutmadı ya da ölçülmedi"}


def test_replay(rep: dict) -> dict:
    """Yürüyen testte örneklem dışı kazanç > 0 ve aşırı uyum farkı küçükse destek."""
    props = [p for p in ((rep.get("walk_forward") or {}).get("proposals") or [])
             if p.get("to_version") == rep.get("candidate_version")]
    if not props:
        return {"verdict": "INSUFFICIENT", "note": "yürüyen test sonucu yok"}
    p = props[0]
    oos = (p.get("out_of_sample") or {}).get("gain")
    ins = (p.get("in_sample") or {}).get("gain")
    if oos is None:
        return {"verdict": "INSUFFICIENT"}
    gap = abs((ins or 0.0) - oos)
    verdict = "SUPPORTED" if oos > 0 and gap <= 0.02 else "REJECTED" if oos <= 0 else "UNCONFIRMED"
    return {"verdict": verdict, "out_of_sample_gain": oos, "in_sample_gain": ins, "overfit_gap": round(gap, 4)}


def _result(h: dict, sections: dict) -> dict:
    src = h["source"]
    if src == "gate_counterfactual":
        blocker = h["claim"].split("'")[1]
        return test_gate(blocker, sections.get("gate_counterfactual") or {})
    if src == "owner_feedback":
        return test_feedback(sections.get("owner_feedback") or {})
    if src == "subsignal_scorecard":
        return test_scorecard(h.get("evidence") or {})
    if src == "champion_replay":
        return test_replay(sections.get("champion_replay") or {})
    return {"verdict": "INSUFFICIENT"}


def generate(sections: dict[str, Any]) -> dict[str, Any]:
    hyps = (from_scorecard(sections.get("subsignal_scorecard") or {})
            + from_gates(sections.get("gate_counterfactual") or {})
            + from_feedback(sections.get("owner_feedback") or {})
            + from_replay(sections.get("champion_replay") or {}))
    verdicts: dict[str, int] = {}
    for h in hyps:
        h["result"] = _result(h, sections)
        verdicts[h["result"]["verdict"]] = verdicts.get(h["result"]["verdict"], 0) + 1
    return {"count": len(hyps), "authority": "none", "verdicts": verdicts, "hypotheses": hyps}


__all__ = ["generate"]
