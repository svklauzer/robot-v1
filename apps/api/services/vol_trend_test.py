"""Продолжение тренда после всплеска волатильности — проверка на истории
(#vol-trend-test-2026-12-05).

Вопрос. На обвале 03–05.12 любой шорт выигрывал, любой лонг проигрывал, а
трендовые гейты (геометрия TP1/стоп в процентах) молчали. На всей прошлой
истории те же входы теряют −0.39R. Можно ли ЗАРАНЕЕ, по закрытым часовым
свечам, отличить «рынок в разгоне» от боковика, на котором шорты сливают?

Правило сформулировано до замера, а не подобрано:
    шорт: close_1h < EMA(n) и ATR%(14) ≥ k × медиана ATR% за 30 суток;
    лонг — зеркально. Основной вариант n=200, k=2.0; соседи 150/250 и 1.5/2.5
    считаются только как проверка устойчивости, а не как выбор лучшего.
Вход — в момент включения условия (было выключено ≥ 24 ч), по открытию
следующей свечи. Стоп как в системе: KAMA часовика ± TZ_STOP_KAMA_BUFFER_PCT,
пол TZ_STOP_MIN_DIST_PCT, потолок TZ_DISASTER_STOP_PCT; цена по неверную
сторону KAMA — входа нет (как в системе). Второй стоп — 2 ATR, для сверки.
Выходы: цель 1R / 2R / 3R; выход по закрытию за KAMA (как TZ-выход системы);
без выхода за горизонт — по закрытию. Стоп раньше цели внутри свечи.
R нетто издержек круга.

Контроль: те же выходы на входах при «обычной» волатильности (тот же тренд по
EMA, ATR% < k × медиана) — чтобы отделить эффект разгона от простого дрейфа
рынка (beta). Входы одного часа по разным символам — один рыночный эпизод:
обвалы коррелированы, независимых наблюдений меньше, чем сделок.

Ничего не включает и не меняет — только замер.
"""
from __future__ import annotations

import statistics
import threading
import time
from datetime import datetime, timezone

from core.config import settings

BAR_MS = 3_600_000
MEDIAN_BARS = 720            # 30 суток часовиков
REARM_BARS = 24              # условие было выключено ≥ 24 ч
HORIZON_BARS = 240           # 10 суток — дальше по закрытию
EPISODE_GAP_BARS = 48        # входы ближе 48 ч друг к другу (любой символ) — один эпизод

PRIMARY = (200, 2.0)
NEIGHBORS = [(150, 1.5), (150, 2.0), (150, 2.5), (200, 1.5), (200, 2.5), (250, 1.5), (250, 2.0), (250, 2.5)]
EXITS = ("t1r", "t2r", "t3r", "kama_exit")


# ── индикаторы (только по закрытым барам, без заглядывания) ─────────────────

def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < n:
        return out
    a = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e = a * values[i] + (1 - a) * e
        out[i] = e
    return out


