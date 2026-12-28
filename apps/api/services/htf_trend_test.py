"""Тренд на старших таймфреймах — проверка на истории (#htf-trend-test-2026-12-07).

Вопрос. На часовике и 5m ни один направленный вход не дал устойчивого
перевеса (тренд −0.39R, scalp/range — нет, разгон/разворот после всплеска —
нет). Продолжение тренда в крипте лучше всего описано на дневках и 4h.
Может, у системы просто не тот горизонт?

Правила заданы ДО замера:
  donchian (1d): close > максимум high за N дней → лонг (зеркально шорт), вход
    по открытию следующего дня; стоп 2 ATR(20); выход — close за каналом M
    против позиции (исполнение на открытии следующего дня) или трейл 3 ATR от
    экстремума. Основной 20/10; соседи 10/5, 30/15, 55/20.
  ema_cross (4h): EMA(f) пересекла EMA(s) → вход по открытию следующей свечи;
    стоп 2 ATR(14); выход — обратное пересечение или трейл 3 ATR. Основной
    20/100; соседи 10/50, 50/200.
Одна позиция на символ и сторону; новый вход — только по новому сигналу после
выхода. Стоп внутри свечи (гэп за стоп — по открытию). R нетто: круг комиссий и
funding — лонг платит FUNDING_PER_DAY_PCT, шорту не засчитывается ничего
(консервативно). Горизонт удержания — MAX_HOLD_DAYS, дальше по закрытию.

Контроль: на каждую сделку — вход той же стороны в случайный бар того же
символа (сид от символа), те же стоп и выходы. Разница «правило − контроль»
отделяет перевес правила от дрейфа рынка.

Ничего не включает и не меняет — только замер.
"""
from __future__ import annotations

import random
import statistics
import threading
import time
from datetime import datetime, timezone

from services.indicators import atr, ema

FUNDING_PER_DAY_PCT = 0.03
MAX_HOLD_DAYS = 120
STOP_ATR = 2.0
TRAIL_ATR = 3.0

SYSTEMS = {
    "donchian": {"tf": "1d", "primary": (20, 10), "neighbors": [(10, 5), (30, 15), (55, 20)], "atr_n": 20},
    "ema_cross": {"tf": "4h", "primary": (20, 100), "neighbors": [(10, 50), (50, 200)], "atr_n": 14},
}
TF_DAYS = {"1d": 1.0, "4h": 1 / 6}
EXITS = ("channel", "trail")


# ── сигналы (по закрытым барам) ─────────────────────────────────────────────

def donchian_signals(cs: list, n: int) -> list[tuple[int, str]]:
    """(индекс бара входа, сторона): close[i] пробил канал n предыдущих баров."""
    out = []
    for i in range(n, len(cs) - 1):
        hi = max(float(c[2]) for c in cs[i - n:i])
        lo = min(float(c[3]) for c in cs[i - n:i])
        cl = float(cs[i][4])
        if cl > hi:
            out.append((i + 1, "long"))
        elif cl < lo:
            out.append((i + 1, "short"))
    return out


def ema_cross_signals(cs: list, fast: int, slow: int) -> list[tuple[int, str]]:
    closes = [float(c[4]) for c in cs]
    f, s = ema(closes, fast), ema(closes, slow)
    out = []
    for i in range(1, len(cs) - 1):
        if None in (f[i], s[i], f[i - 1], s[i - 1]):
            continue
        if f[i - 1] <= s[i - 1] and f[i] > s[i]:
            out.append((i + 1, "long"))
        elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
            out.append((i + 1, "short"))
    return out


# ── выходы ──────────────────────────────────────────────────────────────────

