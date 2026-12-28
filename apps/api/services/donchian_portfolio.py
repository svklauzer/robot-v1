"""Портфельная симуляция Дончиана 20/10 на дневках (#donchian-portfolio-2026-12-07).

htf-trend-test дал перевес в R на сделку. Счёту важно другое: одновременно
открыто 6–8 позиций, все в крипте и падают вместе, а маржа при плече ограничена.
Здесь — один счёт, день за днём, все символы сразу:

* сигнал: close дня > максимум high прошлых 20 дней → лонг (зеркально шорт);
  вход по открытию следующего дня; стоп 2 ATR(20) от входа;
* выход: close за 10-дневным каналом против позиции → по открытию следующего
  дня; стоп внутри дня (гэп за стоп — по открытию); противоположный сигнал на
  открытой позиции — выход и разворот тем же открытием;
* размер: риск f × капитал на входе / ширина стопа; общий номинал не выше
  LEVERAGE × капитал (иначе вход пропускается — счётчик skipped_margin);
* лимит направления: открытый риск в одну сторону ≤ cap × капитал (иначе вход
  пропускается — skipped_dir_cap); None — без лимита;
* издержки: круг комиссий на номинал при выходе, funding лонгу
  FUNDING_PER_DAY_PCT в сутки на номинал, шорту 0 (консервативно);
* капитал — по закрытиям дня (переоценка открытых).

Правило то же, что в htf-trend-test; варианты риска и лимита — сетка для
выбора владельцем, не подбор правила. Ничего не включает.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone

from services.htf_trend_test import FUNDING_PER_DAY_PCT
from services.indicators import atr

ENTRY_N, EXIT_N, ATR_N, STOP_ATR = 20, 10, 20, 2.0
LEVERAGE = 10.0
RISKS = (0.0025, 0.005, 0.01, 0.02)
DIR_CAPS = (None, 0.05, 0.10)
DAY_MS = 86_400_000


FILTERS = ("sma200", "adx20", "volume")


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def adx(cs: list, n: int = 14) -> list[float | None]:
    """ADX по Уайлдеру; значение бара i — по закрытым барам до i включительно."""
    out: list[float | None] = [None] * len(cs)
    if len(cs) < 2 * n + 1:
        return out
    tr, pdm, mdm = [0.0], [0.0], [0.0]
    for i in range(1, len(cs)):
        h, l, pc = float(cs[i][2]), float(cs[i][3]), float(cs[i - 1][4])
        ph, pl = float(cs[i - 1][2]), float(cs[i - 1][3])
        up, dn = h - ph, pl - l
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr_s, p_s, m_s = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dxs = []
    for i in range(n, len(cs)):
        if i > n:
            atr_s = atr_s - atr_s / n + tr[i]
            p_s = p_s - p_s / n + pdm[i]
            m_s = m_s - m_s / n + mdm[i]
        pdi = 100 * p_s / atr_s if atr_s else 0.0
        mdi = 100 * m_s / atr_s if atr_s else 0.0
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0
        dxs.append(dx)
        if len(dxs) == n:
            a = sum(dxs) / n
            out[i] = a
        elif len(dxs) > n:
            a = (out[i - 1] * (n - 1) + dx) / n
            out[i] = a
    return out


def filter_pass(name: str | None, ind: dict, i: int, side: str) -> bool:
    """Фильтр боковика на баре сигнала i (по закрытым данным). Индикатора ещё
    нет (история короче окна) — сигнал не проходит."""
    if name is None:
        return True
    if name == "sma200":
        v = ind["sma200"][i]
        return v is not None and (ind["close"][i] > v if side == "long" else ind["close"][i] < v)
    if name == "adx20":
        v = ind["adx"][i]
        return v is not None and v >= 20.0
    if name == "volume":
        v = ind["vol20"][i - 1] if i >= 1 else None
        return v is not None and v > 0 and ind["vol"][i] > v
    raise ValueError(name)


def indicators(cs: list) -> dict:
    closes = [float(c[4]) for c in cs]
    vols = [float(c[5] or 0.0) for c in cs]
    return {"close": closes, "vol": vols, "sma200": sma(closes, 200), "adx": adx(cs, 14),
            "vol20": sma(vols, 20)}


def _prep(cs: list, filt: str | None = None) -> dict:
    """По символу: свечи по ts, ATR, сигналы входа/выхода по закрытию дня."""
    a = atr(cs, ATR_N)
    ind = indicators(cs) if filt else None
    by_ts, sig, ex_long, ex_short = {}, {}, set(), set()
    for i, c in enumerate(cs):
        ts = int(c[0]) // DAY_MS * DAY_MS
        by_ts[ts] = i
        cl = float(c[4])
        if i >= ENTRY_N:
            hi = max(float(x[2]) for x in cs[i - ENTRY_N:i])
            lo = min(float(x[3]) for x in cs[i - ENTRY_N:i])
            side = "long" if cl > hi else "short" if cl < lo else None
            if side and (filt is None or filter_pass(filt, ind, i, side)):
                sig[i] = side
        if i >= EXIT_N:
            if cl < min(float(x[3]) for x in cs[i - EXIT_N:i]):
                ex_long.add(i)
            if cl > max(float(x[2]) for x in cs[i - EXIT_N:i]):
                ex_short.add(i)
    return {"cs": cs, "atr": a, "by_ts": by_ts, "sig": sig, "ex_long": ex_long, "ex_short": ex_short}


def simulate(data: dict[str, list], *, risk: float, dir_cap: float | None, cost_fn,
             sides: tuple = ("long", "short"), start_equity: float = 1.0, filt: str | None = None) -> dict:
    prep = {s: _prep(cs, filt) for s, cs in data.items() if len(cs) > ENTRY_N + ATR_N + 2}
    days = sorted({ts for p in prep.values() for ts in p["by_ts"]})
    eq = start_equity
    pos: dict[str, dict] = {}            # символ → позиция
    pending_exit: set[str] = set()
    pending_entry: dict[str, str] = {}   # символ → сторона (вход на открытии)
    curve, trades = [], []
    skipped_margin = skipped_cap = 0
    max_conc = max_same = 0
    conc_sum = 0
    expo_max = 0.0
    dir_risk_max = 0.0       # открытый риск (на входе) в одну сторону / капитал

    def close_pos(sym, px, ts):
        nonlocal eq
        p = pos.pop(sym)
        move = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
        pnl = p["notional"] * move - p["notional"] * cost_fn(sym) / 100
        eq += pnl - p["mtm"]            # mtm уже в капитале — заменить на итог
        trades.append({"sym": sym, "side": p["side"], "r": pnl / p["risk_usd"] if p["risk_usd"] else 0.0,
                       "pnl_frac": pnl / p["eq_at_entry"], "ts": ts})

    for ts in days:
        # 1) открытие: выходы по сигналу прошлого дня, затем входы
        for sym in list(pending_exit):
            p = prep[sym]
            i = p["by_ts"].get(ts)
            if sym in pos and i is not None:
                close_pos(sym, float(p["cs"][i][1]), ts)
        pending_exit.clear()
        for sym, side in list(pending_entry.items()):
            p = prep[sym]
            i = p["by_ts"].get(ts)
            if i is None or sym in pos or side not in sides or not p["atr"][i - 1]:
                continue
            entry = float(p["cs"][i][1])
            stop_dist = STOP_ATR * p["atr"][i - 1]
            risk_usd = risk * eq
            notional = risk_usd / (stop_dist / entry)
            gross = sum(x["notional"] for x in pos.values())
            if gross + notional > LEVERAGE * eq:
                skipped_margin += 1
                continue
            if dir_cap is not None:
                open_risk = sum(x["risk_usd"] for x in pos.values() if x["side"] == side)
                if open_risk + risk_usd > dir_cap * eq + 1e-12:
                    skipped_cap += 1
                    continue
            stop = entry - stop_dist if side == "long" else entry + stop_dist
            pos[sym] = {"side": side, "entry": entry, "stop": stop, "notional": notional,
                        "risk_usd": risk_usd, "eq_at_entry": eq, "mtm": 0.0}
        pending_entry.clear()
        # 2) день: стопы, funding, переоценка
        for sym in list(pos):
            p = prep[sym]
            i = p["by_ts"].get(ts)
            if i is None:
                continue
            o, h, l, c = (float(x) for x in p["cs"][i][1:5])
            ps = pos[sym]
            if ps["side"] == "long" and l <= ps["stop"]:
                close_pos(sym, min(o, ps["stop"]), ts)
                continue
            if ps["side"] == "short" and h >= ps["stop"]:
                close_pos(sym, max(o, ps["stop"]), ts)
                continue
            if ps["side"] == "long":
                eq -= ps["notional"] * FUNDING_PER_DAY_PCT / 100
            move = (c - ps["entry"]) / ps["entry"] if ps["side"] == "long" else (ps["entry"] - c) / ps["entry"]
            new_mtm = ps["notional"] * move
            eq += new_mtm - ps["mtm"]
            ps["mtm"] = new_mtm
        # 3) закрытие дня: сигналы на завтра
        for sym, p in prep.items():
            i = p["by_ts"].get(ts)
            if i is None:
                continue
            if sym in pos:
                side = pos[sym]["side"]
                if (side == "long" and i in p["ex_long"]) or (side == "short" and i in p["ex_short"]):
                    pending_exit.add(sym)
                    opp = p["sig"].get(i)
                    if opp and opp != side:
                        pending_entry[sym] = opp
            elif i in p["sig"]:
                pending_entry[sym] = p["sig"][i]
        n = len(pos)
        max_conc = max(max_conc, n)
        conc_sum += n
        max_same = max(max_same, sum(1 for x in pos.values() if x["side"] == "long"),
                       sum(1 for x in pos.values() if x["side"] == "short"))
        if eq > 0:
            expo_max = max(expo_max, sum(x["notional"] for x in pos.values()) / eq)
            for sd in ("long", "short"):
                dir_risk_max = max(dir_risk_max, sum(x["risk_usd"] for x in pos.values() if x["side"] == sd) / eq)
        curve.append((ts, eq))
        if eq <= 0:
            break
    return {"curve": curve, "trades": trades, "skipped_margin": skipped_margin, "skipped_dir_cap": skipped_cap,
            "max_concurrent": max_conc, "avg_concurrent": round(conc_sum / max(1, len(curve)), 2),
            "max_same_direction": max_same, "max_notional_to_equity": round(expo_max, 2),
            "max_open_risk_one_direction": round(dir_risk_max, 4)}


def _metrics(curve: list) -> dict:
    if len(curve) < 30:
        return {}
    eq0, eq1 = curve[0][1], curve[-1][1]
    years = (curve[-1][0] - curve[0][0]) / DAY_MS / 365.25
    cagr = (eq1 / eq0) ** (1 / years) - 1 if eq1 > 0 and years > 0 else -1.0
    peak, dd, dd_len, cur_len, max_len = eq0, 0.0, 0, 0, 0
    for _, e in curve:
        if e >= peak:
            peak, cur_len = e, 0
        else:
            cur_len += 1
            max_len = max(max_len, cur_len)
        dd = min(dd, e / peak - 1)
    rets = [curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve)) if curve[i - 1][1] > 0]
    sd = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / len(rets)) ** 0.5 if rets else 0
    sharpe = (sum(rets) / len(rets)) / sd * math.sqrt(365) if sd else None
    by_year, by_month = {}, {}
    for ts, e in curve:
        d = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        by_year.setdefault(d.year, [e, e])[1] = e
        by_month.setdefault((d.year, d.month), [e, e])[1] = e
    # доход года: от конца прошлого года
    yr, prev = {}, eq0
    for y in sorted(by_year):
        yr[y] = round(by_year[y][1] / prev - 1, 3)
        prev = by_year[y][1]
    mo, prev = [], eq0
    for k in sorted(by_month):
        mo.append(by_month[k][1] / prev - 1)
        prev = by_month[k][1]
    return {"cagr": round(cagr, 3), "max_drawdown": round(dd, 3), "longest_underwater_days": max_len,
            "mar": round(cagr / abs(dd), 2) if dd < 0 else None, "sharpe": round(sharpe, 2) if sharpe else None,
            "worst_month": round(min(mo), 3) if mo else None, "best_month": round(max(mo), 3) if mo else None,
            "by_year": yr, "final_multiple": round(eq1 / eq0, 2)}


def run(data: dict[str, list], cost_fn) -> dict:
    out = {"rule": f"Дончиан {ENTRY_N}/{EXIT_N} 1d, стоп {STOP_ATR} ATR{ATR_N}, плечо до {LEVERAGE:g}, "
                   f"funding лонгу {FUNDING_PER_DAY_PCT}%/сут", "variants": {}}
    for sides_name, sides in (("both", ("long", "short")), ("long_only", ("long",))):
        for risk in RISKS:
            for cap in DIR_CAPS:
                res = simulate(data, risk=risk, dir_cap=cap, cost_fn=cost_fn, sides=sides)
                curve = res["curve"]
                h = len(curve) // 2
                key = f"{sides_name}.risk{risk * 100:g}%.cap{'none' if cap is None else f'{cap * 100:g}%'}"
                out["variants"][key] = {
                    **_metrics(curve),
                    "halves": [_metrics(curve[:h + 1]), _metrics(curve[h:])],
                    "trades": len(res["trades"]),
                    **{k: v for k, v in res.items() if k not in ("curve", "trades")},
                }
                for half in out["variants"][key]["halves"]:
                    half.pop("by_year", None)
    out["data_span"] = {s: [datetime.fromtimestamp(cs[0][0] / 1000, tz=timezone.utc).date().isoformat(),
                            datetime.fromtimestamp(cs[-1][0] / 1000, tz=timezone.utc).date().isoformat(), len(cs)]
                        for s, cs in data.items() if cs}
    return out


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_LOCK = threading.Lock()


def _worker(days: float, symbols: list[str]) -> None:
    from services import candle_store, trade_costs
    try:
        data = {}
        for idx, sym in enumerate(symbols):
            with _LOCK:
                _STATE["progress"] = f"{idx}/{len(symbols)} {sym}"
            d, cs = days, []
            while d >= 120:
                cs = candle_store.get(sym, tf="1d", days=d, max_pages=1500)
                if len(cs) >= d * 0.5:
                    break
                candle_store.forget(sym, "1d")
                d *= 0.8
            if cs:
                data[sym] = cs
        with _LOCK:
            _STATE["progress"] = "simulating"
        result = run(data, lambda s: float(trade_costs.round_trip_cost_pct(s)))
        with _LOCK:
            _STATE.update({"status": "done", "result": result, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "error": str(exc)[:500]})


def start_or_get(days: float = 3000.0, refresh: bool = False) -> dict:
    from services.indicators import universe_symbols as _symbols

    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        fresh = time.time() - float(st.get("finished_at") or 0) < 600
        if st.get("status") == "done" and (not refresh or fresh) and st.get("days") == days:
            return {"status": "done", "days": days, **st["result"]}
        if st.get("status") == "error" and not refresh:
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        syms = _symbols()
        _STATE.clear()
        _STATE.update({"status": "running", "days": days, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(days, syms), daemon=True).start()
    return {"status": "computing", "progress": "0", "note": "дневки уже в кэше — обычно 1–3 минуты"}
