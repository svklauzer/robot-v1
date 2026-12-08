"""Дончиан 20/10 на дневках — бумажный движок (#donchian-engine-2026-12-07).

Правило проверено на 6.5 годах (htf-trend-test, donchian-portfolio,
donchian-filters): пробой N-дневного канала, стоп 2 ATR, выход по M-дневному
каналу против позиции; фильтры боковика (SMA200, ADX, объём) отвергнуты —
отсекали лучшие сделки. Механика совпадает с портфельной симуляцией
(services.donchian_portfolio), иначе бумага не проверяла бы бэктест.

Отдельная книга: свой виртуальный капитал, свои позиции, своя история —
лестница целей, безубыток и выходы по времени внутридневных движков к позиции,
которую держат неделями, не применяются. Реальных ордеров нет.

Тик (каждые ~20 с из фонового цикла сетки):
* по каждому символу — последний ЗАКРЫТЫЙ дневной бар. Новый бар →
  сигналы по нему: выход по каналу / разворот / вход по пробою; исполнение по
  текущей цене — первый тик после закрытия дня ≈ открытие следующего;
* раз в DONCHIAN_STOP_CHECK_SEC — стопы по 5m-свечам с прошлой проверки:
  касание стопа → выход по стопу (гэп за стоп — по открытию свечи);
* funding лонгу FUNDING_PER_DAY_PCT в сутки на номинал (как в бэктесте),
  начисляется на каждом новом дневном баре.

Размер: риск DONCHIAN_RISK_PCT % от капитала по переоценке; номинал всех
позиций не выше DONCHIAN_MAX_LEVERAGE × капитал (иначе вход пропускается).

Состояние — таблица grid_state, строка id=3 (1 — старая сетка, 2 — сетка v2).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from core.config import settings

_ROW_ID = 3
_LOCK = threading.RLock()
DAY_MS = 86_400_000
BAR_5M = 300_000


def _cfg(name: str, default):
    return getattr(settings, name, default)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _split(raw) -> list[str]:
    return [s.strip() for s in str(raw or "").split(",") if s.strip()]


def _base_symbols() -> list[str]:
    return _split(_cfg("DONCHIAN_SYMBOLS", "") or _cfg("OKX_SYMBOLS", ""))


def _symbols() -> list[str]:
    """Исходные символы + расширение (#donchian-universe-2026-12-08), без дублей."""
    out = _base_symbols()
    for s in _split(_cfg("DONCHIAN_EXTRA_SYMBOLS", "")):
        if s not in out:
            out.append(s)
    return out


def _group(symbol: str) -> str:
    return "base" if symbol in _base_symbols() else "ext"


def _sides() -> tuple:
    raw = str(_cfg("DONCHIAN_SIDES", "long,short"))
    return tuple(s.strip() for s in raw.split(",") if s.strip() in ("long", "short"))


# ── сигнал по закрытым дневкам (чистая функция) ─────────────────────────────

def _atr(bars: list, n: int) -> float | None:
    """ATR по Уайлдеру на последнем баре (тот же расчёт, что в бэктесте)."""
    from services.vol_trend_test import atr

    a = atr(bars, n)
    return a[-1] if a else None


def daily_signal(bars: list, *, entry_n: int, exit_n: int, atr_n: int) -> dict:
    """Сигналы по ПОСЛЕДНЕМУ закрытому бару: пробой канала entry_n, выход по
    каналу exit_n, ATR и уровни каналов на завтра."""
    if len(bars) < max(entry_n, exit_n, atr_n) + 2:
        return {"ready": False, "bars": len(bars)}
    i = len(bars) - 1
    cl = float(bars[i][4])
    hi_e = max(float(b[2]) for b in bars[i - entry_n:i])
    lo_e = min(float(b[3]) for b in bars[i - entry_n:i])
    hi_x = max(float(b[2]) for b in bars[i - exit_n:i])
    lo_x = min(float(b[3]) for b in bars[i - exit_n:i])
    breakout = "long" if cl > hi_e else "short" if cl < lo_e else None
    return {
        "ready": True, "bar_ts": int(bars[i][0]), "close": cl, "breakout": breakout,
        "exit_long": cl < lo_x, "exit_short": cl > hi_x, "atr": _atr(bars, atr_n),
        # уровни на завтра: канал считается с сегодняшним баром
        "next_entry_high": max(float(b[2]) for b in bars[i - entry_n + 1:i + 1]),
        "next_entry_low": min(float(b[3]) for b in bars[i - entry_n + 1:i + 1]),
        "next_exit_high": max(float(b[2]) for b in bars[i - exit_n + 1:i + 1]),
        "next_exit_low": min(float(b[3]) for b in bars[i - exit_n + 1:i + 1]),
    }


class DonchianEngine:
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
        self.auto = bool(_cfg("DONCHIAN_AUTO_START", True))
        self.equity_start = float(_cfg("DONCHIAN_START_EQUITY_USDT", 0) or _cfg("RISK_EQUITY_USDT", 300.0))
        self.realized = 0.0
        self.funding_paid = 0.0
        self.positions: dict[str, dict] = {}
        self.last_bar: dict[str, int] = {}
        self.watch: dict[str, dict] = {}
        self.history: list[dict] = []
        self.skipped: list[dict] = []
        self.last_stop_check = 0.0
        self.bad_until: dict[str, int] = {}   # символ без данных: пауза (мс)
        self._load()

    # ── персист ─────────────────────────────────────────────────────────────
    def _blob(self) -> dict:
        return {"equity_start": self.equity_start, "realized": self.realized,
                "funding_paid": self.funding_paid, "positions": self.positions,
                "last_bar": self.last_bar, "watch": self.watch, "skipped": self.skipped[-100:],
                "last_stop_check": self.last_stop_check}

    def _load(self):
        try:
            from core.db import SessionLocal
            from models.grid_state import GridState as Row

            db = SessionLocal()
            try:
                row = db.get(Row, _ROW_ID)
                if row is not None:
                    self.auto = bool(row.enabled)
                    b = dict(row.cycles or {})
                    self.equity_start = float(b.get("equity_start", self.equity_start))
                    self.realized = float(b.get("realized", 0.0))
                    self.funding_paid = float(b.get("funding_paid", 0.0))
                    self.positions = dict(b.get("positions") or {})
                    self.last_bar = {k: int(v) for k, v in (b.get("last_bar") or {}).items()}
                    self.watch = dict(b.get("watch") or {})
                    self.skipped = list(b.get("skipped") or [])
                    self.last_stop_check = float(b.get("last_stop_check", 0.0))
                    self.history = list(row.history or [])[-500:]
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
                row.cycles = self._blob()
                row.history = list(self.history[-500:])
                row.realized_pnl = round(self.realized, 8)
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
        return float(self._mkt().snapshot(symbol)["last"])

    def _closed_daily(self, symbol: str, now_ms: int) -> list:
        n = int(_cfg("DONCHIAN_ENTRY_N", 20)) + int(_cfg("DONCHIAN_ATR_N", 20)) + 10
        bars = self._mkt().ohlcv_since(symbol, "1d", now_ms - (n + 5) * DAY_MS, n + 10) or []
        return [b for b in bars if int(b[0]) + DAY_MS <= now_ms]

    @staticmethod
    def _cost_pct(symbol: str) -> float:
        from services import tp_reachability

        return float(tp_reachability.round_trip_cost_pct(symbol))

    # ── счёт ────────────────────────────────────────────────────────────────
    def _unrealized(self, prices: dict[str, float]) -> float:
        tot = 0.0
        for sym, p in self.positions.items():
            px = prices.get(sym, p.get("mark", p["entry"]))
            mv = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
            tot += p["notional"] * mv
        return tot

    def equity(self, prices: dict[str, float] | None = None) -> float:
        return self.equity_start + self.realized + self._unrealized(prices or {})

    def _open(self, symbol: str, side: str, price: float, atr_val: float, bar_ts: int, prices: dict) -> dict | None:
        risk_pct = float(_cfg("DONCHIAN_RISK_PCT", 2.0)) / 100.0
        stop_dist = float(_cfg("DONCHIAN_STOP_ATR", 2.0)) * atr_val
        if stop_dist <= 0 or price <= 0:
            return None
        eq = self.equity(prices)
        risk_usd = risk_pct * eq
        notional = risk_usd / (stop_dist / price)
        gross = sum(p["notional"] for p in self.positions.values())
        lev = float(_cfg("DONCHIAN_MAX_LEVERAGE", 10.0))
        if gross + notional > lev * eq:
            self.skipped.append({"symbol": symbol, "side": side, "reason": "max_leverage",
                                 "at": _now_iso(), "notional": round(notional, 4)})
            return None
        stop = price - stop_dist if side == "long" else price + stop_dist
        pos = {"symbol": symbol, "side": side, "entry": price, "stop": stop, "notional": notional,
               "qty": notional / price, "risk_usd": risk_usd, "equity_at_entry": eq,
               "opened_at": _now_iso(), "signal_bar_ts": bar_ts, "atr": atr_val,
               "stop_pct": round(stop_dist / price * 100, 4), "funding_usd": 0.0, "mark": price,
               "group": _group(symbol)}
        self.positions[symbol] = pos
        return pos

    def _close(self, symbol: str, price: float, reason: str) -> dict:
        p = self.positions.pop(symbol)
        mv = (price - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - price) / p["entry"]
        gross = p["notional"] * mv
        cost = p["notional"] * self._cost_pct(symbol) / 100
        pnl = gross - cost
        self.realized += pnl
        rec = {**{k: p[k] for k in ("symbol", "side", "entry", "stop", "notional", "risk_usd", "opened_at",
                                    "stop_pct")},
               "exit": price, "closed_at": _now_iso(), "reason": reason,
               "pnl_usdt": round(pnl - p.get("funding_usd", 0.0), 6), "funding_usdt": round(p.get("funding_usd", 0.0), 6),
               "cost_usdt": round(cost, 6), "group": p.get("group") or _group(symbol),
               "r": round((pnl - p.get("funding_usd", 0.0)) / p["risk_usd"], 4) if p["risk_usd"] else None}
        self.history.append(rec)
        return rec

    # ── тик ─────────────────────────────────────────────────────────────────
    def has_work(self) -> bool:
        return bool(_cfg("DONCHIAN_ENABLED", True)) and (self.auto or bool(self.positions))

    def tick(self, now_ms: int | None = None) -> dict:
        out = {"opened": [], "closed": [], "skipped": [], "errors": [], "bars": 0}
        now_ms = int(now_ms or time.time() * 1000)
        entry_n, exit_n = int(_cfg("DONCHIAN_ENTRY_N", 20)), int(_cfg("DONCHIAN_EXIT_N", 10))
        atr_n = int(_cfg("DONCHIAN_ATR_N", 20))
        fund = float(_cfg("DONCHIAN_FUNDING_PER_DAY_PCT", 0.03)) / 100.0
        with _LOCK:
            prices: dict[str, float] = {}
            # 1) стопы внутри дня — по 5m-свечам с прошлой проверки
            if self.positions and time.time() - self.last_stop_check >= float(_cfg("DONCHIAN_STOP_CHECK_SEC", 300)):
                for sym in list(self.positions):
                    p = self.positions[sym]
                    try:
                        since = int(p.get("stop_checked_ms") or 0) or (now_ms - 2 * BAR_5M)
                        bars = self._mkt().ohlcv_since(sym, "5m", since, 300) or []
                        for b in bars:
                            if int(b[0]) < since or int(b[0]) + BAR_5M > now_ms:
                                continue
                            o, h, l = float(b[1]), float(b[2]), float(b[3])
                            hit = (l <= p["stop"]) if p["side"] == "long" else (h >= p["stop"])
                            p["stop_checked_ms"] = int(b[0]) + BAR_5M
                            p["mark"] = float(b[4])
                            if hit:
                                px = min(o, p["stop"]) if p["side"] == "long" else max(o, p["stop"])
                                out["closed"].append(self._close(sym, px, "stop"))
                                break
                    except Exception as exc:  # noqa: BLE001
                        out["errors"].append({"symbol": sym, "stage": "stop", "error": str(exc)[:200]})
                self.last_stop_check = time.time()
            # 2) новые закрытые дневки
            for sym in _symbols():
                if now_ms < self.bad_until.get(sym, 0):
                    continue
                try:
                    bars = self._closed_daily(sym, now_ms)
                    if not bars:
                        self.bad_until[sym] = now_ms + 6 * 3_600_000   # нет данных: не долбим 6 ч
                        continue
                    last_ts = int(bars[-1][0])
                    if self.last_bar.get(sym) == last_ts:
                        continue
                    sig = daily_signal(bars, entry_n=entry_n, exit_n=exit_n, atr_n=atr_n)
                    self.last_bar[sym] = last_ts
                    out["bars"] += 1
                    if not sig.get("ready"):
                        continue
                    self.watch[sym] = {k: sig[k] for k in ("bar_ts", "close", "breakout", "atr", "next_entry_high",
                                                          "next_entry_low", "next_exit_high", "next_exit_low")}
                    price = self._price(sym)
                    prices[sym] = price
                    pos = self.positions.get(sym)
                    if pos is not None:
                        if pos["side"] == "long":                    # funding за прошедшие сутки
                            f = pos["notional"] * fund
                            pos["funding_usd"] = pos.get("funding_usd", 0.0) + f
                            self.realized -= f
                            self.funding_paid += f
                        pos["mark"] = price
                        if (pos["side"] == "long" and sig["exit_long"]) or (pos["side"] == "short" and sig["exit_short"]):
                            out["closed"].append(self._close(sym, price, "channel_exit"))
                            pos = None
                    # вход только вблизи открытия дня: после простоя/первого запуска
                    # вчерашний пробой не догоняем — бэктест входил по открытию
                    late_h = (now_ms - (last_ts + DAY_MS)) / 3_600_000
                    if (pos is None and self.auto and sig["breakout"] in _sides() and sig["atr"]
                            and late_h > float(_cfg("DONCHIAN_MAX_LATE_ENTRY_HOURS", 6.0))):
                        self.skipped.append({"symbol": sym, "side": sig["breakout"], "reason": "late",
                                             "late_hours": round(late_h, 2), "at": _now_iso()})
                        out["skipped"].append({"symbol": sym, "side": sig["breakout"], "reason": "late"})
                    elif pos is None and self.auto and sig["breakout"] in _sides() and sig["atr"]:
                        opened = self._open(sym, sig["breakout"], price, float(sig["atr"]), last_ts, prices)
                        if opened:
                            out["opened"].append({k: opened[k] for k in ("symbol", "side", "entry", "stop", "notional")})
                        else:
                            out["skipped"].append({"symbol": sym, "side": sig["breakout"]})
                except Exception as exc:  # noqa: BLE001
                    self.bad_until[sym] = now_ms + 6 * 3_600_000
                    out["errors"].append({"symbol": sym, "stage": "daily", "error": str(exc)[:200]})
            self._save()
        return out

    # ── управление ──────────────────────────────────────────────────────────
    def set_auto(self, enabled: bool) -> dict:
        with _LOCK:
            self.auto = bool(enabled)
            self._save()
            return {"auto": self.auto}

    def close_position(self, symbol: str, reason: str = "manual") -> dict:
        with _LOCK:
            if symbol not in self.positions:
                raise ValueError("позиции нет")
            rec = self._close(symbol, self._price(symbol), reason)
            self._save()
            return rec

    # ── снимок ──────────────────────────────────────────────────────────────
    @staticmethod
    def _by_group(closed: list) -> dict:
        out: dict = {}
        for g in ("base", "ext"):
            rs = [h["r"] for h in closed if h.get("r") is not None and (h.get("group") or "base") == g]
            out[g] = {"closed": len(rs), "wins": sum(1 for r in rs if r > 0),
                      "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
                      "sum_r": round(sum(rs), 4) if rs else 0.0}
        return out

    def snapshot(self, with_prices: bool = True) -> dict:
        with _LOCK:
            prices = {}
            if with_prices:
                for sym in self.positions:
                    try:
                        prices[sym] = self._price(sym)
                    except Exception:  # noqa: BLE001
                        prices[sym] = self.positions[sym].get("mark", self.positions[sym]["entry"])
            eq = self.equity(prices)
            pos = []
            for sym, p in self.positions.items():
                px = prices.get(sym, p.get("mark", p["entry"]))
                mv = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
                upnl = p["notional"] * mv
                watch = self.watch.get(sym, {})
                exit_lvl = watch.get("next_exit_low") if p["side"] == "long" else watch.get("next_exit_high")
                pos.append({**{k: p[k] for k in ("symbol", "side", "entry", "stop", "notional", "risk_usd",
                                                 "opened_at", "stop_pct")}, "group": p.get("group") or _group(sym),
                            "mark": px, "unrealized_usdt": round(upnl, 6),
                            "r_open": round((upnl - p.get("funding_usd", 0.0)) / p["risk_usd"], 3) if p["risk_usd"] else None,
                            "funding_usdt": round(p.get("funding_usd", 0.0), 6), "channel_exit_level": exit_lvl})
            closed = self.history
            rs = [h["r"] for h in closed if h.get("r") is not None]
            return {
                "enabled": bool(_cfg("DONCHIAN_ENABLED", True)), "auto": self.auto,
                "rule": {"entry_n": _cfg("DONCHIAN_ENTRY_N", 20), "exit_n": _cfg("DONCHIAN_EXIT_N", 10),
                         "atr_n": _cfg("DONCHIAN_ATR_N", 20), "stop_atr": _cfg("DONCHIAN_STOP_ATR", 2.0),
                         "risk_pct": _cfg("DONCHIAN_RISK_PCT", 2.0), "sides": list(_sides()),
                         "max_leverage": _cfg("DONCHIAN_MAX_LEVERAGE", 10.0)},
                "equity": {"start": round(self.equity_start, 4), "current": round(eq, 4),
                           "realized": round(self.realized, 4), "unrealized": round(eq - self.equity_start - self.realized, 4),
                           "funding_paid": round(self.funding_paid, 4),
                           "return_pct": round((eq / self.equity_start - 1) * 100, 3) if self.equity_start else None,
                           "notional_to_equity": round(sum(p["notional"] for p in self.positions.values()) / eq, 3) if eq > 0 else None},
                "positions": pos, "watch": self.watch,
                "history": list(reversed(closed[-100:])),
                "totals": {"closed": len(closed), "wins": sum(1 for r in rs if r > 0),
                           "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
                           "sum_r": round(sum(rs), 4) if rs else 0.0},
                "by_group": self._by_group(closed),
                "unavailable": sorted(s for s, u in self.bad_until.items() if u > int(time.time() * 1000)),
                "skipped": list(reversed(self.skipped[-20:])),
            }
