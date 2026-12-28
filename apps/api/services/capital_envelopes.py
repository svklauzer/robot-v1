"""Конверты капитала: у каждого контура своя доля эквити, сумма ≤ 100%.

Что было (#capital-envelopes-2026-08-21)
---------------------------------------
Три контура претендовали на один и тот же депозит НЕЗАВИСИМО, ничего друг о
друге не зная:

    направленные   equity × 70%                        = 665
    funding arb    2 хеджа × (equity × 10.5%) × 2 ноги ≈ 400
    grid           equity × 5%                         = 47.5
                                                  итого ≈ 1112 при капитале 950

Связи между ними не существовало: `exposure_guard.used_margin()` перебирает
только `Signal` (направленные сделки) и не видит ни `FundingArbPosition`, ни
циклы сетки. В бумаге безвредно — `effective_equity_usdt()` возвращает
константу и не сжимается. В live отказ по марже получил бы не «лишний» контур,
а тот, кто открылся последним, то есть случайный.

Как теперь
----------
Доля задаётся явно на контур, а размеры позиций ВЫВОДЯТСЯ из доли, а не
подбираются отдельно. Инвариант «сумма ≤ 100%» становится структурным: его
нельзя нарушить, подкрутив один параметр, потому что второго параметра нет.

Освобождение долей
------------------
Выключенный контур отдаёт свою долю направленным — но ТОЛЬКО если он ничего не
держит. Разница принципиальная: «выключён» и «уже пуст» — разные состояния.
У сетки они расходятся штатно: при `GRID_KILL_SWITCH_ENABLED=true` новые
корзины не открываются, а существующие продолжают обслуживаться (TP/стоп),
чтобы маржа не заперлась в брошенных. Отдать её долю в этот момент — значит
дважды пообещать одни и те же деньги.

Без доступа к БД считаем контур «держащим» (консервативно): лучше недодать
направленным, чем пообещать больше, чем есть.

Дончиан (#donchian-live-2026-12-10)
-----------------------------------
Четвёртый контур — дневной Дончиан с реальными деньгами
(services/donchian_live.py). Его доля DONCHIAN_ENVELOPE_PCT занята, пока live
настроен (DONCHIAN_EXECUTION_MODE=live и DONCHIAN_LIVE_ENABLED) или книги
держат live-позиции. На бумаге и в dry_run денег он не занимает, и доля
отдаётся направленным — внутридневная бумага не меняется, пока Дончиан не в
live. Занятость — маржа его live-позиций (изолированная маржа на бирже).

Деньги и бумага (#money-envelopes-2026-12-28)
---------------------------------------------
Решение владельца 28.12: в сумму 100% входят только контуры, которые держат
или могут держать реальные деньги, — Дончиан в live (настроен или держит
live-позиции), направленные при глобальном live (LIVE_EXECUTION_MODE=live и
ENABLE_LIVE_ORDERS), арбитраж с открытыми live-хеджами или при открытии
live-хеджа. У сетки (v1 и v2) живого исполнения нет — это бумага. Доли бумажных
контуров остаются для их расчёта размера и в 100% не входят: Дончиан может
держать 100%, пока остальные контуры на бумаге.

Порядок (money_plan): сначала контуры, которые уже держат деньги (их не снять),
затем настроенные — Дончиан, направленные, арбитраж. Контур, чья доля не
помещается в остаток до 100%, не открывает новых позиций реальными деньгами:
направленные получают отказ до ордера (execution_engine), у Дончиана — блокер
live (новые входы идут в dry_run), у арбитража — ошибка открытия live-хеджа.
Выходы и сопровождение открытых позиций не блокируются никогда. Причина видна
в /live/preflight, /donchian/live и на странице Health.
"""
from __future__ import annotations

from core.config import settings

DIRECTIONAL = "directional"
ARB = "arb"
GRID = "grid"
DONCHIAN = "donchian"


def _pct(name: str, default: float) -> float:
    try:
        return max(0.0, float(getattr(settings, name, default)))
    except (TypeError, ValueError):
        return default


