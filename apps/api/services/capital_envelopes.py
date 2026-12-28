"""Конверт капитала робота (#capital-envelopes-2026-08-21, #bury-cascade-2026-12-28).

История
-------
21.08 контуров было три — направленные, funding arb и сетка, — и они делили
один депозит вслепую (≈117% при капитале 950). Тогда появились доли на контур
с суммой ≤ 100%. 10.12 добавился Дончиан с реальными деньгами, 28.12 правило
стало «≤ 100% у контуров с реальными деньгами» (#money-envelopes-2026-12-28).

28.12 (вердикт владельца по выгрузке signals.json) внутридневной каскад, сетка
и арбитраж удалены: перевеса нет ни у одного движка. Деньгами торгует один
контур — Дончиан. Модуль оставлен как единое место ответа на вопрос «сколько
капитала отдано контуру и не обещано ли больше, чем есть»: при появлении
нового контура с деньгами он добавляется сюда, и сумма снова проверяется.

Доля Дончиана — DONCHIAN_ENVELOPE_PCT капитала робота на бирже. Она занята,
пока live настроен (DONCHIAN_EXECUTION_MODE=live и DONCHIAN_LIVE_ENABLED) или
книги держат live-позиции. Занятость — маржа его live-позиций.
"""
from __future__ import annotations

from core.config import settings

DONCHIAN = "donchian"
MONEY_ORDER = (DONCHIAN,)
LABELS = {DONCHIAN: "Дончиан"}
SHARE_KEYS = {DONCHIAN: "DONCHIAN_ENVELOPE_PCT"}
_EPS = 1e-9


def _pct(name: str, default: float) -> float:
    try:
        return max(0.0, float(getattr(settings, name, default)))
    except (TypeError, ValueError):
        return default


def configured_shares() -> dict[str, float]:
    """Заданные доли (в процентах капитала), без учёта активности контуров."""
    return {DONCHIAN: _pct("DONCHIAN_ENVELOPE_PCT", 25.0)}


def donchian_live_configured() -> bool:
    """Владелец настроил Дончиану реальные деньги (настройка, не факт сделок)."""
    mode = str(getattr(settings, "DONCHIAN_EXECUTION_MODE", "paper") or "").lower().strip()
    timeframes = [s for s in str(getattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "") or "").split(",") if s.strip()]
    return (bool(getattr(settings, "DONCHIAN_ENABLED", True)) and mode == "live"
            and bool(getattr(settings, "DONCHIAN_LIVE_ENABLED", False)) and bool(timeframes))


def _donchian_holds() -> bool:
    """Держат ли книги Дончиана live-позиции. Неизвестно (нет БД) — держат."""
    try:
        from services import donchian_live

        return bool(donchian_live.holds_live_positions())
    except Exception:  # noqa: BLE001 — учёт капитала не должен ронять цикл
        return True


def effective_shares(db=None) -> dict[str, float]:
    """Доли с учётом того, держит ли контур деньги: не в live и без
    live-позиций — доля не занята (0)."""
    shares = configured_shares()
    released = 0.0
    detail: dict[str, str] = {}
    if not donchian_live_configured() and not _donchian_holds():
        released += shares[DONCHIAN]
        detail[DONCHIAN] = "не в live и без live-позиций — доля не занята"
        shares[DONCHIAN] = 0.0
    elif not donchian_live_configured():
        detail[DONCHIAN] = "live выключен, но live-позиции открыты — доля сохранена"
    shares["_released_pct"] = released
    shares["_detail"] = detail  # type: ignore[assignment]
    return shares


def used_usdt(contour: str, db=None, bot_id: int | None = None) -> float | None:
    """ФАКТИЧЕСКИ занятая контуром маржа. None — посчитать нечем (это не ноль)."""
    if contour == DONCHIAN:
        try:
            from services import donchian_live

            # Изолированная маржа live-позиций (номинал / плечо позиции);
            # бумага и dry_run денег не занимают.
            return donchian_live.live_margin_usdt()
        except Exception:  # noqa: BLE001
            return None
    return None


def money_plan(db=None, asking: str | None = None) -> dict:
    """Контуры с реальными деньгами и помещаются ли они в 100% капитала.

    rows — в порядке распределения: уже держащие деньги, затем настроенные.
    fits=False — новые позиции реальными деньгами контуру закрыты (причина в
    blocked); выходы и сопровождение открытых не блокируются. asking — контур,
    который собирается открыть позицию деньгами сейчас: считается, даже если
    пока не настроен и пуст."""
    configured = configured_shares()
    holds = {DONCHIAN: _donchian_holds()}
    wants = {DONCHIAN: donchian_live_configured()}
    if asking in wants:
        wants[asking] = True
    order = ([c for c in MONEY_ORDER if holds[c]]
             + [c for c in MONEY_ORDER if wants[c] and not holds[c]])
    used, rows, blocked = 0.0, [], {}
    for c in order:
        share = float(configured.get(c, 0.0) or 0.0)
        before = used
        fits = before + share <= 100.0 + _EPS
        if fits or holds[c]:
            used += share      # держащий занимает деньги, даже если не помещается
        row = {"contour": c, "label": LABELS[c], "share_pct": round(share, 4), "holds": holds[c], "fits": fits}
        if not fits:
            blocked[c] = (f"{LABELS[c]}: доля {share:g}% не помещается в 100% капитала (итого {before + share:g}%). "
                          f"Новые позиции реальными деньгами не открываются, выходы работают. "
                          f"Уменьшить {SHARE_KEYS[c]}.")
            row["reason"] = blocked[c]
        rows.append(row)
    in_money = {r["contour"] for r in rows}
    return {"rows": rows, "used_pct": round(used, 4), "reserve_pct": round(100.0 - used, 4),
            "blocked": blocked, "paper": [c for c in MONEY_ORDER if c not in in_money]}


def money_block(contour: str, db=None) -> str | None:
    """Почему контур не может открыть новую позицию реальными деньгами (None —
    может). Посчитать не удалось — не может: неизвестность не повод занимать
    деньги, которые, возможно, уже обещаны."""
    try:
        return money_plan(db, asking=contour)["blocked"].get(contour)
    except Exception as exc:  # noqa: BLE001
        return f"конверты капитала не посчитаны: {type(exc).__name__}: {exc}"[:300]