def _channel_exit_fn(system: str, cs: list, param_exit: int, fast_slow=None):
    """Условие выхода по закрытию бара j для стороны side."""
    if system == "donchian":
        m = param_exit

        def fn(j, side):
            if j < m:
                return False
            cl = float(cs[j][4])
            if side == "long":
                return cl < min(float(c[3]) for c in cs[j - m:j])
            return cl > max(float(c[2]) for c in cs[j - m:j])
        return fn
    closes = [float(c[4]) for c in cs]
    f, s = ema(closes, fast_slow[0]), ema(closes, fast_slow[1])

    def fn(j, side):
        if f[j] is None or s[j] is None:
            return False
        return f[j] < s[j] if side == "long" else f[j] > s[j]
    return fn


def simulate(cs: list, i0: int, side: str, *, risk_pct: float, atr_abs: float, exit_kind: str,
             channel_exit, cost_pct: float, bar_days: float) -> dict | None:
    """R сделки, вход по открытию бара i0."""
    if i0 >= len(cs):
        return None
    entry = float(cs[i0][1])
    is_long = side == "long"
    stop = entry * (1 - risk_pct / 100) if is_long else entry * (1 + risk_pct / 100)
    extreme = entry
    max_bars = int(MAX_HOLD_DAYS / bar_days)
    exit_px, j_exit = None, None
    pending_exit = False
    for j in range(i0, min(i0 + max_bars, len(cs))):
        o, h, l, c = (float(x) for x in cs[j][1:5])
        if pending_exit:                      # выход по сигналу прошлого бара — на открытии
            exit_px, j_exit = o, j
            break
        if is_long and l <= stop:
            exit_px, j_exit = min(o, stop), j
            break
        if not is_long and h >= stop:
            exit_px, j_exit = max(o, stop), j
            break
        if exit_kind == "trail":
            extreme = max(extreme, h) if is_long else min(extreme, l)
            trail = extreme - TRAIL_ATR * atr_abs if is_long else extreme + TRAIL_ATR * atr_abs
            stop = max(stop, trail) if is_long else min(stop, trail)
        elif channel_exit(j, side):
            pending_exit = True
    if exit_px is None:
        j_exit = min(i0 + max_bars, len(cs)) - 1
        if j_exit < i0 + 1:
            return None
        exit_px = float(cs[j_exit][4])
    move = (exit_px - entry) / entry * 100 if is_long else (entry - exit_px) / entry * 100
    held_days = (j_exit - i0 + 1) * bar_days
    funding = FUNDING_PER_DAY_PCT * held_days if is_long else 0.0
    r = (move - cost_pct - funding) / risk_pct
    return {"r": r, "exit_j": j_exit, "held_days": held_days}


# ── сделки по символу ───────────────────────────────────────────────────────