def configured_shares() -> dict[str, float]:
    """Заданные доли (в процентах эквити), без учёта активности контуров."""
    return {
        DIRECTIONAL: _pct("CAPITAL_ENVELOPE_DIRECTIONAL_PCT", 70.0),
        ARB: _pct("CAPITAL_ENVELOPE_ARB_PCT", 20.0),
        GRID: _pct("CAPITAL_ENVELOPE_GRID_PCT", 5.0),
        DONCHIAN: _pct("DONCHIAN_ENVELOPE_PCT", 25.0),
    }


def arb_enabled() -> bool:
    return bool(getattr(settings, "ENABLE_FUNDING_ARB", False))


def grid_enabled() -> bool:
    """Сетка может открывать НОВЫЕ корзины.

    Три независимых способа её погасить, и путать их нельзя:
      * `GRID_ENABLED` — конфиг;
      * `GRID_KILL_SWITCH_ENABLED` — стоп-кран: новые не открываем, старые
        доводим до конца;
      * рантайм-тумблер в сторе (кнопки Grid enable/disable на фронте) —
        здесь не проверяется, он живёт в grid_state и меняется на лету.
    """
    if not bool(getattr(settings, "GRID_ENABLED", False)):
        return False
    return not bool(getattr(settings, "GRID_KILL_SWITCH_ENABLED", False))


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


def _arb_holds(db) -> bool:
    if db is None:
        return True  # неизвестно → считаем занятым
    try:
        from models.funding_arbitrage import FundingArbPosition

        return db.query(FundingArbPosition).filter(
            FundingArbPosition.status == "open"
        ).count() > 0
    except Exception:  # noqa: BLE001 — учёт капитала не должен ронять цикл
        return True


def _grid_v2_row():
    """Строка состояния сетки v2 (grid_state id=2), когда движка нет в процессе."""
    from core.db import SessionLocal
    from models.grid_state import GridState as Row

    db = SessionLocal()
    try:
        row = db.get(Row, 2)
        if row is None:
            return False, {}
        return bool(row.enabled), dict(row.cycles or {})
    finally:
        db.close()


def _grid_v2_busy() -> bool:
    """Сетка v2 занимает конверт (#grid-v2-hardening-2026-12-17): есть работающие
    боты или включён авто-режим — он откроет их сам на следующем тике, и отдать
    долю направленным значило бы дважды пообещать одни деньги. Неизвестно —
    занимает."""
    enabled = bool(getattr(settings, "GRID_V2_ENABLED", True))
    try:
        from services import grid_v2_engine

        eng = grid_v2_engine.current()
        if eng is not None:
            return eng.holds() or (enabled and bool(eng.auto))
        auto, bots = _grid_v2_row()
        running = any(isinstance(b, dict) and b.get("status") == "running" for b in bots.values())
        return running or (enabled and auto)
    except Exception:  # noqa: BLE001
        return True


def _grid_v2_used() -> float | None:
    """Маржа ботов сетки v2: вложение каждого работающего (худший случай)."""
    try:
        from services import grid_v2_engine

        eng = grid_v2_engine.current()
        if eng is not None:
            return float(eng.used_margin())
        _auto, bots = _grid_v2_row()
        return round(sum(float((b.get("spec") or {}).get("investment") or 0.0) for b in bots.values()
                         if isinstance(b, dict) and b.get("status") == "running"), 6)
    except Exception:  # noqa: BLE001
        return None


def _grid_holds() -> bool:
    try:
        from services.grid_store import GridStore

        # Стор читает состояние из файла, синглтона у него нет — движок тоже
        # создаёт его на месте (`GridEngine.__init__`).
        if getattr(GridStore(), "cycles", None):
            return True
    except Exception:  # noqa: BLE001
        return True
    return _grid_v2_busy()


def effective_shares(db=None) -> dict[str, float]:
    """Доли с учётом того, кто выключен И ничего не держит.

    Освободившееся уходит направленным: это единственный контур, который умеет
    занять деньги немедленно и по качеству сетапа, а не по расписанию.
    """
    shares = configured_shares()
    released = 0.0
    detail: dict[str, str] = {}

    if not arb_enabled() and not _arb_holds(db):
        released += shares[ARB]
        detail[ARB] = "выключен и пуст — доля передана направленным"
        shares[ARB] = 0.0
    elif not arb_enabled():
        detail[ARB] = "выключен, но держит позиции — доля сохранена"

    if not grid_enabled() and not _grid_holds():
        released += shares[GRID]
        detail[GRID] = "выключен и пуст — доля передана направленным"
        shares[GRID] = 0.0
    elif not grid_enabled():
        detail[GRID] = "стоп-кран, но корзины живы — доля сохранена"

    if not donchian_live_configured() and not _donchian_holds():
        released += shares[DONCHIAN]
        detail[DONCHIAN] = "не в live и без live-позиций — доля передана направленным"
        shares[DONCHIAN] = 0.0
    elif not donchian_live_configured():
        detail[DONCHIAN] = "live выключен, но live-позиции открыты — доля сохранена"

    shares[DIRECTIONAL] += released
    shares["_released_pct"] = released
    shares["_detail"] = detail  # type: ignore[assignment]
    return shares


