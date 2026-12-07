"""Дончиан 20/10 на дневках — бумажная книга (#donchian-engine-2026-12-07)."""
from fastapi import APIRouter, Body, Depends, HTTPException

from core.security import require_owner_action

router = APIRouter(prefix="/donchian", tags=["donchian"])


def _engine():
    from services.donchian_engine import DonchianEngine

    return DonchianEngine()


@router.get("/state", dependencies=[Depends(require_owner_action)])
def donchian_state():
    """Капитал книги, открытые позиции с уровнем выхода по каналу, уровни
    пробоя на завтра по каждому символу, история сделок."""
    return _engine().snapshot()


@router.post("/auto", dependencies=[Depends(require_owner_action)])
def donchian_auto(enabled: bool = Body(..., embed=True)):
    """Вкл/выкл новые входы. Открытые позиции ведутся до выхода в любом случае."""
    return _engine().set_auto(enabled)


@router.post("/tick", dependencies=[Depends(require_owner_action)])
def donchian_tick():
    """Внеочередной тик (обычно — фоновый цикл каждые ~20 с)."""
    return _engine().tick()


@router.post("/positions/{symbol:path}/close", dependencies=[Depends(require_owner_action)])
def donchian_close(symbol: str):
    try:
        return _engine().close_position(symbol, "manual")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
