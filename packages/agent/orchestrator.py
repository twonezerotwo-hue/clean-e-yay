"""Ajan orkestratörü (ag_orch; owner kararı 1 Aralık 2026: ücretsiz yerel modelle başla).

Her ajan çağrısı tek kapıdan geçer (config/agents_v1.0.yaml):
- model seçimi: metin işi mevcut zincir (kamu verisi: yerel önce, ücretsiz uzak yedek;
  kişisel: yalnız yerel), görsel iş yalnız yerel görsel model;
- bütçe: ajan başına günlük çağrı tavanı + uzak sağlayıcı için ortak token bütçesi;
- enjeksiyon süzgeci: güvenilmeyen girdi (haber metni) guard.screen'den geçer;
- şema doğrulama: JSON yanıt kayıttaki yapıya uymazsa atılır;
- çalışma kaydı: ajan, model, süre, token ve sonuç (agent_runs.jsonl).
Ajanlar KARAR VERMEZ; orkestratör yalnız çağrıyı yönetir, sonucu çağırana verir.
"""
from __future__ import annotations

import inspect
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from packages.data.registry.loader import CONFIG_DIR
from packages.ops.store import append_jsonl_rotating, read_jsonl_tail

REGISTRY_FILE = CONFIG_DIR / "agents_v1.0.yaml"
_MAX_LOG_BYTES = 2_000_000


@dataclass
class AgentResult:
    outcome: str               # ok | invalid_json | schema_fail | blocked_input | no_model | over_budget | error
    data: Any = None           # doğrulanmış JSON (schema varsa) ya da metin
    model: str | None = None
    source: str | None = None
    latency_ms: int = 0


def log_path() -> Path:
    return Path(os.environ.get("AGENT_RUNS_PATH", "data/runtime/agent_runs.jsonl"))