# ── деньги: сумма ≤ 100% у контуров с реальными деньгами (#money-envelopes-2026-12-28) ──
MONEY_ORDER = (DONCHIAN, DIRECTIONAL, ARB)
LABELS = {DONCHIAN: "Дончиан", DIRECTIONAL: "направленные", ARB: "арбитраж", GRID: "сетка"}
SHARE_KEYS = {DONCHIAN: "DONCHIAN_ENVELOPE_PCT", DIRECTIONAL: "CAPITAL_ENVELOPE_DIRECTIONAL_PCT",
              ARB: "CAPITAL_ENVELOPE_ARB_PCT", GRID: "CAPITAL_ENVELOPE_GRID_PCT"}
_EPS = 1e-9


def directional_live() -> bool:
    """Ордера направленных реально уходят на биржу: глобальный режим исполнения
    live (LIVE_EXECUTION_MODE=live и ENABLE_LIVE_ORDERS). Дончиан передаёт свой
    режим явно и от глобального не зависит."""
    try:
        from services.live_executor import LiveExecutor

        return bool(LiveExecutor.is_live())
    except Exception:  # noqa: BLE001
        return False


def _directional_holds_money(db) -> bool:
    """Направленные держат реальные деньги: глобальный live и занятая маржа
    сделок. Неизвестно — держат."""
    if not directional_live():
        return False
    used = used_usdt(DIRECTIONAL, db=db)
    return used is None or used > 0


def _arb_holds_money(db) -> bool:
    """Открытые live-хеджи арбитража (бумажные денег не занимают). Неизвестно — держат."""
    if db is None:
        return True
    try:
        from models.funding_arbitrage import FundingArbPosition

        return db.query(FundingArbPosition).filter(
            FundingArbPosition.status == "open", FundingArbPosition.mode == "live"
        ).count() > 0
    except Exception:  # noqa: BLE001
        return True


def _money_plan(db, asking: str | None) -> dict:
    shares = effective_shares(db)
    holds = {DONCHIAN: _donchian_holds(), DIRECTIONAL: _directional_holds_money(db),
             ARB: _arb_holds_money(db)}
    wants = {DONCHIAN: donchian_live_configured(), DIRECTIONAL: directional_live(), ARB: False}
    if asking in wants:
        wants[asking] = True
    order = ([c for c in MONEY_ORDER if holds[c]]
             + [c for c in MONEY_ORDER if wants[c] and not holds[c]])
    released = float(shares.get("_released_pct", 0.0) or 0.0)
    used, rows, blocked = 0.0, [], {}
    for c in order:
        share = float(shares.get(c, 0.0) or 0.0)
        before = used
        fits = before + share <= 100.0 + _EPS
        if fits or holds[c]:
            used += share      # держащий занимает деньги, даже если не помещается
        row = {"contour": c, "label": LABELS[c], "share_pct": round(share, 4), "holds": holds[c],
               "fits": fits}
        if not fits:
            taken = ", ".join(f"{r['label']} {r['share_pct']:g}%" for r in rows if r["fits"] or r["holds"])
            extra = (f" ({share - released:g}% своих + {released:g}% выключенных контуров)"
                     if c == DIRECTIONAL and released > 0 else "")
            blocked[c] = (f"{LABELS[c]}: доля {share:g}%{extra} не помещается в 100% капитала — "
                          f"в деньгах уже {taken or 'ничего'}, итого {before + share:g}%. Новые позиции "
                          f"реальными деньгами не открываются, выходы работают. Уменьшить {SHARE_KEYS[c]} "
                          f"или долю контуров, которые уже в деньгах.")
            row["reason"] = blocked[c]
        rows.append(row)
    in_money = {r["contour"] for r in rows}
    return {"rows": rows, "used_pct": round(used, 4), "reserve_pct": round(100.0 - used, 4),
            "blocked": blocked,
            "paper": [c for c in (DIRECTIONAL, ARB, GRID, DONCHIAN) if c not in in_money]}