def symbol_trades(system: str, sym: str, cs: list, params: tuple, *, cost: float,
                  with_control: bool = True) -> list[dict]:
    spec = SYSTEMS[system]
    bar_days = TF_DAYS[spec["tf"]]
    a = atr(cs, spec["atr_n"])
    if system == "donchian":
        sigs = donchian_signals(cs, params[0])
        chan = _channel_exit_fn(system, cs, params[1])
    else:
        sigs = ema_cross_signals(cs, params[0], params[1])
        chan = _channel_exit_fn(system, cs, 0, fast_slow=params)
    rnd = random.Random(f"{sym}:{system}:{params}")
    trades = []
    for exit_kind in EXITS:
        busy_until = {"long": -1, "short": -1}
        for i0, side in sigs:
            if i0 <= busy_until[side] or i0 >= len(cs) or not a[i0 - 1]:
                continue
            entry = float(cs[i0][1])
            risk = STOP_ATR * a[i0 - 1] / entry * 100
            res = simulate(cs, i0, side, risk_pct=risk, atr_abs=a[i0 - 1], exit_kind=exit_kind,
                           channel_exit=chan, cost_pct=cost, bar_days=bar_days)
            if res is None:
                continue
            busy_until[side] = res["exit_j"]
            ts = int(cs[i0][0])
            row = {"sym": sym, "side": side, "exit": exit_kind, "kind": "rule", "ts": ts,
                   "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year, **res}
            trades.append(row)
            if with_control:
                lo = max(spec["atr_n"] + 2, 1)
                k = rnd.randrange(lo, len(cs) - 2)
                if a[k - 1]:
                    e2 = float(cs[k][1])
                    r2 = simulate(cs, k, side, risk_pct=STOP_ATR * a[k - 1] / e2 * 100, atr_abs=a[k - 1],
                                  exit_kind=exit_kind, channel_exit=chan, cost_pct=cost, bar_days=bar_days)
                    if r2:
                        t2 = int(cs[k][0])
                        trades.append({"sym": sym, "side": side, "exit": exit_kind, "kind": "control",
                                       "ts": t2, "year": datetime.fromtimestamp(t2 / 1000, tz=timezone.utc).year,
                                       **r2})
    return trades


# ── сводка ──────────────────────────────────────────────────────────────────

def _avg(v):
    return round(sum(v) / len(v), 3) if v else None


def _stats(rows: list[dict]) -> dict:
    v = [t["r"] for t in rows]
    if not v:
        return {"n": 0}
    return {"n": len(v), "avg_r": _avg(v), "median_r": round(statistics.median(v), 3),
            "win_share": round(sum(1 for x in v if x > 0) / len(v), 3),
            "best_10pct_share_of_total": (round(sum(sorted(v)[-max(1, len(v) // 10):]) / sum(v), 2)
                                          if sum(v) > 0 else None),
            "avg_hold_days": round(sum(t["held_days"] for t in rows) / len(rows), 1)}


def _curve(rows: list[dict]) -> dict:
    """Сумма R по времени выхода: итог, худшая просадка в R, сделок в год."""
    seq = sorted(rows, key=lambda t: t["ts"])
    eq = peak = dd = 0.0
    for t in seq:
        eq += t["r"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    years = {t["year"] for t in seq}
    return {"total_r": round(eq, 2), "max_drawdown_r": round(dd, 2),
            "trades_per_year": round(len(seq) / max(1, len(years)), 1)}


def summarize(trades: list[dict], *, detail: bool = True) -> dict:
    out = {}
    for side in ("long", "short", "both"):
        for ex in EXITS:
            sub = [t for t in trades if t["exit"] == ex and (side == "both" or t["side"] == side)]
            rule = [t for t in sub if t["kind"] == "rule"]
            ctrl = [t for t in sub if t["kind"] == "control"]
            g = {"rule": _stats(rule), "control": _stats(ctrl)}
            if detail and rule:
                ts = sorted(t["ts"] for t in rule)
                cut = ts[len(ts) // 2]
                g["halves"] = [_stats([t for t in rule if t["ts"] < cut]), _stats([t for t in rule if t["ts"] >= cut])]
                ch = [_stats([t for t in ctrl if t["ts"] < cut]), _stats([t for t in ctrl if t["ts"] >= cut])]
                g["control_halves"] = ch
                g["rule_minus_control_halves"] = [
                    round(a["avg_r"] - b["avg_r"], 3) if a.get("avg_r") is not None and b.get("avg_r") is not None
                    else None for a, b in zip(g["halves"], ch)]
                g["control_by_year"] = {y: _avg([t["r"] for t in ctrl if t["year"] == y])
                                        for y in sorted({t["year"] for t in ctrl})}
                g["by_year"] = {y: _avg([t["r"] for t in rule if t["year"] == y]) for y in sorted({t["year"] for t in rule})}
                by_sym = {s: _avg([t["r"] for t in rule if t["sym"] == s]) for s in sorted({t["sym"] for t in rule})}
                g["by_symbol"] = by_sym
                g["symbols_positive"] = f"{sum(1 for x in by_sym.values() if (x or 0) > 0)}/{len(by_sym)}"
                g["curve"] = _curve(rule)
            out[f"{side}.{ex}"] = g
    return out


def run(system: str, data: dict[str, list], cost_fn) -> dict:
    spec = SYSTEMS[system]
    acc = {p: [] for p in [spec["primary"]] + spec["neighbors"]}
    for sym, cs in data.items():
        for p in acc:
            acc[p] += symbol_trades(system, sym, cs, p, cost=float(cost_fn(sym)), with_control=True)
    return _result(system, acc, {s: _span(cs) for s, cs in data.items() if cs})


def _result(system, acc, spans):
    spec = SYSTEMS[system]
    prim = spec["primary"]
    nb = {}
    for p in spec["neighbors"]:
        s = summarize(acc[p], detail=False)
        nb["/".join(map(str, p))] = {k: {"rule": v["rule"].get("avg_r"), "control": v["control"].get("avg_r"),
                                         "n": v["rule"].get("n")} for k, v in s.items()}
    return {"system": system, "tf": spec["tf"], "primary": "/".join(map(str, prim)),
            "groups": summarize(acc[prim]), "neighbors": nb, "data_span": spans}


def _span(cs: list) -> list:
    return [datetime.fromtimestamp(cs[0][0] / 1000, tz=timezone.utc).date().isoformat(),
            datetime.fromtimestamp(cs[-1][0] / 1000, tz=timezone.utc).date().isoformat(), len(cs)]


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_LOCK = threading.Lock()


def _worker(days: float, symbols: list[str]) -> None:
    from services import candle_store, trade_costs
    try:
        results, errors = {}, {}
        for system, spec in SYSTEMS.items():
            tf = spec["tf"]
            acc = {p: [] for p in [spec["primary"]] + spec["neighbors"]}
            spans = {}
            for idx, sym in enumerate(symbols):
                with _LOCK:
                    _STATE["progress"] = f"{system} {idx}/{len(symbols)} {sym}"
                cs = []
                try:
                    # монета моложе окна: первая страница пустая и пейджер стоит —
                    # окно сокращается шагами по 20 %, чтобы не терять годы истории
                    d = days
                    while d >= 120:
                        cs = candle_store.get(sym, tf=tf, days=d, max_pages=1500)
                        if len(cs) >= d * TF_DAYS_INV[tf] * 0.5:
                            break
                        candle_store.forget(sym, tf)
                        d *= 0.8
                except Exception as exc:  # noqa: BLE001
                    errors[f"{system}:{sym}"] = str(exc)[:200]
                    continue
                if not cs:
                    continue
                spans[sym] = _span(cs)
                cost = float(trade_costs.round_trip_cost_pct(sym))
                for p in acc:
                    acc[p] += symbol_trades(system, sym, cs, p, cost=cost, with_control=True)
                candle_store.forget(sym, tf)
            results[system] = _result(system, acc, spans)
        with _LOCK:
            _STATE.update({"status": "done", "result": {"systems": results, "errors": errors,
                                                        "funding_per_day_pct_long": FUNDING_PER_DAY_PCT},
                           "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "error": str(exc)[:500]})


TF_DAYS_INV = {"1d": 1.0, "4h": 6.0}


def start_or_get(days: float = 3000.0, symbols: list[str] | None = None, refresh: bool = False) -> dict:
    from services.indicators import universe_symbols as _symbols

    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time())), "progress": st.get("progress"), "started_at": st.get("started_at")}
        # refresh перезапускает только результат старше 10 минут: опрос с
        # refresh=true иначе бесконечно запускал расчёт заново
        fresh = time.time() - float(st.get("finished_at") or 0) < 600
        if st.get("status") == "done" and (not refresh or fresh) and st.get("days") == days:
            return {"status": "done", "days": days, **st["result"]}
        if st.get("status") == "error" and not refresh:
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        syms = symbols or _symbols()
        _STATE.clear()
        _STATE.update({"status": "running", "days": days, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(days, syms), daemon=True).start()
    return {"status": "computing", "progress": "0",
            "note": "качаются дневки и 4h за годы; повтори запрос через несколько минут"}