def atr(candles: list, n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    trs = []
    for i, c in enumerate(candles):
        h, l = float(c[2]), float(c[3])
        pc = float(candles[i - 1][4]) if i else float(c[4])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) <= n:
        return out
    a = sum(trs[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(trs)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out


def rolling_median(values: list[float | None], window: int) -> list[float | None]:
    """Медиана предыдущих `window` значений (текущее не входит)."""
    out: list[float | None] = [None] * len(values)
    buf: list[float] = []
    import bisect

    hist: list[float | None] = []
    for i, v in enumerate(values):
        if len(buf) >= window // 2:
            out[i] = buf[len(buf) // 2]
        if v is not None:
            bisect.insort(buf, v)
            hist.append(v)
            if len(hist) > window:
                old = hist.pop(0)
                del buf[bisect.bisect_left(buf, old)]
    return out


def _kama(closes: list[float]) -> list[float | None]:
    from services.kama import kama_series

    return list(kama_series(closes))


# ── сделка ──────────────────────────────────────────────────────────────────

def _stop_kama(side: str, entry: float, kama: float | None) -> float | None:
    if kama is None:
        return None
    buf = float(getattr(settings, "TZ_STOP_KAMA_BUFFER_PCT", 0.5)) / 100.0
    level = kama * (1 - buf) if side == "long" else kama * (1 + buf)
    if (side == "long" and level >= entry) or (side == "short" and level <= entry):
        return None
    dist = abs(entry - level) / entry * 100
    floor = float(getattr(settings, "TZ_STOP_MIN_DIST_PCT", 0.30))
    cap = float(getattr(settings, "TZ_DISASTER_STOP_PCT", 5.0)) or 100.0
    return min(max(dist, floor), cap)


def simulate(candles: list, kamas: list, i0: int, *, side: str, risk_pct: float,
             cost_pct: float) -> dict[str, float] | None:
    """R по выходам; вход — открытие свечи i0. Стоп раньше цели внутри свечи."""
    end = min(i0 + HORIZON_BARS, len(candles))
    if i0 + 2 > end:
        return None
    entry = float(candles[i0][1])
    is_long = side == "long"
    buf = float(getattr(settings, "TZ_EXIT_KAMA_BUFFER_PCT", 0.5)) / 100.0

    def move_r(px: float) -> float:
        m = (px - entry) / entry * 100 if is_long else (entry - px) / entry * 100
        return max(m / risk_pct, -1.0)

    out: dict[str, float] = {}
    targets = {"t1r": 1.0, "t2r": 2.0, "t3r": 3.0}
    for j in range(i0, end):
        c = candles[j]
        hi, lo, cl = float(c[2]), float(c[3]), float(c[4])
        fav = (hi - entry) / entry * 100 if is_long else (entry - lo) / entry * 100
        adv = (entry - lo) / entry * 100 if is_long else (hi - entry) / entry * 100
        stopped = adv >= risk_pct
        for key, tgt in targets.items():
            if key in out:
                continue
            if stopped:
                out[key] = -1.0
            elif fav >= tgt * risk_pct:
                out[key] = tgt
        if "kama_exit" not in out:
            kv = kamas[j] if j < len(kamas) else None
            if stopped:
                out["kama_exit"] = -1.0
            elif kv is not None and ((is_long and cl < kv * (1 - buf)) or (not is_long and cl > kv * (1 + buf))):
                out["kama_exit"] = move_r(cl)
        if len(out) == 4:
            break
    last = float(candles[end - 1][4])
    for key in ("t1r", "t2r", "t3r", "kama_exit"):
        out.setdefault(key, move_r(last))
    cost_r = cost_pct / risk_pct
    return {k: v - cost_r for k, v in out.items()}


FADE_EXITS = ("t1r", "t2r", "t3r", "time24", "time72")


def simulate_fade(candles: list, i0: int, *, side: str, risk_pct: float,
                  cost_pct: float) -> dict[str, float] | None:
    """Обратная сделка: цели 1R/2R/3R и выход по времени (24 ч / 72 ч) при живом
    стопе. Стоп раньше цели внутри свечи."""
    end = min(i0 + 72, len(candles))
    if i0 + 72 > len(candles):
        return None
    entry = float(candles[i0][1])
    is_long = side == "long"

    def move_r(px: float) -> float:
        m = (px - entry) / entry * 100 if is_long else (entry - px) / entry * 100
        return max(m / risk_pct, -1.0)

    out: dict[str, float] = {}
    targets = {"t1r": 1.0, "t2r": 2.0, "t3r": 3.0}
    for j in range(i0, end):
        c = candles[j]
        hi, lo, cl = float(c[2]), float(c[3]), float(c[4])
        fav = (hi - entry) / entry * 100 if is_long else (entry - lo) / entry * 100
        adv = (entry - lo) / entry * 100 if is_long else (hi - entry) / entry * 100
        stopped = adv >= risk_pct
        for key, tgt in targets.items():
            if key not in out:
                if stopped:
                    out[key] = -1.0
                elif fav >= tgt * risk_pct:
                    out[key] = tgt
        for key, bars in (("time24", 24), ("time72", 72)):
            if key not in out:
                if stopped:
                    out[key] = -1.0
                elif j == i0 + bars - 1:
                    out[key] = move_r(cl)
        if len(out) == 5:
            break
    last = float(candles[end - 1][4])
    for key in FADE_EXITS:
        out.setdefault(key, move_r(last))
    cost_r = cost_pct / risk_pct
    return {k: v - cost_r for k, v in out.items()}


def symbol_trades_fade(sym: str, cs: list, *, n_ema: int, k: float, cost: float,
                       with_control: bool = True) -> list[dict]:
    """Тот же триггер, сделка против движения, стоп 2 ATR."""
    if len(cs) < max(n_ema, MEDIAN_BARS) + 50:
        return []
    a = atr(cs)
    flip = {"long": "short", "short": "long"}
    trades = []
    for ev in entries(cs, n_ema=n_ema, k=k):
        if ev["kind"] == "control" and not with_control:
            continue
        i0 = ev["i"]
        if not a[i0 - 1]:
            continue
        entry = float(cs[i0][1])
        side = flip[ev["side"]]
        risk = 2 * a[i0 - 1] / entry * 100
        r = simulate_fade(cs, i0, side=side, risk_pct=risk, cost_pct=cost)
        if r is None:
            continue
        ts = int(cs[i0][0])
        trades.append({"sym": sym, "side": side, "kind": ev["kind"], "stop": "atr2",
                       "ts": ts, "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year,
                       "risk_pct": risk, **r})
    return trades


# ── входы ───────────────────────────────────────────────────────────────────

def entries(candles: list, *, n_ema: int, k: float) -> list[dict]:
    """Включения условия «тренд + разгон» и контрольные входы (тот же тренд,
    обычная волатильность) — по закрытому бару i, вход на открытии i+1."""
    closes = [float(c[4]) for c in candles]
    e = ema(closes, n_ema)
    a = atr(candles)
    apct = [None if (a[i] is None or not closes[i]) else a[i] / closes[i] * 100 for i in range(len(closes))]
    med = rolling_median(apct, MEDIAN_BARS)
    out = []
    off_run = {"short": REARM_BARS, "long": REARM_BARS}
    ctrl_last = {"short": -10**9, "long": -10**9}
    for i in range(len(candles) - 1):
        if e[i] is None or apct[i] is None or med[i] is None or med[i] <= 0:
            continue
        ratio = apct[i] / med[i]
        for side in ("short", "long"):
            trend = closes[i] < e[i] if side == "short" else closes[i] > e[i]
            hot = trend and ratio >= k
            if hot and off_run[side] >= REARM_BARS:
                out.append({"i": i + 1, "side": side, "kind": "surge", "ratio": ratio,
                            "atr_pct": apct[i]})
            if trend and ratio < k and i - ctrl_last[side] >= REARM_BARS:
                out.append({"i": i + 1, "side": side, "kind": "control", "ratio": ratio,
                            "atr_pct": apct[i]})
                ctrl_last[side] = i
            off_run[side] = 0 if hot else off_run[side] + 1
    return out


def _avg(v):
    return round(sum(v) / len(v), 3) if v else None


def _summ(trades: list[dict], exit_key: str) -> dict:
    v = [t[exit_key] for t in trades]
    return {"n": len(v), "avg_r": _avg(v),
            "win_share": round(sum(1 for x in v if x > 0) / len(v), 3) if v else None}


def _episodes(trades: list[dict]) -> int:
    ts = sorted(t["ts"] for t in trades)
    n, last = 0, None
    for t in ts:
        if last is None or t - last > EPISODE_GAP_BARS * BAR_MS:
            n += 1
        last = t
    return n


def symbol_trades(sym: str, cs: list, *, n_ema: int, k: float, cost: float,
                  with_control: bool = True) -> list[dict]:
    """Сделки одного символа: всплеск и (по желанию) контроль, два вида стопа."""
    if len(cs) < max(n_ema, MEDIAN_BARS) + 50:
        return []
    closes = [float(c[4]) for c in cs]
    kamas = _kama(closes)
    a = atr(cs)
    trades = []
    for ev in entries(cs, n_ema=n_ema, k=k):
        if ev["kind"] == "control" and not with_control:
            continue
        i0 = ev["i"]
        if i0 + HORIZON_BARS > len(cs):
            continue  # горизонт не прошёл
        entry = float(cs[i0][1])
        for stop_kind in ("kama", "atr2"):
            if stop_kind == "kama":
                risk = _stop_kama(ev["side"], entry, kamas[i0 - 1])
            else:
                risk = (2 * a[i0 - 1] / entry * 100) if a[i0 - 1] else None
            if not risk:
                continue
            r = simulate(cs, kamas, i0, side=ev["side"], risk_pct=risk, cost_pct=cost)
            if r is None:
                continue
            ts = int(cs[i0][0])
            trades.append({"sym": sym, "side": ev["side"], "kind": ev["kind"], "stop": stop_kind,
                           "ts": ts, "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year,
                           "risk_pct": risk, **r})
    return trades


def summarize(trades: list[dict], *, n_ema: int, k: float, detail: bool = True,
              exits=EXITS, stops=("kama", "atr2")) -> dict:
    out: dict = {"n_ema": n_ema, "k": k, "groups": {}}
    if not trades:
        return out
    surge_ts = sorted(t["ts"] for t in trades if t["kind"] == "surge")
    cut = surge_ts[len(surge_ts) // 2] if surge_ts else None
    for side in ("short", "long"):
        for stop_kind in stops:
            sub = [t for t in trades if t["side"] == side and t["stop"] == stop_kind]
            surge = [t for t in sub if t["kind"] == "surge"]
            ctrl = [t for t in sub if t["kind"] == "control"]
            g: dict = {"surge": {x: _summ(surge, x) for x in exits},
                       "control": {x: _summ(ctrl, x) for x in exits},
                       "market_episodes": _episodes(surge),
                       "median_risk_pct": round(statistics.median(t["risk_pct"] for t in surge), 3) if surge else None}
            if detail and surge:
                g["halves"] = {
                    "first": {x: _summ([t for t in surge if t["ts"] < cut], x) for x in exits},
                    "second": {x: _summ([t for t in surge if t["ts"] >= cut], x) for x in exits},
                }
                g["by_year"] = {y: {x: _avg([t[x] for t in surge if t["year"] == y]) for x in exits}
                                | {"n": sum(1 for t in surge if t["year"] == y)}
                                for y in sorted({t["year"] for t in surge})}
                by_sym = {}
                for s in sorted({t["sym"] for t in surge}):
                    v = [t for t in surge if t["sym"] == s]
                    by_sym[s] = {"n": len(v), **{x: _avg([t[x] for t in v]) for x in exits}}
                g["by_symbol"] = by_sym
                g["symbols_positive"] = {x: f"{sum(1 for s in by_sym.values() if (s[x] or 0) > 0)}/{len(by_sym)}"
                                         for x in exits}
            out["groups"][f"{side}.{stop_kind}"] = g
    if cut:
        out["split_at"] = datetime.fromtimestamp(cut / 1000, tz=timezone.utc).isoformat()
    return out


def _cost_fn(cost_fn):
    if cost_fn is None:
        from services import tp_reachability

        return tp_reachability.round_trip_cost_pct
    return cost_fn


def evaluate(data: dict[str, list], *, n_ema: int, k: float, cost_fn=None,
             detail: bool = True) -> dict:
    """data: символ → часовые свечи [ts, o, h, l, c, v] по возрастанию."""
    cf = _cost_fn(cost_fn)
    trades = []
    for sym, cs in data.items():
        trades += symbol_trades(sym, cs, n_ema=n_ema, k=k, cost=float(cf(sym)), with_control=True)
    return summarize(trades, n_ema=n_ema, k=k, detail=detail)


def _neighbors_view(res: dict, exits=EXITS) -> dict:
    return {g: {"n": v["surge"][exits[0]]["n"], "episodes": v["market_episodes"],
                **{x: v["surge"][x]["avg_r"] for x in exits}}
            for g, v in res["groups"].items()}


def _span(cs: list) -> list:
    return [datetime.fromtimestamp(cs[0][0] / 1000, tz=timezone.utc).date().isoformat(),
            datetime.fromtimestamp(cs[-1][0] / 1000, tz=timezone.utc).date().isoformat(), len(cs)]


FADE_RULE = ("fade: тот же триггер (close против EMA и ATR%14 ≥ k×медиана 30д), сделка ПРОТИВ "
             "движения, стоп 2 ATR, цели 1/2/3R и выход по времени 24/72 ч; control: то же при обычной волатильности")
RULE = ("surge: close<EMA (short) / >EMA (long) и ATR%14 ≥ k×медиана 30д; "
        "control: тот же тренд при ATR% < k×медиана")


def run(data: dict[str, list], cost_fn=None) -> dict:
    """Основной вариант подробно + соседи коротко (устойчивость, не выбор)."""
    cf = _cost_fn(cost_fn)
    acc = {cfg: [] for cfg in [PRIMARY] + NEIGHBORS}
    for sym, cs in data.items():
        for cfg in acc:
            acc[cfg] += symbol_trades(sym, cs, n_ema=cfg[0], k=cfg[1], cost=float(cf(sym)),
                                      with_control=cfg == PRIMARY)
    return {"primary": summarize(acc[PRIMARY], n_ema=PRIMARY[0], k=PRIMARY[1]),
            "neighbors": {f"ema{n}_k{k}": _neighbors_view(summarize(acc[(n, k)], n_ema=n, k=k, detail=False))
                          for n, k in NEIGHBORS},
            "data_span": {s: _span(cs) for s, cs in data.items() if cs}, "rule": RULE}


# ── фоновый прогон на сервере ───────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_LOCK = threading.Lock()


def _symbols() -> list[str]:
    raw = str(getattr(settings, "OKX_SYMBOLS", "") or getattr(settings, "HTX_SYMBOLS", "") or "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _worker(days: float, symbols: list[str], mode: str = "trend") -> None:
    from services import candle_store, tp_reachability

    acc = {cfg: [] for cfg in [PRIMARY] + NEIGHBORS}
    spans, errors = {}, {}
    try:
        for idx, sym in enumerate(symbols):
            with _LOCK:
                _STATE.update({"progress": f"{idx}/{len(symbols)} {sym}"})
            cs = []
            try:
                # монета моложе окна: первая страница пустая и пейджер стоит —
                # сокращаем окно, пока история не найдётся
                d = days
                while d >= 90:
                    cs = candle_store.get(sym, tf="1h", days=d, max_pages=1500)
                    if len(cs) >= d * 24 * 0.5:
                        break
                    candle_store.forget(sym, "1h")
                    d /= 2
            except Exception as exc:  # noqa: BLE001 — лимит/нет символа: идём дальше
                errors[sym] = str(exc)[:200]
                continue
            if cs:
                spans[sym] = _span(cs)
            cost = float(tp_reachability.round_trip_cost_pct(sym))
            fn = symbol_trades_fade if mode == "fade" else symbol_trades
            for cfg in acc:
                acc[cfg] += fn(sym, cs, n_ema=cfg[0], k=cfg[1], cost=cost,
                               with_control=cfg == PRIMARY)
            candle_store.forget(sym, "1h")   # память: свечи символа больше не нужны
            del cs
        kw = {"exits": FADE_EXITS, "stops": ("atr2",)} if mode == "fade" else {}
        result = {"mode": mode,
                  "primary": summarize(acc[PRIMARY], n_ema=PRIMARY[0], k=PRIMARY[1], **kw),
                  "neighbors": {f"ema{n}_k{k}": _neighbors_view(
                      summarize(acc[(n, k)], n_ema=n, k=k, detail=False, **kw), kw.get("exits", EXITS))
                      for n, k in NEIGHBORS},
                  "data_span": spans, "rule": FADE_RULE if mode == "fade" else RULE, "errors": errors}
        with _LOCK:
            _STATE.update({"status": "done", "result": result, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "error": str(exc)[:500]})


def start_or_get(days: float = 1300.0, symbols: list[str] | None = None, refresh: bool = False,
                 mode: str = "trend") -> dict:
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time())), "mode": st.get("mode"), "progress": st.get("progress"),
                    "started_at": st.get("started_at")}
        # refresh перезапускает только результат старше 10 минут: опрос с
        # refresh=true иначе бесконечно запускал расчёт заново
        fresh = time.time() - float(st.get("finished_at") or 0) < 600
        if (st.get("status") == "done" and (not refresh or fresh) and st.get("days") == days
                and st.get("mode", "trend") == mode):
            return {"status": "done", "days": days, **st["result"]}
        if st.get("status") == "error" and not refresh and st.get("mode", "trend") == mode:
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        syms = symbols or _symbols()
        _STATE.clear()
        _STATE.update({"status": "running", "days": days, "mode": mode, "started_at": time.time(),
                       "progress": "0"})
    threading.Thread(target=_worker, args=(days, syms, mode), daemon=True).start()
    return {"status": "computing", "mode": mode, "progress": "0",
            "note": "история часовиков качается страницами; повтори запрос через несколько минут"}