def money_plan(db=None, asking: str | None = None) -> dict:
    """Контуры с реальными деньгами и помещаются ли они в 100% капитала.

    rows — в порядке распределения: уже держащие деньги, затем настроенные
    (Дончиан → направленные → арбитраж); share_pct — действующая доля (у
    направленных — с переданными долями выключенных контуров: их они тоже могут
    занять). fits=False — новые позиции реальными деньгами этому контуру
    закрыты (причина в blocked). asking — контур, который собирается открыть
    позицию деньгами сейчас: считается, даже если пока не настроен и пуст.
    Без сессии БД открывается своя; ошибка чтения — «держит» (консервативно)."""
    if db is not None:
        return _money_plan(db, asking)
    try:
        from core.db import SessionLocal

        own = SessionLocal()
    except Exception:  # noqa: BLE001
        return _money_plan(None, asking)
    try:
        return _money_plan(own, asking)
    finally:
        own.close()


def money_block(contour: str, db=None) -> str | None:
    """Почему контур не может открыть новую позицию реальными деньгами (None —
    может). Посчитать не удалось — не может: неизвестность не повод занимать
    деньги, которые, возможно, уже обещаны."""
    try:
        return money_plan(db, asking=contour)["blocked"].get(contour)
    except Exception as exc:  # noqa: BLE001
        return f"конверты капитала не посчитаны: {type(exc).__name__}: {exc}"[:300]


def used_usdt(contour: str, db=None, bot_id: int | None = None) -> float | None:
    """ФАКТИЧЕСКИ занятая контуром маржа. None — посчитать нечем.

    (#unified-margin-2026-08-21) Конверты ограничивали ОБЕЩАНИЯ, но факт
    сводить было негде: `exposure_guard.used_margin()` перебирает только
    `Signal`, поэтому хеджи арбитража и корзины сетки были невидимы — ровно
    поэтому три контура и разъехались на ~117% депозита.

    Возвращаем None, а не 0.0, когда источник недоступен: ноль означал бы
    «свободно», и полоса загрузки соврала бы в безопасную сторону.
    """
    if contour == DIRECTIONAL:
        if db is None:
            return None
        try:
            from models.bot import Bot
            from services.exposure_guard import ExposureGuard

            if bot_id is None:
                bot = db.query(Bot).first()
                if bot is None:
                    return None
                bot_id = bot.id
            return round(float(ExposureGuard().used_margin(db, bot_id) or 0.0), 6)
        except Exception:  # noqa: BLE001
            return None

    if contour == ARB:
        if db is None:
            return None
        try:
            from models.funding_arbitrage import FundingArbPosition

            rows = db.query(FundingArbPosition).filter(
                FundingArbPosition.status == "open"
            ).all()
            # Хедж занимает ~2 нотионала: спотовая нога фондируется целиком
            # (плеча на ней нет) плюс маржа свопа. Та же двойка, что в
            # arb_leg_notional — иначе учёт и сайзинг разошлись бы.
            return round(sum(float(r.notional_usdt or 0.0) * 2.0 for r in rows), 6)
        except Exception:  # noqa: BLE001
            return None

    if contour == GRID:
        try:
            from services.grid_store import GridStore

            # Считает маржу ИСПОЛНЕННЫХ уровней активных циклов — незалитые
            # уровни капитал ещё не занимают.
            v1 = float(GridStore().grid_used_margin() or 0.0)
        except Exception:  # noqa: BLE001
            return None
        # (#grid-v2-hardening-2026-12-17) боты сетки v2 — тот же контур
        v2 = _grid_v2_used()
        return None if v2 is None else round(v1 + v2, 6)

    if contour == DONCHIAN:
        try:
            from services import donchian_live

            # Изолированная маржа live-позиций (номинал / плечо позиции);
            # бумага и dry_run денег не занимают.
            return donchian_live.live_margin_usdt()
        except Exception:  # noqa: BLE001
            return None

    return None


def envelope_pct(contour: str, db=None) -> float:
    return float(effective_shares(db).get(contour, 0.0))