def registry() -> dict[str, Any]:
    try:
        return yaml.safe_load(REGISTRY_FILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def spec(agent: str) -> dict[str, Any]:
    s = (registry().get("agents") or {}).get(agent)
    if not isinstance(s, dict):
        raise KeyError(f"kayıtsız ajan: {agent}")
    return s


def vision_model() -> str:
    return (os.environ.get("OLLAMA_VISION_MODEL") or str((registry().get("models") or {}).get("vision_local")
                                                         or "qwen2.5vl:7b")).strip()


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _calls_today(agent: str) -> int:
    day = _today()
    return sum(1 for r in read_jsonl_tail(log_path(), 5000)
               if r.get("agent") == agent and str(r.get("at", "")).startswith(day)
               and r.get("outcome") not in {"over_budget", "blocked_input", "no_model"})


def _log(agent: str, res: AgentResult, tokens: int = 0) -> None:
    try:
        append_jsonl_rotating(log_path(), {"at": datetime.now(UTC).isoformat(), "agent": agent,
                                           "outcome": res.outcome, "model": res.model, "source": res.source,
                                           "latency_ms": res.latency_ms, "tokens": tokens},
                              max_bytes=_MAX_LOG_BYTES)
    except OSError:
        pass


def parse_json(text: str | None) -> Any:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def check_schema(data: Any, schema: dict[str, Any] | None) -> bool:
    """Zorunlu alanlar: ``list`` / ``str`` / ``number`` türü ya da izinli değer listesi."""
    if not schema:
        return True
    if not isinstance(data, dict):
        return False
    for key, rule in schema.items():
        if key not in data:
            return False
        v = data[key]
        if rule == "list" and not isinstance(v, list):
            return False
        if rule == "str" and not isinstance(v, str):
            return False
        if rule == "number" and not isinstance(v, (int, float)):
            return False
        if isinstance(rule, list) and str(v).strip().lower() not in {str(x).lower() for x in rule}:
            return False
    return True


def _client(task: str, privacy: str) -> Any:
    from packages.agent.llm import client as llm_client

    if task == "vision":
        if llm_client.get_mode() != "ollama":   # görsel model yalnız yerel (AWS'de yok)
            return None
        c = llm_client.OllamaClient()
        c.model = vision_model()
        return c
    return llm_client.get_client(private=(privacy == "private"))


def available(agent: str) -> bool:
    """Ajanın modeli bu ortamda var mı (çağrı yapmadan, kayıt yazmadan)."""
    s = spec(agent)
    return _client(str(s.get("task") or "text"), str(s.get("privacy") or "private")) is not None


def call(agent: str, system: str, user: str, *, images: list[str] | None = None,
         untrusted: str | None = None, client: Any = None) -> AgentResult:
    """Kayıtlı ajanı çağır. ``untrusted``: süzgeçten geçecek dış metin (varsayılan ``user``).
    ``images``: base64 PNG listesi (yalnız görsel ajan). ``client`` testte istemci verir."""
    from packages.agent.llm import budget, guard

    s = spec(agent)
    task, privacy = str(s.get("task") or "text"), str(s.get("privacy") or "private")
    if s.get("screen_input") and guard.screen(untrusted if untrusted is not None else user):
        res = AgentResult("blocked_input")
        _log(agent, res)
        return res
    if _calls_today(agent) >= int(s.get("daily_calls") or 0):
        res = AgentResult("over_budget")
        _log(agent, res)
        return res
    c = client if client is not None else _client(task, privacy)
    if c is not None and task == "text":
        c = budget.gate(c, (len(system) + len(user)) // 4 + int(s.get("max_tokens") or 300))
    if c is None:
        res = AgentResult("no_model")
        _log(agent, res)
        return res
    t0 = time.monotonic()
    wanted: dict[str, Any] = {"json_mode": True} if s.get("schema") else {}
    if images:
        wanted["images"] = images
    try:
        params = inspect.signature(c.complete).parameters
    except (TypeError, ValueError):
        params = {}
    if images and "images" not in params:
        res = AgentResult("no_model")
        _log(agent, res)
        return res
    kwargs = {k: v for k, v in wanted.items() if k in params}
    try:
        comp = c.complete(system, user, int(s.get("max_tokens") or 300), 0.0, **kwargs)
    except Exception:
        comp = None
    latency = int((time.monotonic() - t0) * 1000)
    if comp is None:
        res = AgentResult("error", latency_ms=latency)
        _log(agent, res)
        return res
    tokens = int(getattr(comp, "input_tokens", 0) or 0) + int(getattr(comp, "output_tokens", 0) or 0)
    if task == "text":
        budget.record(tokens, getattr(comp, "source", None))
    base = {"model": getattr(comp, "model", None), "source": getattr(comp, "source", None), "latency_ms": latency}
    if not s.get("schema"):
        res = AgentResult("ok", data=comp.text, **base)
    else:
        data = parse_json(comp.text)
        if data is None:
            res = AgentResult("invalid_json", **base)
        elif not check_schema(data, s["schema"]):
            res = AgentResult("schema_fail", data=data, **base)
        else:
            res = AgentResult("ok", data=data, **base)
    _log(agent, res, tokens)
    return res


def status(last: int = 2000) -> dict[str, Any]:
    """Ajan başına bugünkü çağrı, sonuç dağılımı, ortalama süre ve son model."""
    rows = read_jsonl_tail(log_path(), last)
    day = _today()
    out: dict[str, Any] = {}
    for name, s in (registry().get("agents") or {}).items():
        mine = [r for r in rows if r.get("agent") == name]
        today = [r for r in mine if str(r.get("at", "")).startswith(day)]
        oks = [r for r in mine if r.get("outcome") == "ok"]
        out[name] = {
            "task": s.get("task"), "privacy": s.get("privacy"), "daily_calls": s.get("daily_calls"),
            "calls_today": sum(1 for r in today if r.get("outcome") not in {"over_budget", "blocked_input", "no_model"}),
            "outcomes": dict(Counter(str(r.get("outcome")) for r in mine)),
            "avg_latency_ms": round(sum(int(r.get("latency_ms") or 0) for r in oks) / len(oks)) if oks else None,
            "last_model": next((r.get("model") for r in reversed(mine) if r.get("model")), None),
            "last_at": mine[-1].get("at") if mine else None,
        }
    return {"agents": out, "vision_model": vision_model()}


__all__ = ["AgentResult", "available", "call", "check_schema", "parse_json", "registry", "spec", "status", "vision_model"]
