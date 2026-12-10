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


def snap_stop(*, side: str, entry: float, stop: float, round_fn,
              toward_entry: bool = True) -> float:
    """Стоп в сетку цен биржи так, чтобы округление не меняло риск в худшую сторону.

    Округление «к ближайшему» (``price_to_precision``) уносит стоп после cap
    на тик от входа ровно в половине случаев: риск становится чуть больше
    reward/min_r, ``target_r`` = 0.99… < 1.0 и гейт отвергает план, который
    cap только что построил как «ровно 1R» (#stop-snap-2026-12-10). На дешёвых
    символах (тик 0.02–0.08 % цены) это не «0.9999», а до 25–50 % кандидатов.

    ``toward_entry=True`` — стоп не дальше исходного (cap: сохраняет ≥ min_r),
    ``False`` — не ближе исходного (пол: сохраняет ≥ floor). Шаг тика не
    известен вызывающему, поэтому стоп сдвигается на удваивающуюся малую
    величину, пока ``round_fn`` не вернёт цену на нужной стороне. Если так не
    вышло (грубый тик, риск схлопнулся к входу), возвращается обычное округление.
    """
    try:
        entry, stop = float(entry), float(stop)
    except (TypeError, ValueError):
        return stop
    is_long = str(side).lower() in ("long", "buy")
    # long: стоп ниже входа; «к входу» = вверх. short — наоборот.
    sign = (1.0 if is_long else -1.0) * (1.0 if toward_entry else -1.0)

    def _ok(price: float) -> bool:
        if price <= 0 or (is_long and price >= entry) or (not is_long and price <= entry):
            return False  # стоп обязан остаться по свою сторону от входа
        return (price - stop) * sign >= 0.0

    try:
        nearest = float(round_fn(stop))
    except Exception:  # noqa: BLE001
        return stop
    if _ok(nearest):
        return nearest
    step = max(abs(entry), 1e-12) * 1e-9
    for _ in range(48):
        try:
            cand = float(round_fn(stop + sign * step))
        except Exception:  # noqa: BLE001
            return nearest
        if _ok(cand):
            return cand
        step *= 2.0
    return nearest


def _stop_floor_pct() -> tuple[float, str]:
    """Пол финального стопа и имя настройки, из которой он взят.

    Это пол, который держит сам планировщик тренда: стоп по KAMA не ближе
    TZ_STOP_MIN_DIST_PCT от цены (market_intelligence._tz_stop, зажим по полу).
    Запасной LEVELS_MIN_STOP_PCT — только если пол планировщика не задан.
    """
    for name in ("TZ_STOP_MIN_DIST_PCT", "LEVELS_MIN_STOP_PCT"):
        try:
            value = float(getattr(settings, name, 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value, name
    return 0.0, ""


def stop_floor(*, side: str, entry: float, stop: float, regime: str | None,
               round_fn=None) -> dict:
    """Пол на ФИНАЛЬНЫЙ стоп (#stop-floor-final-2026-12-10).

    Планировщик тренда ставит стоп не ближе TZ_STOP_MIN_DIST_PCT от цены, а
    после этого стоп меняют: вход сдвигается к VWAP/стене (entry_zone) и
    вычитается из дистанции стопа один-в-один, cap подтягивает стоп к TP1.
    ADA #1532: перенос на 0.4414% свёл стоп с 0.599% до 0.157% при полу 0.40;
    размер позиции считается от итогового расстояния, узкий стоп раздувает qty.
    Потолок ENTRY_ZONE_MAX_DRIFT_PCT ограничивает перенос, но пол не
    гарантирует: стоп 0.40-0.60% после допустимого переноса окажется ниже пола.
    Его держит эта функция, уже на выходе цепочки.
    Только тренд (как и cap); скальп/range не трогаем.
    """
    mode = str(getattr(settings, "TARGET_GEOMETRY_STOP_FLOOR_MODE", "shadow") or "shadow").lower()
    out = {"mode": mode, "applied": False, "stop": stop}
    if mode not in ("shadow", "enforce") or _engine(regime) != "trend":
        return out
    try:
        entry, stop = float(entry), float(stop)
    except (TypeError, ValueError):
        return out
    floor_pct, floor_source = _stop_floor_pct()
    if entry <= 0 or floor_pct <= 0:
        return out
    is_long = str(side).lower() in ("long", "buy")
    risk = abs(entry - stop)
    # стоп не по свою сторону входа — не наша ошибка, другие гейты это ловят
    if risk <= 0 or (is_long and stop >= entry) or (not is_long and stop <= entry):
        return out
    pct = risk / entry * 100.0
    # стоп, зажатый планировщиком ровно на пол, не «ниже пола»: равенство с
    # точностью до плавающей запятой нарушением не считается
    if pct >= floor_pct * (1.0 - 1e-9):
        return out
    new_risk = entry * floor_pct / 100.0
    new_stop = entry - new_risk if is_long else entry + new_risk
    if round_fn is not None:
        new_stop = snap_stop(side=side, entry=entry, stop=new_stop, round_fn=round_fn,
                             toward_entry=False)
    out.update({"would_apply": True, "stop_pct_before": round(pct, 4),
                "stop_pct_after": round(abs(entry - new_stop) / entry * 100.0, 4),
                "floor_pct": floor_pct, "floor_source": floor_source,
                "stop_floored": new_stop})
    if mode == "enforce":
        out.update({"applied": True, "stop": new_stop})
    return out


def finalize_stop(*, side: str, entry: float, stop: float, tp1: float,
                  regime: str | None, round_fn=None) -> dict:
    """Одна цепочка «cap → снап к сетке → пол» для основного пути и пред-прохода.

    Раньше пред-проход считал cap отдельно и без округления, а основной путь —
    с ним: пред-проход пропускал кандидатов, которых публикация отвергала, и
    наоборот (#stop-chain-2026-12-10). Теперь оба вызывают эту функцию.
    """
    cap = cap_stop(side=side, entry=entry, stop=stop, tp1=tp1, regime=regime)
    cur = float(stop)
    if cap.get("applied"):
        cur = float(cap["stop"])
        if round_fn is not None:
            cur = snap_stop(side=side, entry=entry, stop=cur, round_fn=round_fn,
                            toward_entry=True)
    floor = stop_floor(side=side, entry=entry, stop=cur, regime=regime, round_fn=round_fn)
    if floor.get("applied"):
        cur = float(floor["stop"])
    return {"stop": cur, "stop_cap": cap, "stop_floor": floor}


def raw_target_r(*, side: str, entry: float, stop: float, tp1: float, tp2: float,
                 regime: str | None) -> float | None:
    """target_r без округления до 4 знаков — для записи отказа: 0.99996 и 0.3
    в payload выглядят как «0.9999» и «0.3», а это разные причины."""
    try:
        engine = _engine(regime)
        if engine not in _TARGET_LEG:
            return None
        entry, stop, tp1, tp2 = float(entry), float(stop), float(tp1), float(tp2)
        risk = abs(entry - stop)
        if entry <= 0 or risk <= 0:
            return None
        target = tp1 if _TARGET_LEG[engine] == "tp1" else tp2
        is_long = str(side).lower() in ("long", "buy")
        reward = (target - entry) if is_long else (entry - target)
        return reward / risk
    except Exception:  # noqa: BLE001
        return None