def envelope_usdt(contour: str, equity: float | None = None, db=None) -> float:
    """Сколько КАПИТАЛА отведено контуру."""
    if equity is None:
        from services.arb_capital import available_equity

        equity = available_equity()
    return round(float(equity) * envelope_pct(contour, db) / 100.0, 6)


def arb_leg_notional(equity: float | None = None, db=None) -> float:
    """Нотионал ОДНОЙ ноги внутрибиржевого хеджа — из конверта, а не отдельной долей.

    Хедж занимает примерно ДВА нотионала: спотовая нога фондируется целиком,
    плеча на ней нет. При лимите `FUNDING_ARB_MAX_OPEN_HEDGES` одновременных
    хеджей конверт делится так:

        нотионал ноги = конверт / (хеджей × 2)

    Раньше нотионал задавался своей долей (10.5%) независимо от конверта, и два
    хеджа съедали ~42% эквити при «выделенных» 20%. Теперь превысить конверт
    нельзя: второго числа, которое можно рассинхронизировать, просто нет.
    """
    hedges = max(1, int(getattr(settings, "FUNDING_ARB_MAX_OPEN_HEDGES", 2)))
    capital_per_notional = 2.0  # спот + своп
    envelope = envelope_usdt(ARB, equity=equity, db=db)
    return round(envelope / (hedges * capital_per_notional), 2)


# ── из чего складывается размер сделки (#no-static-position-size-2026-09-20) ──
def trade_size_breakdown(equity: float, leverage: float,
                         stop_pct: float = 1.5) -> dict:
    """Четыре потолка и минимум из них — то, чем ограничен размер позиции.

    Зачем отдельной функцией: владелец раз за разом упирался в вопрос «почему
    позиция такого размера», а ответ был размазан по сайзингу, конфигу и
    предохранителю в исполнителе. Пока статикой стояли 250 USDT, ответом чаще
    всего был именно кэп — и это не было видно нигде.

    `stop_pct` — типовая дистанция до стопа: риск-потолок без неё не посчитать,
    она своя у каждой сделки, и число здесь ориентировочное.
    """
    from core.config import settings

    equity = max(0.0, float(equity or 0.0))
    leverage = max(1.0, float(leverage or 1.0))
    stop = max(0.01, float(stop_pct or 1.5))

    by_risk = equity * float(getattr(settings, "RISK_PER_TRADE_PCT", 0.5)) / 100.0 / (stop / 100.0)
    by_margin = equity * float(getattr(settings, "MAX_POSITION_MARGIN_PCT", 0.13)) * leverage
    by_balance = equity * leverage
    by_cap = float(settings.max_order_notional(equity, leverage) or 0.0)

    # (#latin-keys-in-json-2026-09-20) Ключи — латиницей, подпись отдельным
    # полем. Русский текст в КЛЮЧАХ словаря разваливается у любого клиента,
    # который читает поток не в UTF-8, и первым же таким клиентом оказалась
    # консоль владельца: значения печатались, а ключи приходили мусором.
    limits = [
        {"key": "risk", "label": "риск на сделку", "usdt": round(by_risk, 2)},
        {"key": "margin", "label": "маржа на позицию", "usdt": round(by_margin, 2)},
        {"key": "balance", "label": "свободный капитал", "usdt": round(by_balance, 2)},
        {"key": "order_cap", "label": "потолок ордера",
         "usdt": round(by_cap, 2) if by_cap > 0 else None},
    ]
    active = [row for row in limits if row["usdt"] is not None and row["usdt"] > 0]
    tightest = min(active, key=lambda row: row["usdt"]) if active else None
    for row in limits:
        row["binding"] = bool(tightest and row["key"] == tightest["key"])
    return {
        "usdt": round(tightest["usdt"], 2) if tightest else 0.0,
        "binding": tightest["key"] if tightest else None,
        "binding_label": tightest["label"] if tightest else None,
        "limits": limits,
        "stop_pct_assumed": stop,
        # Доля экспозиции, которой окажется одна сделка: владелец меряет плечо
        # именно так («при 300 и 5× управляю 1500»).
        "share_of_exposure_pct": (round(tightest["usdt"] / (equity * leverage) * 100, 2)
                                  if tightest and equity > 0 else None),
    }
