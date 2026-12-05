"""Сетка v2 — бумажный движок ботов (#grid-v2-2026-12-05).

Каждый бот — одна сетка (services.grid_v2) на одном символе. Тик берёт
закрытые 1m-свечи с прошлого тика и прогоняет их той же механикой, что и
бэктест, поэтому бумага и бэктест считают одинаково.

Состояние — в таблице grid_state, строка id=2 (строка 1 — старая сетка):
  enabled  — авто-режим (сам открывает сетки на GRID_V2_SYMBOLS);
  cycles   — {bot_id: бот};
  history  — закрытые боты (последние 200).

Капитал: каждому боту GRID_V2_INVESTMENT_USDT маржи. Реальных ордеров нет.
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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── сериализация состояния сетки ─────────────────────────────────────────────

def state_to_dict(st: g.GridState) -> dict:
    d = {k: v for k, v in asdict(st).items() if k not in ("spec", "cells")}
    d["spec"] = asdict(st.spec)
    d["cells"] = [asdict(c) for c in st.cells]
    return d


def state_from_dict(d: dict) -> g.GridState:
    spec = g.GridSpec(**d["spec"])
    cells = [g.Cell(**c) for c in d["cells"]]
    rest = {k: v for k, v in d.items() if k not in ("spec", "cells")}
    return g.GridState(spec=spec, cells=cells, **rest)


def _cfg(name: str, default):
    return getattr(settings, name, default)


def _symbols() -> list[str]:
    raw = str(_cfg("GRID_V2_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT"))
    return [s.strip() for s in raw.split(",") if s.strip()]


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

    # ── боты ────────────────────────────────────────────────────────────────
    def preview(self, symbol: str, *, mode: str = "neutral", leverage: float | None = None,
                investment: float | None = None) -> dict:
        """Авто-параметры по прошлым 7 суткам 5m-свечей и текущей цене."""
        from services import candle_store

        lev = float(leverage if leverage is not None else _cfg("GRID_V2_LEVERAGE", 1.0))
        inv = float(investment if investment is not None else _cfg("GRID_V2_INVESTMENT_USDT", 50.0))
        hist = candle_store.get(symbol, tf="5m", days=7.0, market=self._mkt())
        price = self._price(symbol)
        spec = g.auto_spec(hist, price=price, mode=mode, investment=inv, leverage=lev,
                           maker_fee=float(_cfg("FUTURES_MAKER_FEE", 0.0002)),
                           taker_fee=float(_cfg("FUTURES_TAKER_FEE", 0.0005)))
        if spec is None:
            raise ValueError("мало истории для авто-параметров")
        return {"symbol": symbol, "price": price, "spec": g.spec_dict(spec),
                "levels": [round(x, 8) for x in g.levels(spec)]}

    def create(self, symbol: str, *, spec: dict | None = None, mode: str = "neutral",
               leverage: float | None = None, investment: float | None = None,
               auto: bool = False) -> dict:
        with _LOCK:
            if any(b["symbol"] == symbol and b["status"] == "running" for b in self.bots.values()):
                raise ValueError(f"на {symbol} уже работает сетка")
            if spec is None:
                spec = self.preview(symbol, mode=mode, leverage=leverage, investment=investment)["spec"]
            fields = {k: spec[k] for k in g.GridSpec.__dataclass_fields__ if k in spec}
            gs = g.GridSpec(**fields)
            price = self._price(symbol)
            if not gs.lower < price < gs.upper:
                raise ValueError(f"цена {price} вне диапазона {gs.lower}–{gs.upper}")
            st = g.start(gs, price)
            bot_id = uuid.uuid4().hex[:10]
            now_ms = int(time.time() * 1000)
            self.bots[bot_id] = {
                "id": bot_id, "symbol": symbol, "auto": bool(auto), "status": "running",
                "created_at": _now_iso(), "created_ms": now_ms,
                "last_ts": now_ms // _BAR_1M * _BAR_1M,      # свеча старта уже идёт — с неё
                "spec": g.spec_dict(gs), "state": state_to_dict(st), "summary": st.summary(price),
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

    def _finish(self, bot: dict, st: g.GridState, price: float) -> dict:
        bot.update(status="stopped", stopped_at=_now_iso(), state=state_to_dict(st),
                   summary=st.summary(st.stop_price or price))
        self.history.append({k: bot[k] for k in ("id", "symbol", "auto", "created_at", "stopped_at",
                                                  "spec", "summary")})
        self.bots.pop(bot["id"], None)
        self.cooldown[bot["symbol"]] = time.time() + float(_cfg("GRID_V2_COOLDOWN_HOURS", 4.0)) * 3600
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

    def tick(self) -> dict:
        out = {"advanced": 0, "stopped": [], "opened": [], "errors": []}
        with _LOCK:
            now_ms = int(time.time() * 1000)
            restart_h = float(_cfg("GRID_V2_RESTART_HOURS", 48.0))
            for bot in list(self.bots.values()):
                if bot["status"] != "running":
                    continue
                try:
                    st = state_from_dict(bot["state"])
                    since = int(bot["last_ts"])
                    candles = self._mkt().ohlcv_since(bot["symbol"], "1m", since, 300) or []
                    closed = [c for c in candles if int(c[0]) >= since and int(c[0]) + _BAR_1M <= now_ms]
                    for cd in closed:
                        g.run_bar(st, float(cd[1]), float(cd[2]), float(cd[3]), float(cd[4]))
                        bot["last_ts"] = int(cd[0]) + _BAR_1M
                        out["advanced"] += 1
                        if st.stopped:
                            break
                    price = st.last_price
                    if st.stopped:
                        self._finish(bot, st, price)
                        out["stopped"].append({"id": bot["id"], "reason": st.stopped})
                        continue
                    # авто-бот: перецентровка по горизонту, как в бэктесте
                    if bot.get("auto") and restart_h > 0 and now_ms - int(bot["created_ms"]) > restart_h * 3_600_000:
                        g._close_all(st, price, "horizon")
                        self._finish(bot, st, price)
                        self.cooldown.pop(bot["symbol"], None)   # горизонт — не стоп, без паузы
                        out["stopped"].append({"id": bot["id"], "reason": "horizon"})
                        continue
                    bot["state"], bot["summary"] = state_to_dict(st), st.summary(price)
                except Exception as exc:  # noqa: BLE001
                    out["errors"].append({"id": bot["id"], "error": str(exc)[:200]})
            if self.auto:
                running = {b["symbol"] for b in self.bots.values() if b["status"] == "running"}
                for sym in _symbols():
                    if sym in running or self.cooldown.get(sym, 0) > time.time():
                        continue
                    try:
                        bot = self.create(sym, mode=str(_cfg("GRID_V2_MODE", "neutral")), auto=True)
                        out["opened"].append({"id": bot["id"], "symbol": sym})
                    except Exception as exc:  # noqa: BLE001
                        out["errors"].append({"symbol": sym, "error": str(exc)[:200]})
            self._save()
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
                             "levels": [round(x, 8) for x in g.levels(g.GridSpec(**{
                                 k: b["spec"][k] for k in g.GridSpec.__dataclass_fields__}))],
                             "cells_holding": sum(1 for c in cells if c.get("holding")),
                             "cells_total": len(cells)})
            hist = list(reversed(self.history[-50:]))
            pnl = [float(h["summary"].get("equity", 0)) - float(h["spec"]["investment"]) for h in self.history]
            return {
                "auto": self.auto, "symbols": _symbols(),
                "defaults": {"mode": _cfg("GRID_V2_MODE", "neutral"),
                             "leverage": _cfg("GRID_V2_LEVERAGE", 1.0),
                             "investment": _cfg("GRID_V2_INVESTMENT_USDT", 50.0),
                             "restart_hours": _cfg("GRID_V2_RESTART_HOURS", 48.0),
                             "cooldown_hours": _cfg("GRID_V2_COOLDOWN_HOURS", 4.0)},
                "bots": bots, "history": hist,
                "totals": {"closed": len(self.history), "realized_usdt": round(sum(pnl), 4),
                           "wins": sum(1 for x in pnl if x > 0),
                           "open_unrealized_usdt": round(sum(float(b["summary"].get("equity", 0))
                                                             - float(b["spec"]["investment"])
                                                             for b in self.bots.values()), 4)},
            }
