"""Komut servisi uçları (sv_command): ekrandan gelen kâğıt işlem komutu iki adımda.

prepare → özet + tek kullanımlık kod (2 dk); confirm → kodla yürütme. Sohbet ve ses aynı
servisi "onayla <kod>" ile kullanır. Yürütme mevcut yoldan geçer (RiskGate, denetim).
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from apps.api.routers import paper_trading
from packages import commands
from packages.paper import state as paper_state

router = APIRouter(tags=["commands"])


class CommandPrepare(BaseModel):
    kind: Literal["close_position"]
    position_id: str = Field(max_length=100)


class CommandConfirm(BaseModel):
    code: str = Field(pattern=r"^\d{4}$")


commands.register("close_position", lambda p: paper_trading.close_position_manual(p["position_id"]))


@router.post("/commands/prepare")
def prepare_command(body: CommandPrepare) -> dict:
    pos = next((p for p in paper_state.load().open_positions if p.id == body.position_id), None)
    if pos is None:
        raise HTTPException(status_code=404, detail="position_not_found")
    summary = f"{pos.symbol} {pos.side.upper()} {pos.timeframe} pozisyonunun tamamı güncel fiyattan kapatılacak."
    code = commands.prepare(body.kind, {"position_id": pos.id}, source="screen", message=summary)
    return {"code": code, "summary": summary, "expires_in_sec": commands.TTL_SEC}


@router.post("/commands/confirm")
def confirm_command(body: CommandConfirm) -> dict:
    done = commands.confirm(body.code, source="screen")
    if done is None:
        raise HTTPException(status_code=410, detail="code_invalid_or_expired")
    prop, result = done
    return {"status": "done", "kind": prop["kind"], "result": result}
