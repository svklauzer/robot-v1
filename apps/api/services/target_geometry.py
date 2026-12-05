"""Цель должна оплачивать риск (#target-geometry-2026-12-04).

Стоп тренда стоит за KAMA часовика (+буфер), а TP1 — у ближайшей структуры в
коридоре TP1_MIN_PCT..TP1_MAX_PCT. Два числа считаются независимо, и при входе
далеко от KAMA стоп оказывается дальше цели: сделка планирует потерять больше,
чем заработать на первой цели.

Замер (выгрузки 04.07–04.12, сделки с траекторией, R = net / плановый убыток стопа):

    тренд, TP1/стоп < 0.75    −0.421R / −0.241R   (первая / вторая половина)
    тренд, TP1/стоп 0.75–1.0  −0.566R / −0.705R
    тренд, TP1/стоп 1.0–1.5   −0.044R / +0.108R
    тренд, TP1/стоп ≥ 1.5     +0.281R / −0.075R
    CRT, край диапазона < стопа  −0.589R / −0.684R
    CRT, край ≥ стопа            −0.027R / +0.072R

Сдвинуть цель до 1R или стоп до цели такие сделки не спасает (реплей по
траекториям хуже факта в обеих половинах) — их надо не брать. Порог 1R — это
«первая цель оплачивает риск», а не подобранное число.

Нога цели — по движку: у тренда TP1 (первая структура), у CRT в режиме "range"
TP2 (противоположный край диапазона; TP1 там — середина). Скальп, range и
reversal правило не трогает: у них разрыв по геометрии не воспроизводится.
"""
from __future__ import annotations

from core.config import settings

_TARGET_LEG = {"trend": "tp1", "crt": "tp2"}


def _engine(regime: str | None) -> str:
    from services.exposure_guard import ExposureGuard

    return ExposureGuard.engine_of_regime(str(regime or "").lower())


def mode() -> str:
    value = str(getattr(settings, "TARGET_GEOMETRY_GATE_MODE", "enforce") or "enforce").lower()
    return value if value in ("off", "shadow", "enforce") else "enforce"


def evaluate(*, side: str, entry: float, stop: float, tp1: float, tp2: float,
             regime: str | None) -> dict | None:
    """Вердикт по геометрии плана. None — движок вне правила или гейт выключен."""
    current = mode()
    if current == "off":
        return None
    engines = {
        e.strip().lower()
        for e in str(getattr(settings, "TARGET_GEOMETRY_GATE_ENGINES", "trend,crt") or "").split(",")
        if e.strip()
    }
    engine = _engine(regime)
    if engine not in engines or engine not in _TARGET_LEG:
        return None
    try:
        entry, stop, tp1, tp2 = float(entry), float(stop), float(tp1), float(tp2)
    except (TypeError, ValueError):
        return None
    risk = abs(entry - stop)
    if entry <= 0 or risk <= 0:
        return None
    leg = _TARGET_LEG[engine]
    target = tp1 if leg == "tp1" else tp2
    is_long = str(side).lower() in ("long", "buy")
    reward = (target - entry) if is_long else (entry - target)
    target_r = reward / risk
    min_r = float(getattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0))
    would_block = target_r < min_r
    return {
        "mode": current,
        "engine": engine,
        "target_leg": leg,
        "target_r": round(target_r, 4),
        "min_r": min_r,
        "stop_pct": round(risk / entry * 100.0, 4),
        "target_pct": round(reward / entry * 100.0, 4),
        "would_block": would_block,
        "blocks": current == "enforce" and would_block,
    }


def cap_stop(*, side: str, entry: float, stop: float, tp1: float,
             regime: str | None) -> dict:
    """Стоп не шире первой цели (#stop-cap-2026-12-05).

    Стоп тренда стоит за KAMA часовика (+буфер) и после растянутого входа
    уходит на 1.4–2.4% при TP1 1.2–1.3% (лента 05.12: все шесть трендовых
    кандидатов ночи отвергнуты гейтом геометрии). Вместо отказа стоп можно
    подтянуть к TP1/MIN_R — тогда план оплачивает риск по построению.

    Решение о включении — по /analytics/stop-width-market (ход цены по свечам,
    поле stop_capped_to_tp1.only_tp1_below_stop против same_trades_actual_stop,
    обе половины). До проверки TREND_STOP_CAP_MODE=off.
    """
    mode = str(getattr(settings, "TREND_STOP_CAP_MODE", "off") or "off").lower()
    out = {"mode": mode, "applied": False, "stop": stop}
    if mode not in ("shadow", "enforce") or _engine(regime) != "trend":
        return out
    try:
        entry, stop, tp1 = float(entry), float(stop), float(tp1)
    except (TypeError, ValueError):
        return out
    risk = abs(entry - stop)
    is_long = str(side).lower() in ("long", "buy")
    reward = (tp1 - entry) if is_long else (entry - tp1)
    min_r = float(getattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0))
    if entry <= 0 or risk <= 0 or reward <= 0 or reward / risk >= min_r:
        return out
    new_risk = reward / min_r
    new_stop = entry - new_risk if is_long else entry + new_risk
    out.update({"would_apply": True, "stop_pct_before": round(risk / entry * 100, 4),
                "stop_pct_after": round(new_risk / entry * 100, 4), "stop_capped": new_stop})
    if mode == "enforce":
        out.update({"applied": True, "stop": new_stop})
    return out
