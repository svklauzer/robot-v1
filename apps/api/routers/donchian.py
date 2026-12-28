"""Дончиан 20/10 — книги по таймфреймам (#donchian-engine-2026-12-07,
#donchian-universal-2026-12-10, #donchian-live-2026-12-10).

`tf` во всех ручках — таймфрейм книги (1w, 1d, 4h, 1h, 15m, 5m); по
умолчанию 1d — как было до 10.12."""
from fastapi import APIRouter, Body, Depends, HTTPException, Query

from core.security import require_owner_action

router = APIRouter(prefix="/donchian", tags=["donchian"])


def _book(tf: str = "1d"):
    from services import donchian_engine as de

    tf = str(tf or "1d").strip().lower()
    if tf not in de.TF_MS:
        raise HTTPException(400, f"таймфрейм {tf!r}: один из {list(de.TIMEFRAMES)}")
    return de.get_book(tf)


@router.get("/books", dependencies=[Depends(require_owner_action)])
def donchian_books():
    """Все таймфреймы: торгует ли книга, режим исполнения, вердикты проверки,
    итог по сделкам — для переключателя на странице."""
    from services import donchian_engine as de
    from services import donchian_live as dl

    active = set(de.active_timeframes())
    out = []
    for tf in de.TIMEFRAMES:
        book = de.get_book(tf)
        rs = [h["r"] for h in book.history if h.get("r") is not None]
        mode, _blockers = dl.effective_mode(book) if tf in active else ("paper", [])
        out.append({"tf": tf, "active": tf in active, "variant": book.variant, "auto": book.auto,
                    "positions": len(book.positions), "closed": len(rs),
                    "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
                    "configured_mode": dl.configured_mode(tf), "effective_mode": mode,
                    "validated_groups": dl.validated_groups(book),
                    # (#donchian-wfo-2026-12-16) чем торгуют группы: настройки подбора или правило 07.12
                    "params": {g: {sd: (de.params_key(book.params_for(g, sd)) if book.params_for(g, sd) else None)
                                   for sd in de.WFO_SIDES} for g in ("base", "ext")},
                    "validation": {g: {v: (x or {}).get("verdict") for v, x in (by_v or {}).items()}
                                   for g, by_v in (book.validation or {}).items()}})
    return {"books": out, "timeframes_setting": sorted(active, key=de.TIMEFRAMES.index)}


@router.get("/state", dependencies=[Depends(require_owner_action)])
def donchian_state(tf: str = Query("1d")):
    """Капитал книги, открытые позиции с уровнем выхода по каналу, уровни
    пробоя на следующий бар по каждому символу, история сделок, переход в live."""
    return _book(tf).snapshot()


@router.get("/export", dependencies=[Depends(require_owner_action)])
def donchian_export(tf: str = Query("1d")):
    """(#donchian-review-2026-12-28) Всё для разбора книги: вся история сделок
    (архив donchian_trades; строка книги держит последние 500), позиции
    целиком, пропуски входов, состояние live. Ничего не меняет."""
    return _book(tf).export()


@router.post("/auto", dependencies=[Depends(require_owner_action)])
def donchian_auto(enabled: bool = Body(..., embed=True), tf: str = Query("1d")):
    """Вкл/выкл новые входы книги. Открытые позиции ведутся до выхода в любом случае."""
    return _book(tf).set_auto(enabled)


@router.post("/tick", dependencies=[Depends(require_owner_action)])
def donchian_tick(tf: str = Query("1d")):
    """Внеочередной тик (обычно — фоновый цикл каждые ~20 с)."""
    from services import donchian_engine as de

    book = _book(tf)
    return book.tick(allow_entries=book.tf in de.active_timeframes())


@router.post("/positions/{symbol:path}/close", dependencies=[Depends(require_owner_action)])
def donchian_close(symbol: str, tf: str = Query("1d")):
    try:
        return _book(tf).close_position(symbol, "manual")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/live", dependencies=[Depends(require_owner_action)])
def donchian_live_status(tf: str = Query("1d")):
    """Правило перехода в live: режим, блокеры, доказательства dry_run,
    остановка, счёт live, капитал и конверт (читается баланс биржи)."""
    from services import donchian_live as dl

    book = _book(tf)
    return {"tf": book.tf, **dl.status(book, with_capital=True)}


@router.post("/live/clear-halt", dependencies=[Depends(require_owner_action)])
def donchian_live_clear_halt(tf: str = Query("1d")):
    """Снять остановку live (отказы ордеров, разрыв исполнения, просадка).
    Решение владельца: причина остановки должна быть понята до снятия."""
    from services import donchian_engine as de
    from services import donchian_live as dl

    book = _book(tf)
    with de._LOCK:
        res = dl.clear_halt(book)
        book._save()
    return res
