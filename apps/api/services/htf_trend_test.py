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

from services.vol_trend_test import atr, ema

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
    from services import candle_store, tp_reachability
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
                cost = float(tp_reachability.round_trip_cost_pct(sym))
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
    from services.vol_trend_test import _symbols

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


# ── сделки робота против старшего режима (#htf-trade-alignment-2026-12-10) ──
#
# Вопрос владельца 10.12: «если по старшему ТФ тренд вниз — зачем входить?».
# Разбор 1430 закрытых: с 05.09 ни одна трендовая сделка не шла против 4h
# (setup_quality.trend_alignment 30/40/50, штрафа за 4h против нет ни у одной),
# а лонги тренда при 4h, 1h и 15m вверх дали −0.24R на сделку (n=102). Значит,
# 4h уже стоит и лонги не спас; дневку детектор режима не видит вовсе.
#
# Замер берёт сделки самого робота из базы и смотрит, какой был старший режим
# на момент сигнала — только по свечам, закрытым ДО сигнала.
#
# Правило задано ДО замера:
#   основной режим — d1_donchian: состояние того же Дончиана 20/10 на 1d, что у
#     движка Дончиана (SYSTEMS["donchian"]["primary"]): закрытие выше максимума
#     20 прошлых дней → up, ниже минимума → down; у up закрытие ниже минимума 10
#     прошлых дней → flat, у down выше максимума 10 → flat;
#   справочно — d1_mid (закрытие выше/ниже середины 20-дневного канала) и h4_ema
#     (EMA20 выше/ниже EMA100 на 4h, как основной ema_cross).
#   С режимом: лонг при up, шорт при down; против — наоборот; flat отдельно.
#   Вердикт по движку только для основного режима:
#     confirmed — разница «с режимом − против» по R на сделку > 0 с 95%-ДИ выше
#       нуля, И > 0 отдельно у лонгов и у шортов, И > 0 в обеих хронологических
#       половинах сделок движка;
#     side_or_period_only — ДИ выше нуля, но у одной стороны или в одной половине
#       разница ≤ 0: это рынок или период, а не логика;
#     not_confirmed — иначе;
#     insufficient — в любой из нужных клеток меньше ALIGN_MIN_CELL сделок.
#
# Ничего не включает и не меняет — только замер.

ALIGN_PRIMARY = "d1_donchian"
ALIGN_DEFS = ("d1_donchian", "d1_mid", "h4_ema")
ALIGN_MIN_CELL = 10
_DAY_MS = 86_400_000
_H4_MS = 14_400_000


def regime_series(cs: list, kind: str) -> list[tuple[int, str]]:
    """[(время закрытия бара, режим)] по закрытым барам; режим up / down / flat."""
    out: list[tuple[int, str]] = []
    if kind == "h4_ema":
        fast, slow = SYSTEMS["ema_cross"]["primary"]
        closes = [float(c[4]) for c in cs]
        f, s = ema(closes, fast), ema(closes, slow)
        for i, c in enumerate(cs):
            if f[i] is None or s[i] is None:
                continue
            out.append((int(c[0]) + _H4_MS, "up" if f[i] > s[i] else "down"))
        return out
    entry_n, exit_n = SYSTEMS["donchian"]["primary"]
    state = "flat"
    for i in range(entry_n, len(cs)):
        hi = max(float(c[2]) for c in cs[i - entry_n:i])
        lo = min(float(c[3]) for c in cs[i - entry_n:i])
        cl = float(cs[i][4])
        if kind == "d1_mid":
            reg = "up" if cl > (hi + lo) / 2 else "down"
        else:
            if cl > hi:
                state = "up"
            elif cl < lo:
                state = "down"
            elif state == "up" and cl < min(float(c[3]) for c in cs[i - exit_n:i]):
                state = "flat"
            elif state == "down" and cl > max(float(c[2]) for c in cs[i - exit_n:i]):
                state = "flat"
            reg = state
        out.append((int(cs[i][0]) + _DAY_MS, reg))
    return out


