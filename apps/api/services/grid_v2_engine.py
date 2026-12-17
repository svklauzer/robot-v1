"""Сетка v2 — бумажный движок ботов (#grid-v2-2026-12-05).

Каждый бот — одна сетка (services.grid_v2) на одном символе. Тик берёт
закрытые 1m-свечи с прошлого тика и прогоняет их той же механикой, что и
бэктест, поэтому бумага и бэктест считают одинаково.

Состояние — в таблице grid_state, строка id=2 (строка 1 — старая сетка):
  enabled  — авто-режим (сам открывает сетки на GRID_V2_SYMBOLS);
  cycles   — {bot_id: бот};
  history  — закрытые боты (последние 200).

Реальных ордеров нет.

Правки 17.12 (#grid-v2-hardening-2026-12-17)
--------------------------------------------
Капитал. Вложение бота — доля конверта сетки (CAPITAL_ENVELOPE_GRID_PCT от
капитала), поделённая на символы GRID_V2_SYMBOLS и ограниченная свободным
остатком конверта (grid_sizing.symbol_budget); GRID_V2_INVESTMENT_USDT —
только потолок на бота. Раньше каждый бот брал 50 USDT сам по себе: три бота —
150 USDT при конверте 5% от 300 = 15 USDT. Работающие боты занимают конверт
(capital_envelopes видит их как занятость сетки).

Площадка. Сетка фьючерсная, поэтому лимиты и точность — свопа
(BTC/USDT → BTC/USDT:USDT). Уровни округляются к шагу цены, объём ячейки —
вниз к лоту; ячейка меньше минимального лота или минимальной стоимости ордера
не выставляется на бирже вовсе. Если бюджет не проходит минимум, число сеток
уменьшается (ячейки шире) до 2; не проходит и при 2 — бот не открывается,
причина записывается (sizing[symbol].blocked) и видна на странице. Лимиты
недоступны — пол GRID_MIN_LEVEL_USDT на ячейку, как у старой сетки.

Тик. Свечи догружаются страницами по 300, пока бот не догонит текущую минуту
(раньше — не больше 300 за тик). Фондирование списывается на расчётах
00/08/16 UTC по чистой позиции (наблюдаемая средняя ставка символа, без неё —
FUNDING_FALLBACK_RATE_PCT). Перецентровка авто-бота — по времени свечей: бот
закрывается по закрытию свечи, на которой истёк горизонт, а не по цене
последней обработанной свечи в момент тика. Состояние пишется в БД только при
изменениях.

Живого исполнения нет и не делается: бэктест 05.12 — собственный доход сетки
около нуля, параметры не держат знак между половинами.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone

from core.config import settings
from services import grid_v2 as g

_ROW_ID = 2
_LOCK = threading.RLock()
_BAR_1M = 60_000
_PAGE = 300
_MAX_PAGES = 60          # до 300 часов догрузки за тик; дальше — следующий тик


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── сериализация состояния сетки ─────────────────────────────────────────────

def state_to_dict(st: g.GridState) -> dict:
    d = {k: v for k, v in asdict(st).items() if k not in ("spec", "cells")}
    d["spec"] = asdict(st.spec)
    d["cells"] = [asdict(c) for c in st.cells]
    return d


def state_from_dict(d: dict) -> g.GridState:
    spec = g.spec_from_dict(d["spec"])
    cells = [g.Cell(**c) for c in d["cells"]]
    fields = g.GridState.__dataclass_fields__
    rest = {k: v for k, v in d.items() if k not in ("spec", "cells") and k in fields}
    return g.GridState(spec=spec, cells=cells, **rest)


def _cfg(name: str, default):
    return getattr(settings, name, default)


def _symbols() -> list[str]:
    raw = str(_cfg("GRID_V2_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT"))
    return [s.strip() for s in raw.split(",") if s.strip()]


def _swap_symbol(symbol: str) -> str:
    from services.market_routing import _swap_symbol as swap

    return swap(symbol)


# ── размер под бюджет и площадку ─────────────────────────────────────────────

class GridBlocked(ValueError):
    """Сетка не проходит бюджет или минимумы площадки; plan — разбор с причиной."""

    def __init__(self, message: str, plan: dict):
        super().__init__(message)
        self.plan = plan


def fit(fields: dict, price: float, *, budget: float, venue: dict) -> tuple[g.GridSpec | None, dict]:
    """Сетка под бюджет и минимумы площадки.

    fields — геометрия и режим (lower, upper, grids, mode, spacing, leverage,
    стопы, комиссии); investment подменяется бюджетом. Число сеток уменьшается,
    пока ячейка не пройдёт минимум; уровни округляются к шагу цены, объём —
    вниз к лоту. Возвращает (spec | None, plan): plan.blocked — причина отказа.
    """
    base = {k: v for k, v in fields.items()
            if k in g.GridSpec.__dataclass_fields__ and k not in ("level_prices", "cell_qty")}
    requested = int(base.get("grids") or 2)
    plan = {"budget_usdt": round(float(budget), 6), "grids_requested": requested, "grids": None,
            "cell_qty": None, "smallest_cell_usdt": None, "min_step_pct": None,
            "min_cost": venue.get("min_cost"), "min_amount": venue.get("min_amount"),
            "limits_available": bool(venue.get("limits_available")), "venue_symbol": venue.get("symbol"),
            "blocked": None}
    if budget <= 0:
        plan["blocked"] = "envelope_empty"
        return None, plan
    price_q = venue.get("price_to_precision")
    qty_q = venue.get("amount_to_precision")
    min_cost = venue.get("min_cost")
    min_amount = venue.get("min_amount")
    floor_usdt = float(_cfg("GRID_MIN_LEVEL_USDT", 5.0))
    reason = None
    for n in range(max(2, requested), 1, -1):
        try:
            spec = g.GridSpec(**{**base, "grids": n, "investment": float(budget)})
            spec.validate()
        except (TypeError, ValueError) as exc:
            plan["blocked"] = f"spec:{exc}"
            return None, plan
        raw = g.levels(spec)
        lv = raw
        if callable(price_q):
            lv = [float(price_q(x)) for x in raw]
            lv = sorted(set(x for x in lv if x > 0))
        if len(lv) < 3 or len(lv) != len(raw):
            reason = f"tick_collapses_levels:{n}"
            continue
        spec.level_prices, spec.lower, spec.upper = lv, lv[0], lv[-1]
        if not spec.lower < price < spec.upper:
            reason = "price_outside_rounded_range"
            continue
        step = g.min_step_pct(spec)
        if step <= 2 * spec.maker_fee * 100.0:
            reason = f"step_below_fees:{step:.4f}%"
            continue
        qty = g.worst_qty(spec, price)
        if callable(qty_q):
            qty = float(qty_q(qty) or 0.0)
        smallest = qty * spec.lower
        if qty <= 0:
            reason = "below_venue_lot"
            continue
        if min_amount is not None and qty < float(min_amount) * (1 - 1e-9):
            reason = f"below_venue_min_amount:{qty:.8f}<{float(min_amount):.8f}"
            continue
        if min_cost is not None and smallest < float(min_cost):
            reason = f"below_venue_min_cost:{smallest:.4f}<{float(min_cost):.4f}"
            continue
        if not venue.get("limits_available") and smallest < floor_usdt:
            reason = f"below_min_level_usdt:{smallest:.4f}<{floor_usdt:.4f}:limits_unknown"
            continue
        spec.cell_qty = qty
        plan.update(grids=n, cell_qty=round(qty, 12), smallest_cell_usdt=round(smallest, 6),
                    min_step_pct=round(step, 4))
        return spec, plan
    plan["blocked"] = reason or "unfit"
    return None, plan


class GridV2Engine:
    """Синглтон: состояние в памяти, источник правды — строка БД."""

    _inst = None

    def __new__(cls, market=None):
        if cls._inst is None:
            cls._inst = super().__new__(cls)
            cls._inst._init(market)
        elif market is not None:
            cls._inst.market = market
        return cls._inst

    def _init(self, market):
        self.market = market
        self.auto = False
        self.bots: dict[str, dict] = {}
        self.history: list[dict] = []
        self.cooldown: dict[str, float] = {}
        self.sizing: dict[str, dict] = {}
        self._load()

    # ── персист ─────────────────────────────────────────────────────────────
    def _load(self):
        try:
            from core.db import SessionLocal
            from models.grid_state import GridState as Row

            db = SessionLocal()
            try:
                row = db.get(Row, _ROW_ID)
                if row is not None:
                    self.auto = bool(row.enabled)
                    self.bots = dict(row.cycles or {})
                    self.history = list(row.history or [])[-200:]
            finally:
                db.close()
        except Exception:  # noqa: BLE001 — нет БД: пустое состояние
            pass

    def _save(self):
        try:
            from core.db import SessionLocal
            from models.grid_state import GridState as Row

            db = SessionLocal()
            try:
                row = db.get(Row, _ROW_ID)
                if row is None:
                    row = Row(id=_ROW_ID)
                    db.add(row)
                row.enabled = bool(self.auto)
                row.cycles = dict(self.bots)
                row.history = list(self.history[-200:])
                row.realized_pnl = round(sum(float(b.get("summary", {}).get("equity", 0.0))
                                             - float(b["spec"]["investment"]) for b in self.history), 8)
                row.closed_count = len(self.history)
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001 — сбой записи не роняет тик
            pass

    # ── рынок ───────────────────────────────────────────────────────────────
    def _mkt(self):
        if self.market is None:
            from services.market_data import MarketDataService

            self.market = MarketDataService()
        return self.market

    def _price(self, symbol: str) -> float:
        snap = self._mkt().snapshot(symbol)
        return float(snap["last"])

    def _venue(self, symbol: str) -> dict:
        """Лимиты и точность свопа. Недоступность лимитов — не разрешение."""
        swap = _swap_symbol(symbol)
        out: dict = {"symbol": swap, "limits_available": False}
        client = getattr(self._mkt(), "client", None)
        if client is None:
            return out
        try:
            limits = client.market_limits(swap) or {}
        except Exception:  # noqa: BLE001 — метаданные не роняют сетку
            limits = {}
        if isinstance(limits, dict) and limits and limits.get("limits_available", True):
            # Минимальный объём сравним с объёмом ячейки только в монетах: OKX
            # отдаёт его в монетах (amount_unit=base), HTX у свопа — в
            # контрактах. Без единицы минимум лота ловит amount_to_precision
            # (меньше лота — 0), а минимум стоимости — min_cost.
            in_base = str(limits.get("amount_unit") or "").lower() == "base"
            out.update(limits_available=True, min_cost=limits.get("min_cost"),
                       min_amount=limits.get("min_amount") if in_base else None)

        def _q(method):
            fn = getattr(client, method, None)
            if not callable(fn):
                return None

            def call(x):
                try:
                    return float(fn(swap, x))
                except Exception:  # noqa: BLE001 — без точности считаем сырыми числами
                    return float(x)
            return call

        out["price_to_precision"] = _q("price_to_precision")
        out["amount_to_precision"] = _q("amount_to_precision")
        return out

    # ── капитал ─────────────────────────────────────────────────────────────
    def used_margin(self) -> float:
        """Занятость конверта: вложение каждого работающего бота (сетка может
        использовать его целиком — считаем по худшему случаю)."""
        return round(sum(float(b["spec"].get("investment") or 0.0)
                         for b in self.bots.values() if b.get("status") == "running"), 6)

    def holds(self) -> bool:
        return any(b.get("status") == "running" for b in self.bots.values())

    def budget(self, requested: float | None = None) -> dict:
        """Бюджет нового бота: доля конверта сетки на символ, не больше свободного
        остатка и потолка GRID_V2_INVESTMENT_USDT (или запрошенного вложения)."""
        from services import capital_envelopes as env
        from services import grid_sizing
        from services.arb_capital import available_equity

        equity = float(available_equity())
        share = float(env.configured_shares().get(env.GRID, 0.0))
        envelope = equity * share / 100.0
        used = env.used_usdt(env.GRID)
        used = self.used_margin() if used is None else float(used)
        per_symbol = grid_sizing.symbol_budget(envelope, _symbols(), used)
        cap = float(requested if requested is not None else _cfg("GRID_V2_INVESTMENT_USDT", 50.0))
        return {"equity": round(equity, 6), "share_pct": share, "envelope_usdt": round(envelope, 6),
                "used_usdt": round(used, 6), "per_symbol_usdt": round(per_symbol, 6),
                "cap_usdt": round(cap, 6), "budget_usdt": round(max(0.0, min(per_symbol, cap)), 6)}

    # ── боты ────────────────────────────────────────────────────────────────
    def _auto_fields(self, symbol: str, price: float, *, mode: str, leverage: float) -> dict:
        from services import candle_store

        hist = candle_store.get(symbol, tf="5m", days=7.0, market=self._mkt())
        spec = g.auto_spec(hist, price=price, mode=mode, investment=1.0, leverage=leverage,
                           maker_fee=float(_cfg("FUTURES_MAKER_FEE", 0.0002)),
                           taker_fee=float(_cfg("FUTURES_TAKER_FEE", 0.0005)))
        if spec is None:
            raise ValueError("мало истории для авто-параметров")
        return asdict(spec)

    def _plan(self, symbol: str, fields: dict, price: float, investment: float | None) -> tuple:
        money = self.budget(investment)
        spec, plan = fit(fields, price, budget=money["budget_usdt"], venue=self._venue(symbol))
        plan = {**plan, "budget": money, "symbol": symbol, "at": _now_iso()}
        self.sizing[symbol] = plan
        return spec, plan

    def preview(self, symbol: str, *, mode: str = "neutral", leverage: float | None = None,
                investment: float | None = None) -> dict:
        """Авто-параметры по прошлым 7 суткам 5m-свечей и текущей цене — уже под
        бюджет конверта и минимумы площадки."""
        lev = float(leverage if leverage is not None else _cfg("GRID_V2_LEVERAGE", 1.0))
        price = self._price(symbol)
        fields = self._auto_fields(symbol, price, mode=mode, leverage=lev)
        spec, plan = self._plan(symbol, fields, price, investment)
        if spec is None:
            return {"symbol": symbol, "price": price, "spec": None, "levels": [], "sizing": plan}
        return {"symbol": symbol, "price": price, "spec": g.spec_dict(spec),
                "levels": [round(x, 8) for x in g.levels(spec)], "sizing": plan}

    def create(self, symbol: str, *, spec: dict | None = None, mode: str = "neutral",
               leverage: float | None = None, investment: float | None = None,
               auto: bool = False) -> dict:
        with _LOCK:
            if any(b["symbol"] == symbol and b["status"] == "running" for b in self.bots.values()):
                raise ValueError(f"на {symbol} уже работает сетка")
            price = self._price(symbol)
            if spec is None:
                lev = float(leverage if leverage is not None else _cfg("GRID_V2_LEVERAGE", 1.0))
                fields = self._auto_fields(symbol, price, mode=mode, leverage=lev)
            else:
                fields = {k: spec[k] for k in g.GridSpec.__dataclass_fields__ if k in spec}
                if investment is None and spec.get("investment") is not None:
                    investment = float(spec["investment"])
            lower, upper = float(fields.get("lower") or 0), float(fields.get("upper") or 0)
            if not lower < price < upper:
                raise ValueError(f"цена {price} вне диапазона {lower}–{upper}")
            gs, plan = self._plan(symbol, fields, price, investment)
            if gs is None:
                raise GridBlocked(f"сетка {symbol} не открыта: {plan['blocked']} "
                                  f"(бюджет {plan['budget_usdt']} USDT)", plan)
            st = g.start(gs, price)
            bot_id = uuid.uuid4().hex[:10]
            now_ms = int(time.time() * 1000)
            self.bots[bot_id] = {
                "id": bot_id, "symbol": symbol, "auto": bool(auto), "status": "running",
                "created_at": _now_iso(), "created_ms": now_ms,
                "last_ts": now_ms // _BAR_1M * _BAR_1M,      # свеча старта уже идёт — с неё
                "spec": g.spec_dict(gs), "state": state_to_dict(st), "summary": st.summary(price),
                "sizing": plan,
            }
            self._save()
            return self.bots[bot_id]

    def stop(self, bot_id: str, reason: str = "manual") -> dict:
        with _LOCK:
            bot = self.bots.get(bot_id)
            if bot is None or bot["status"] != "running":
                raise ValueError("бот не найден или уже остановлен")
            st = state_from_dict(bot["state"])
            price = self._price(bot["symbol"])
            g._close_all(st, price, reason)
            return self._finish(bot, st, price)

    def _finish(self, bot: dict, st: g.GridState, price: float, *, save: bool = True) -> dict:
        bot.update(status="stopped", stopped_at=_now_iso(), state=state_to_dict(st),
                   summary=st.summary(st.stop_price or price))
        self.history.append({k: bot[k] for k in ("id", "symbol", "auto", "created_at", "stopped_at",
                                                  "spec", "summary")})
        self.bots.pop(bot["id"], None)
        self.cooldown[bot["symbol"]] = time.time() + float(_cfg("GRID_V2_COOLDOWN_HOURS", 4.0)) * 3600
        if save:
            self._save()
        return bot

    def set_auto(self, enabled: bool) -> dict:
        with _LOCK:
            self.auto = bool(enabled)
            self._save()
            return {"auto": self.auto}

    # ── тик ─────────────────────────────────────────────────────────────────
    def has_work(self) -> bool:
        return self.auto or any(b["status"] == "running" for b in self.bots.values())

    def _funding_rate(self, symbol: str) -> float:
        from services import funding_cost

        venue = None
        try:
            from services.exchange_factory import resolve_exchange_name

            venue = resolve_exchange_name()
        except Exception:  # noqa: BLE001
            pass
        rate = funding_cost.observed_rate_pct(_swap_symbol(symbol), venue)
        if rate is None:
            rate = funding_cost.observed_rate_pct(symbol, venue)
        return float(rate if rate is not None else _cfg("FUNDING_FALLBACK_RATE_PCT", 0.01))

    def _advance(self, bot: dict, st: g.GridState, now_ms: int, out: dict) -> tuple[str | None, int, int]:
        """Догнать бота до текущей минуты на копии курсора.

        Возвращает (причина остановки или None, новый last_ts, свечей). Курсор и
        состояние бота меняет вызывающий — вместе и только после успеха: сбой
        посреди догрузки не должен сдвинуть курсор без состояния."""
        restart_ms = float(_cfg("GRID_V2_RESTART_HOURS", 48.0)) * 3_600_000
        created = int(bot["created_ms"])
        horizon = created + restart_ms if bot.get("auto") and restart_ms > 0 else None
        cursor, done, rate = int(bot["last_ts"]), 0, None
        for _page in range(_MAX_PAGES):
            if cursor + _BAR_1M > now_ms:
                break
            candles = self._mkt().ohlcv_since(bot["symbol"], "1m", cursor, _PAGE) or []
            closed = sorted((c for c in candles if int(c[0]) >= cursor and int(c[0]) + _BAR_1M <= now_ms),
                            key=lambda c: int(c[0]))
            if not closed:
                break
            if int(closed[0][0]) > cursor:
                out["gaps"].append({"id": bot["id"], "from": cursor, "to": int(closed[0][0]),
                                    "minutes": (int(closed[0][0]) - cursor) // _BAR_1M})
            for cd in closed:
                ts = int(cd[0])
                if ts < cursor:
                    continue
                # расчёт фондирования на открытии свечи 00/08/16 UTC — по позиции,
                # которую бот держал в этот момент (до создания бота — не платит)
                n_settle = g.settlements_between(cursor - 1, ts) if ts >= created else 0
                if n_settle:
                    rate = self._funding_rate(bot["symbol"]) if rate is None else rate
                    for _ in range(n_settle):
                        g.settle_funding(st, float(cd[1]), rate)
                g.run_bar(st, float(cd[1]), float(cd[2]), float(cd[3]), float(cd[4]))
                cursor, done = ts + _BAR_1M, done + 1
                if st.stopped:
                    return st.stopped, cursor, done
                # перецентровка — по времени свечей, на закрытии свечи горизонта
                if horizon is not None and ts + _BAR_1M >= horizon:
                    g._close_all(st, float(cd[4]), "horizon")
                    return "horizon", cursor, done
            if len(candles) < _PAGE:
                break
        return None, cursor, done

    def tick(self) -> dict:
        out = {"advanced": 0, "stopped": [], "opened": [], "errors": [], "gaps": [], "blocked": []}
        dirty = False
        with _LOCK:
            now_ms = int(time.time() * 1000)
            for bot in list(self.bots.values()):
                if bot["status"] != "running":
                    continue
                try:
                    st = state_from_dict(bot["state"])
                    reason, cursor, done = self._advance(bot, st, now_ms, out)
                    out["advanced"] += done
                    price = st.last_price
                    bot["last_ts"] = cursor
                    if reason is not None:
                        self._finish(bot, st, price, save=False)
                        if reason == "horizon":
                            self.cooldown.pop(bot["symbol"], None)   # горизонт — не стоп, без паузы
                        out["stopped"].append({"id": bot["id"], "reason": reason})
                        dirty = True
                        continue
                    if done:
                        bot["state"], bot["summary"] = state_to_dict(st), st.summary(price)
                        dirty = True
                except Exception as exc:  # noqa: BLE001 — курсор и состояние не тронуты
                    out["errors"].append({"id": bot["id"], "error": str(exc)[:200]})
            if self.auto:
                running = {b["symbol"] for b in self.bots.values() if b["status"] == "running"}
                for sym in _symbols():
                    if sym in running or self.cooldown.get(sym, 0) > time.time():
                        continue
                    try:
                        bot = self.create(sym, mode=str(_cfg("GRID_V2_MODE", "neutral")), auto=True)
                        out["opened"].append({"id": bot["id"], "symbol": sym})
                        dirty = True
                    except GridBlocked as exc:
                        # не проходит бюджет/минимум — пауза GRID_V2_COOLDOWN_HOURS
                        self.cooldown[sym] = time.time() + float(_cfg("GRID_V2_COOLDOWN_HOURS", 4.0)) * 3600
                        out["blocked"].append({"symbol": sym, "reason": exc.plan.get("blocked")})
                    except Exception as exc:  # noqa: BLE001
                        # прочий сбой (нет данных, сеть) — повтор через 10 минут,
                        # а не на каждом тике раз в 20 секунд
                        self.cooldown[sym] = time.time() + 600.0
                        out["errors"].append({"symbol": sym, "error": str(exc)[:200]})
            if dirty:
                self._save()
        out["saved"] = dirty
        return out

    # ── снимок для API/страницы ─────────────────────────────────────────────
    def snapshot(self) -> dict:
        with _LOCK:
            bots = []
            for b in self.bots.values():
                st = b["state"]
                cells = st.get("cells") or []
                bots.append({**{k: b[k] for k in ("id", "symbol", "auto", "status", "created_at",
                                                  "spec", "summary")},
                             "sizing": b.get("sizing"),
                             "levels": [round(x, 8) for x in g.levels(g.spec_from_dict(b["spec"]))],
                             "cells_holding": sum(1 for c in cells if c.get("holding")),
                             "cells_total": len(cells)})
            hist = list(reversed(self.history[-50:]))
            pnl = [float(h["summary"].get("equity", 0)) - float(h["spec"]["investment"]) for h in self.history]
            try:
                money = self.budget()
            except Exception as exc:  # noqa: BLE001 — учёт капитала не роняет страницу
                money = {"error": str(exc)[:200]}
            return {
                "auto": self.auto, "symbols": _symbols(),
                "defaults": {"mode": _cfg("GRID_V2_MODE", "neutral"),
                             "leverage": _cfg("GRID_V2_LEVERAGE", 1.0),
                             "investment": money.get("budget_usdt", _cfg("GRID_V2_INVESTMENT_USDT", 50.0)),
                             "investment_cap": _cfg("GRID_V2_INVESTMENT_USDT", 50.0),
                             "restart_hours": _cfg("GRID_V2_RESTART_HOURS", 48.0),
                             "cooldown_hours": _cfg("GRID_V2_COOLDOWN_HOURS", 4.0)},
                "budget": money,
                "sizing": dict(self.sizing),
                "bots": bots, "history": hist,
                "totals": {"closed": len(self.history), "realized_usdt": round(sum(pnl), 4),
                           "wins": sum(1 for x in pnl if x > 0),
                           "funding_usdt": round(sum(float(h["summary"].get("funding") or 0.0)
                                                     for h in self.history), 6),
                           "open_unrealized_usdt": round(sum(float(b["summary"].get("equity", 0))
                                                             - float(b["spec"]["investment"])
                                                             for b in self.bots.values()), 4)},
            }


def current() -> GridV2Engine | None:
    """Движок, если он уже создан в процессе (без побочного создания)."""
    return GridV2Engine._inst
