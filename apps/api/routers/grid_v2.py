"""Сетка v2 — бэктест на свечах биржи (#grid-v2-2026-12-05). Owner-only, ничего не меняет."""
from fastapi import APIRouter, Body, Depends, HTTPException

from core.config import settings
from core.security import require_owner_action

router = APIRouter(prefix="/grid/v2", tags=["grid-v2"])

_GRID_FIELDS = ("start_ts", "bars", "return_pct", "underlying_pct", "grid_profit", "round_trips",
                "stopped", "max_drawdown_pct")


def _fees() -> dict:
    return {"maker_fee": float(getattr(settings, "FUTURES_MAKER_FEE", 0.0002)),
            "taker_fee": float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))}


def _funding_pct(symbol: str) -> float:
    """(#grid-v2-hardening-2026-12-17) Ставка фондирования для бэктеста: средняя
    наблюдаемая по свопу символа, без наблюдений — FUNDING_FALLBACK_RATE_PCT.
    Постоянная ставка — приближение: знак ставки и позиции сетки меняются с
    трендом, но без неё бэктест молча считал удержание бесплатным."""
    from services import funding_cost
    from services.market_routing import _swap_symbol

    rate = funding_cost.observed_rate_pct(_swap_symbol(symbol))
    if rate is None:
        rate = funding_cost.observed_rate_pct(symbol)
    return float(rate if rate is not None else getattr(settings, "FUNDING_FALLBACK_RATE_PCT", 0.01))


def _symbols(raw: str | None) -> list[str]:
    src = raw or getattr(settings, "GRID_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT")
    return [s.strip() for s in str(src).split(",") if s.strip()]


def _candles(symbol: str, days: float) -> list:
    """Свечи для бэктеста; лимит биржи после повторов — 503 с понятной причиной."""
    from services import candle_store

    try:
        return candle_store.get(symbol, tf="5m", days=min(max(days, 10.0), 120.0))
    except Exception as exc:  # noqa: BLE001
        if candle_store._is_rate_limit(exc):
            raise HTTPException(503, "биржа ограничила частоту запросов свечей; скачанное "
                                     "сохранено — повторите через минуту") from exc
        raise HTTPException(502, f"свечи не получены: {str(exc)[:200]}") from exc


@router.get("/backtest", dependencies=[Depends(require_owner_action)])
def grid_v2_backtest(symbol: str = "BTC/USDT", days: float = 60.0, mode: str = "neutral",
                     leverage: float = 3.0, fit_hours: float = 168.0, run_hours: float = 48.0,
                     range_quantile: float = 0.1, min_step_pct: float = 0.25, details: bool = False):
    """Walk-forward одной сетки: параметры по прошлым fit_hours, прогон на run_hours."""
    from services import candle_store, grid_v2

    if mode not in ("neutral", "long", "short"):
        raise HTTPException(400, "mode")
    candles = _candles(symbol, days)
    if len(candles) < 2000:
        raise HTTPException(503, f"мало свечей: {len(candles)}")
    rep = grid_v2.walk_forward(candles, mode=mode, leverage=min(max(leverage, 1.0), 20.0),
                               fit_hours=fit_hours, run_hours=run_hours,
                               range_quantile=range_quantile, min_step_pct=min_step_pct,
                               funding_rate_pct=_funding_pct(symbol), **_fees())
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
            candles = _candles(sym, days)
        except Exception as exc:  # noqa: BLE001
            out["results"].append({"symbol": sym, "error": str(exc)[:200]})
            continue
        if len(candles) < 2000:
            out["results"].append({"symbol": sym, "error": f"мало свечей: {len(candles)}"})
            continue
        for m in mds:
            for lev in levs:
                rep = grid_v2.walk_forward(candles, mode=m, leverage=lev, fit_hours=fit_hours,
                                           run_hours=run_hours, funding_rate_pct=_funding_pct(sym),
                                           **_fees())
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
        cs = _candles(sym, max(days, 20.0))
        if len(cs) < 4000:
            raise HTTPException(503, f"{sym}: мало свечей {len(cs)}")
        data[sym] = cs
    return grid_v2.robustness(data, select_symbols=sel, holdout_symbols=hold, mode=mode,
                              leverage=min(max(leverage, 1.0), 20.0), **_fees())


# ── бумажные боты ───────────────────────────────────────────────────────────

def _engine():
    from services.grid_v2_engine import GridV2Engine

    return GridV2Engine()


@router.get("/state", dependencies=[Depends(require_owner_action)])
def grid_v2_state():
    return _engine().snapshot()


@router.get("/preview", dependencies=[Depends(require_owner_action)])
def grid_v2_preview(symbol: str = "BTC/USDT", mode: str = "neutral", leverage: float | None = None,
                    investment: float | None = None):
    """Авто-параметры по прошлым 7 суткам: диапазон, число сеток, шаг, стопы —
    под бюджет конверта и минимумы площадки. sizing.blocked — почему сетку
    открыть нельзя (spec тогда null)."""
    try:
        return _engine().preview(symbol, mode=mode, leverage=leverage, investment=investment)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/bots", dependencies=[Depends(require_owner_action)])
def grid_v2_create(payload: dict = Body(...)):
    """Создать бота. Без `spec` — авто-параметры; со `spec` — ручные (lower, upper,
    grids, mode, spacing, investment, leverage, stop_lower, stop_upper)."""
    symbol = str(payload.get("symbol") or "")
    if not symbol:
        raise HTTPException(400, "symbol")
    spec = payload.get("spec")
    if isinstance(spec, dict):
        spec = {**spec, "maker_fee": float(getattr(settings, "FUTURES_MAKER_FEE", 0.0002)),
                "taker_fee": float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))}
    try:
        return _engine().create(symbol, spec=spec, mode=str(payload.get("mode") or "neutral"),
                                leverage=payload.get("leverage"), investment=payload.get("investment"))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/bots/{bot_id}/stop", dependencies=[Depends(require_owner_action)])
def grid_v2_stop(bot_id: str):
    try:
        return _engine().stop(bot_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/auto", dependencies=[Depends(require_owner_action)])
def grid_v2_auto(payload: dict = Body(...)):
    return _engine().set_auto(bool(payload.get("enabled")))


@router.post("/tick", dependencies=[Depends(require_owner_action)])
def grid_v2_tick():
    return _engine().tick()
