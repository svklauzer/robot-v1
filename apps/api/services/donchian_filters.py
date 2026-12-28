"""Фильтры боковика для Дончиана 20/10 (#donchian-filters-2026-12-07).

Минус Дончиана — ложные пробои во флэте. Классические лекарства заданы ДО
замера, ничего не подбирается:
  sma200 — лонг только при close > SMA200 дня, шорт только при close < SMA200;
  adx20  — ADX(14) дневки ≥ 20 на баре пробоя;
  volume — объём дня пробоя выше среднего за 20 прошлых дней.

Два уровня проверки, оба по половинам:
1. Сделки: те, что фильтр отсекает, должны быть хуже оставшихся (средний R)
   в ОБЕИХ половинах — иначе фильтр режет случайно.
2. Счёт: портфель с фильтром (риск 2 % и 0.5 %, обе стороны, без лимита) не
   хуже без фильтра по доходности к просадке (MAR) в обеих половинах — фильтр
   режет и будущих победителей, крупные тренды часто стартуют из боковика.

Фильтр принимается, только если выполнены оба пункта. Ничего не включает.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from services import donchian_portfolio as dp
from services import htf_trend_test as ht

DAY_MS = dp.DAY_MS
RISKS = (0.02, 0.005)


def _avg(v):
    return round(sum(v) / len(v), 3) if v else None


def trade_split(data: dict[str, list], cost_fn) -> dict:
    """Сделки Дончиана 20/10 (выход по каналу) — оставленные и отсечённые."""
    rows = []
    for sym, cs in data.items():
        ind = dp.indicators(cs)
        by_ts = {int(c[0]): i for i, c in enumerate(cs)}
        for t in ht.symbol_trades("donchian", sym, cs, ht.SYSTEMS["donchian"]["primary"],
                                  cost=float(cost_fn(sym)), with_control=False):
            if t["exit"] != "channel":
                continue
            i0 = by_ts.get(t["ts"])
            if i0 is None or i0 < 1:
                continue
            flags = {f: dp.filter_pass(f, ind, i0 - 1, t["side"]) for f in dp.FILTERS}
            rows.append({**t, "flags": flags})
    if not rows:
        return {}
    ts = sorted(r["ts"] for r in rows)
    cut = ts[len(ts) // 2]
    out = {"trades": len(rows), "all": {"avg_r": _avg([r["r"] for r in rows])}, "filters": {}}
    for f in dp.FILTERS:
        g = {}
        for name, sub in (("all", rows), ("first_half", [r for r in rows if r["ts"] < cut]),
                          ("second_half", [r for r in rows if r["ts"] >= cut])):
            kept = [r["r"] for r in sub if r["flags"][f]]
            cut_ = [r["r"] for r in sub if not r["flags"][f]]
            g[name] = {"kept_n": len(kept), "kept_avg_r": _avg(kept), "removed_n": len(cut_),
                       "removed_avg_r": _avg(cut_), "removed_share_of_total_r":
                       round(sum(cut_) / sum(r["r"] for r in sub), 3) if sum(r["r"] for r in sub) else None}
        g["by_side"] = {sd: {"kept_avg_r": _avg([r["r"] for r in rows if r["side"] == sd and r["flags"][f]]),
                             "removed_avg_r": _avg([r["r"] for r in rows if r["side"] == sd and not r["flags"][f]])}
                        for sd in ("long", "short")}
        g["by_year"] = {y: {"kept": _avg([r["r"] for r in rows if r["year"] == y and r["flags"][f]]),
                            "removed": _avg([r["r"] for r in rows if r["year"] == y and not r["flags"][f]])}
                        for y in sorted({r["year"] for r in rows})}
        g["removed_worse_both_halves"] = all(
            (g[h]["removed_avg_r"] is not None and g[h]["kept_avg_r"] is not None
             and g[h]["removed_avg_r"] < g[h]["kept_avg_r"]) for h in ("first_half", "second_half"))
        out["filters"][f] = g
    return out


def portfolio(data: dict[str, list], cost_fn) -> dict:
    out = {}
    for risk in RISKS:
        for f in (None,) + dp.FILTERS:
            res = dp.simulate(data, risk=risk, dir_cap=None, cost_fn=cost_fn, filt=f)
            c = res["curve"]
            h = len(c) // 2
            m, m1, m2 = dp._metrics(c), dp._metrics(c[:h + 1]), dp._metrics(c[h:])
            out[f"risk{risk * 100:g}%.{f or 'none'}"] = {
                "cagr": m.get("cagr"), "max_drawdown": m.get("max_drawdown"), "mar": m.get("mar"),
                "sharpe": m.get("sharpe"), "worst_month": m.get("worst_month"), "by_year": m.get("by_year"),
                "halves_mar": [m1.get("mar"), m2.get("mar")], "halves_cagr": [m1.get("cagr"), m2.get("cagr")],
                "halves_dd": [m1.get("max_drawdown"), m2.get("max_drawdown")],
                "trades": len(res["trades"]), "longest_underwater_days": m.get("longest_underwater_days")}
    for risk in RISKS:
        base = out[f"risk{risk * 100:g}%.none"]
        for f in dp.FILTERS:
            v = out[f"risk{risk * 100:g}%.{f}"]
            v["mar_not_worse_both_halves"] = all(
                a is not None and b is not None and a >= b for a, b in zip(v["halves_mar"], base["halves_mar"]))
    return out


def run(data: dict[str, list], cost_fn) -> dict:
    tr = trade_split(data, cost_fn)
    pf = portfolio(data, cost_fn)
    verdict = {}
    for f in dp.FILTERS:
        a = tr.get("filters", {}).get(f, {}).get("removed_worse_both_halves", False)
        b = all(pf[f"risk{r * 100:g}%.{f}"]["mar_not_worse_both_halves"] for r in RISKS)
        verdict[f] = {"removes_losers_both_halves": a, "portfolio_not_worse_both_halves": b, "accept": a and b}
    return {"verdict": verdict, "trades": tr, "portfolio": pf,
            "data_span": {s: [datetime.fromtimestamp(cs[0][0] / 1000, tz=timezone.utc).date().isoformat(),
                              len(cs)] for s, cs in data.items() if cs}}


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
    return {"status": "computing", "progress": "0", "note": "дневки в кэше — обычно 1–2 минуты"}