def regime_at(series: list[tuple[int, str]], ts_ms: int) -> str | None:
    """Режим по последнему бару, закрытому не позже ts_ms; None — истории нет."""
    import bisect

    idx = bisect.bisect_right([t for t, _ in series], int(ts_ms)) - 1
    return series[idx][1] if idx >= 0 else None


def alignment(side: str, regime: str | None) -> str:
    if regime is None:
        return "unknown"
    if regime == "flat":
        return "flat"
    with_ = (side == "long" and regime == "up") or (side == "short" and regime == "down")
    return "with" if with_ else "against"


def _rstats(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    r = [t["r"] for t in rows]
    return {"n": len(r), "avg_r": round(sum(r) / len(r), 3),
            "avg_gross_r": round(sum(t["gross_r"] for t in rows) / len(rows), 3),
            "win_share": round(sum(1 for x in r if x > 0) / len(r), 3),
            "sum_r": round(sum(r), 2)}


def _diff(a: list[dict], b: list[dict]) -> dict:
    """Разница средних R (a − b) и её 95%-ДИ (нормальное приближение)."""
    if len(a) < 2 or len(b) < 2:
        return {"n_a": len(a), "n_b": len(b), "diff": None}
    ra, rb = [t["r"] for t in a], [t["r"] for t in b]
    d = statistics.fmean(ra) - statistics.fmean(rb)
    se = (statistics.variance(ra) / len(ra) + statistics.variance(rb) / len(rb)) ** 0.5
    return {"n_a": len(a), "n_b": len(b), "diff": round(d, 3),
            "ci95": [round(d - 1.96 * se, 3), round(d + 1.96 * se, 3)]}


def _verdict(rows: list[dict], d: str, cut: int) -> dict:
    def pick(sub, a):
        return [t for t in sub if t["align"].get(d) == a]

    pooled = _diff(pick(rows, "with"), pick(rows, "against"))
    sides = {s: _diff(pick([t for t in rows if t["side"] == s], "with"),
                      pick([t for t in rows if t["side"] == s], "against")) for s in ("long", "short")}
    halves = [_diff(pick(h, "with"), pick(h, "against"))
              for h in ([t for t in rows if t["ts"] < cut], [t for t in rows if t["ts"] >= cut])]
    cells = [pooled] + list(sides.values()) + halves
    if any(min(c["n_a"], c["n_b"]) < ALIGN_MIN_CELL for c in cells):
        verdict = "insufficient"
    elif pooled["ci95"][0] > 0 and all(c["diff"] > 0 for c in list(sides.values()) + halves):
        verdict = "confirmed"
    elif pooled["ci95"][0] > 0:
        verdict = "side_or_period_only"
    else:
        verdict = "not_confirmed"
    return {"verdict": verdict, "with_minus_against": pooled, "by_side": sides, "halves": halves}


def alignment_report(trades: list[dict]) -> dict:
    """Сводка по движкам: R по клеткам сторона × выравнивание и вердикт.

    trades: {id, sym, side, engine, ts, r, gross_r, align: {определение: with/against/flat/unknown}}.
    """
    engines = sorted({t["engine"] for t in trades})
    out: dict = {"n_trades": len(trades), "primary": ALIGN_PRIMARY, "min_cell": ALIGN_MIN_CELL,
                 "engines": {}}
    for eng in engines + ["all"]:
        rows = trades if eng == "all" else [t for t in trades if t["engine"] == eng]
        if not rows:
            continue
        ts = sorted(t["ts"] for t in rows)
        cut = ts[len(ts) // 2]
        e: dict = {"n": len(rows), "halves_cut_ts": cut}
        for d in ALIGN_DEFS:
            cells = {}
            for side in ("long", "short", "both"):
                for a in ("with", "against", "flat", "unknown"):
                    sub = [t for t in rows if (side == "both" or t["side"] == side) and t["align"].get(d) == a]
                    if sub:
                        cells[f"{side}.{a}"] = _rstats(sub)
            block = {"cells": cells, **_verdict(rows, d, cut)}
            if d != ALIGN_PRIMARY:
                block["verdict"] = "reference_only"
            kept = [t for t in rows if t["align"].get(d) == "with"]
            dropped = [t for t in rows if t["align"].get(d) in ("against", "flat")]
            block["if_only_with"] = {"kept": _rstats(kept), "dropped": _rstats(dropped)}
            e[d] = block
        out["engines"][eng] = e
    return out


def _closed_trades(db) -> list[dict]:
    from models.signal import Signal
    from services.exposure_guard import ExposureGuard

    rows = []
    for s in db.query(Signal).filter(Signal.status == "closed").all():
        try:
            risk = abs(float(s.net_pnl_stop or 0.0))
            net = float(s.closed_net_pnl)
        except (TypeError, ValueError):
            continue
        if risk <= 0 or s.created_at is None:
            continue
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        regime = str(plan.get("regime") or ("scalp" if plan.get("trade_mode") == "scalp" else ""))
        created = s.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        rows.append({"id": s.id, "sym": s.symbol, "side": str(s.side or "").lower(),
                     "engine": ExposureGuard.engine_of_regime(regime), "ts": int(created.timestamp() * 1000),
                     "r": net / risk, "gross_r": (net + float(s.closed_total_cost or 0.0)) / risk})
    return rows


_ALIGN_STATE: dict = {"status": "idle"}


def _align_worker() -> None:
    from core.db import SessionLocal
    from services import candle_store

    try:
        db = SessionLocal()
        try:
            trades = _closed_trades(db)
        finally:
            db.close()
        if not trades:
            raise RuntimeError("closed trades with planned risk not found")
        now = int(time.time() * 1000)
        # прогрев: 20 дневок канала и EMA100 на 4h (~17 дней) до первой сделки
        days = min(4000.0, (now - min(t["ts"] for t in trades)) / _DAY_MS + 60.0)
        syms = sorted({t["sym"] for t in trades})
        series, errors = {}, {}
        for idx, sym in enumerate(syms):
            with _LOCK:
                _ALIGN_STATE["progress"] = f"{idx}/{len(syms)} {sym}"
            try:
                d1 = candle_store.get(sym, tf="1d", days=days, max_pages=50)
                h4 = candle_store.get(sym, tf="4h", days=days, max_pages=300)
            except Exception as exc:  # noqa: BLE001
                errors[sym] = str(exc)[:200]
                continue
            series[sym] = {"d1_donchian": regime_series(d1, "d1_donchian"),
                           "d1_mid": regime_series(d1, "d1_mid"),
                           "h4_ema": regime_series(h4, "h4_ema")}
            candle_store.forget(sym, "1d")
            candle_store.forget(sym, "4h")
        for t in trades:
            s = series.get(t["sym"]) or {}
            t["align"] = {d: alignment(t["side"], regime_at(s.get(d) or [], t["ts"])) for d in ALIGN_DEFS}
        report = alignment_report(trades)
        report.update({"symbols_with_candles": len(series), "errors": errors, "days_loaded": round(days, 1)})
        with _LOCK:
            _ALIGN_STATE.update({"status": "done", "result": report, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _ALIGN_STATE.update({"status": "error", "error": str(exc)[:500]})


def trades_start_or_get(refresh: bool = False) -> dict:
    """Фоновый замер выравнивания сделок робота; опрашивать до status=done."""
    with _LOCK:
        st = dict(_ALIGN_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "mode": "trades", "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        fresh = time.time() - float(st.get("finished_at") or 0) < 600
        if st.get("status") == "done" and (not refresh or fresh):
            return {"status": "done", "mode": "trades", **st["result"]}
        if st.get("status") == "error" and not refresh:
            _ALIGN_STATE["status"] = "idle"
            return {"status": "error", "mode": "trades", "error": st.get("error"),
                    "note": "повтори запрос — перезапуск"}
        _ALIGN_STATE.clear()
        _ALIGN_STATE.update({"status": "running", "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_align_worker, daemon=True).start()
    return {"status": "computing", "mode": "trades", "progress": "0",
            "note": "качаются дневки и 4h по символам сделок; повтори запрос через пару минут"}
