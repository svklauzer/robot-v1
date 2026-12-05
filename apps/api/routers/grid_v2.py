"""Сетка v2 — бэктест на свечах биржи (#grid-v2-2026-12-05). Owner-only, ничего не меняет."""
from fastapi import APIRouter, Depends, HTTPException

from core.config import settings
from core.security import require_owner_action

router = APIRouter(prefix="/grid/v2", tags=["grid-v2"])

_GRID_FIELDS = ("start_ts", "bars", "return_pct", "underlying_pct", "grid_profit", "round_trips",
                "stopped", "max_drawdown_pct")


def _fees() -> dict:
    return {"maker_fee": float(getattr(settings, "FUTURES_MAKER_FEE", 0.0002)),
            "taker_fee": float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))}


def _symbols(raw: str | None) -> list[str]:
    src = raw or getattr(settings, "GRID_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT")
    return [s.strip() for s in str(src).split(",") if s.strip()]


@router.get("/backtest", dependencies=[Depends(require_owner_action)])
def grid_v2_backtest(symbol: str = "BTC/USDT", days: float = 60.0, mode: str = "neutral",
                     leverage: float = 3.0, fit_hours: float = 168.0, run_hours: float = 48.0,
                     range_quantile: float = 0.1, min_step_pct: float = 0.25, details: bool = False):
    """Walk-forward одной сетки: параметры по прошлым fit_hours, прогон на run_hours."""
    from services import candle_store, grid_v2

    if mode not in ("neutral", "long", "short"):
        raise HTTPException(400, "mode")
    candles = candle_store.get(symbol, tf="5m", days=min(max(days, 10.0), 120.0))
    if len(candles) < 2000:
        raise HTTPException(503, f"мало свечей: {len(candles)}")
    rep = grid_v2.walk_forward(candles, mode=mode, leverage=min(max(leverage, 1.0), 20.0),
                               fit_hours=fit_hours, run_hours=run_hours,
                               range_quantile=range_quantile, min_step_pct=min_step_pct, **_fees())
    rep["symbol"], rep["candles"] = symbol, len(candles)
    rep["grids"] = rep["grids"] if details else [{k: g[k] for k in _GRID_FIELDS} for g in rep["grids"]]
    return rep


@router.get("/compare", dependencies=[Depends(require_owner_action)])
def grid_v2_compare(symbols: str | None = None, days: float = 60.0, leverages: str = "1,3,5",
                    modes: str = "neutral,long,short", fit_hours: float = 168.0,
                    run_hours: float = 48.0):
    """Сводка walk-forward по символам × режимам × плечу, без списка сеток."""
    from services import candle_store, grid_v2

    out = {"days": days, "fit_hours": fit_hours, "run_hours": run_hours, "results": []}
    levs = [min(max(float(x), 1.0), 20.0) for x in leverages.split(",") if x.strip()]
    mds = [m for m in modes.split(",") if m in ("neutral", "long", "short")]
    for sym in _symbols(symbols):
        try:
            candles = candle_store.get(sym, tf="5m", days=min(max(days, 10.0), 120.0))
        except Exception as exc:  # noqa: BLE001
            out["results"].append({"symbol": sym, "error": str(exc)[:200]})
            continue
        if len(candles) < 2000:
            out["results"].append({"symbol": sym, "error": f"мало свечей: {len(candles)}"})
            continue
        for m in mds:
            for lev in levs:
                rep = grid_v2.walk_forward(candles, mode=m, leverage=lev, fit_hours=fit_hours,
                                           run_hours=run_hours, **_fees())
                rep.pop("grids", None)
                out["results"].append({"symbol": sym, **rep})
    return out


@router.get("/robustness", dependencies=[Depends(require_owner_action)])
def grid_v2_robustness(select: str = "BTC/USDT,ETH/USDT", holdout: str = "SOL/USDT",
                       mode: str = "neutral", leverage: float = 1.0, days: float = 60.0):
    """27 наборов параметров: выбор на первой половине select, проверка на второй
    половине и на holdout. Ничего не меняет."""
    from services import candle_store, grid_v2

    sel, hold = _symbols(select), _symbols(holdout)
    data = {}
    for sym in sel + hold:
        cs = candle_store.get(sym, tf="5m", days=min(max(days, 20.0), 120.0))
        if len(cs) < 4000:
            raise HTTPException(503, f"{sym}: мало свечей {len(cs)}")
        data[sym] = cs
    return grid_v2.robustness(data, select_symbols=sel, holdout_symbols=hold, mode=mode,
                              leverage=min(max(leverage, 1.0), 20.0), **_fees())
