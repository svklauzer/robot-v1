"""Дончиан 20/10 на любом таймфрейме — проверка до денег (#donchian-universal-2026-12-10).

Вопрос: даёт ли то же правило перевес после издержек на W1, D1, H4, H1, M15,
M5 — и с фильтрами из таблицы владельца там, где таблица их советует.

Задано ДО замера и не подгоняется под результат:
  — правило: как в htf_trend_test (Дончиан 20/10 в барах таймфрейма, вход по
    открытию следующего бара, стоп 2 ATR(20), выход по каналу 10 против
    позиции, издержки круга, funding лонгу 0.03%/сут, шорту 0); контроль —
    случайный вход той же стороны с теми же выходами; соседи 10/5, 30/15, 55/20;
  — варианты (donchian_engine.VARIANTS_BY_TF): везде — без фильтра; H1/H4 —
    плюс EMA200 (лонг выше, шорт ниже) и ADX(14) ≥ 20; M5/M15 — плюс часы
    ликвидности 12–21 UTC. На D1 SMA200/ADX/объём отвергнуты 07.12;
  — история: W1/D1 до 3000 дней, H4 1500, H1 730, M15 240, M5 120 (молодая
    монета — сколько есть);
  — вердикт — правило donchian_universe (все условия), отдельно на группу
    символов base (исходные) и ext (расширение): ≥10 символов и ≥150 сделок;
    правило − контроль ≥ +0.20R в обеих половинах; средний R > 0 в обеих;
    ≥60% символов в плюсе; соседи выше контроля.

Вердикт пишется в книгу таймфрейма вместе со списком символов, на которых
он измерен, и решает, какие ячейки (таймфрейм, группа, вариант) могут идти
в деньги (services/donchian_live.py): выше бумаги — только эти символы. Отбирать
из группы «лучшие символы» по этому же замеру нельзя — это подгонка. Чем
больше вариантов, тем выше шанс случайного accept: поэтому их три на
таймфрейм, заданы таблицей, а не перебором.
"""
from __future__ import annotations

import random
import threading
import time
from datetime import datetime, timezone

from services import donchian_engine as E
from services import donchian_universe as U
from services import htf_trend_test as H

DAYS = {"1w": 3000.0, "1d": 3000.0, "4h": 1500.0, "1h": 730.0, "15m": 240.0, "5m": 120.0}
PARAMS = [H.SYSTEMS["donchian"]["primary"]] + list(H.SYSTEMS["donchian"]["neighbors"])
ATR_N = H.SYSTEMS["donchian"]["atr_n"]


def _seed(sym: str, tf: str, variant: str, params: tuple) -> str:
    # D1 без фильтра — тот же сид, что у htf_trend_test: контроль совпадает
    # с замером 07.12 сделка в сделку.
    if tf == "1d" and variant == "none":
        return f"{sym}:donchian:{params}"
    return f"{sym}:donchian:{tf}:{variant}:{params}"


def symbol_trades(sym: str, cs: list, params: tuple, *, tf: str, variant: str, cost: float,
                  with_control: bool = True) -> list[dict]:
    """Сделки правила и контроля по символу (выход по каналу — правило книги)."""
    from services.vol_trend_test import atr

    tf_ms = E.TF_MS[tf]
    bar_days = tf_ms / E.DAY_MS
    a = atr(cs, ATR_N)
    sigs = H.donchian_signals(cs, params[0])
    if variant != "none":
        ind = E.variant_indicators(cs, variant)
        sigs = [(i0, sd) for i0, sd in sigs if E.variant_pass(variant, ind, cs, i0 - 1, sd, tf_ms)]
    chan = H._channel_exit_fn("donchian", cs, params[1])
    rnd = random.Random(_seed(sym, tf, variant, params))
    trades: list[dict] = []
    busy_until = {"long": -1, "short": -1}
    for i0, side in sigs:
        if i0 <= busy_until[side] or i0 >= len(cs) or not a[i0 - 1]:
            continue
        entry = float(cs[i0][1])
        risk = H.STOP_ATR * a[i0 - 1] / entry * 100
        res = H.simulate(cs, i0, side, risk_pct=risk, atr_abs=a[i0 - 1], exit_kind="channel",
                         channel_exit=chan, cost_pct=cost, bar_days=bar_days)
        if res is None:
            continue
        busy_until[side] = res["exit_j"]
        ts = int(cs[i0][0])
        trades.append({"sym": sym, "side": side, "exit": "channel", "kind": "rule", "ts": ts,
                       "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year, **res})
        if with_control:
            lo = max(ATR_N + 2, 1)
            if len(cs) - 2 <= lo:
                continue
            k = rnd.randrange(lo, len(cs) - 2)
            if a[k - 1]:
                e2 = float(cs[k][1])
                r2 = H.simulate(cs, k, side, risk_pct=H.STOP_ATR * a[k - 1] / e2 * 100, atr_abs=a[k - 1],
                                exit_kind="channel", channel_exit=chan, cost_pct=cost, bar_days=bar_days)
                if r2:
                    t2 = int(cs[k][0])
                    trades.append({"sym": sym, "side": side, "exit": "channel", "kind": "control", "ts": t2,
                                   "year": datetime.fromtimestamp(t2 / 1000, tz=timezone.utc).year, **r2})
    return trades


def cell_result(acc: dict, spans: dict, tf: str) -> dict:
    """Сводка ячейки в формате htf_trend_test._result — его читает вердикт."""
    prim = PARAMS[0]
    nb = {}
    for p in PARAMS[1:]:
        s = H.summarize(acc.get(p, []), detail=False)
        nb["/".join(map(str, p))] = {k: {"rule": v["rule"].get("avg_r"), "control": v["control"].get("avg_r"),
                                         "n": v["rule"].get("n")} for k, v in s.items()}
    return {"system": "donchian", "tf": tf, "primary": "/".join(map(str, prim)),
            "groups": H.summarize(acc.get(prim, [])), "neighbors": nb, "data_span": spans}


def evaluate(data: dict[str, list], *, tf: str, cost_fn, groups: dict[str, list[str]]) -> dict:
    """Чистая функция: вердикты по (группа, вариант) на готовых свечах."""
    out: dict = {}
    for variant in E.VARIANTS_BY_TF[tf]:
        for group, syms in groups.items():
            acc = {p: [] for p in PARAMS}
            spans = {}
            for sym in syms:
                cs = data.get(sym) or []
                if not cs:
                    continue
                spans[sym] = H._span(cs)
                for p in PARAMS:
                    acc[p] += symbol_trades(sym, cs, p, tf=tf, variant=variant, cost=float(cost_fn(sym)))
            res = cell_result(acc, spans, tf)
            out.setdefault(group, {})[variant] = {"verdict": U.verdict(res), "summary": _brief(res)}
    return out


def _brief(res: dict) -> dict:
    """Короткая сводка для ответа: основное правило по сторонам и половинам."""
    g = res.get("groups") or {}
    out = {}
    for key in ("both.channel", "long.channel", "short.channel"):
        v = g.get(key) or {}
        out[key] = {"rule": v.get("rule"), "control": v.get("control"), "halves": v.get("halves"),
                    "rule_minus_control_halves": v.get("rule_minus_control_halves"),
                    "symbols_positive": v.get("symbols_positive"), "by_year": v.get("by_year"),
                    "curve": v.get("curve")}
    out["neighbors"] = res.get("neighbors")
    out["symbols"] = len(res.get("data_span") or {})
    return out


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULTS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _groups() -> dict[str, list[str]]:
    base = E._base_symbols()
    ext = [s for s in E._split(getattr(E.settings, "DONCHIAN_EXTRA_SYMBOLS", "")) if s not in base]
    return {"base": base, "ext": ext}


def _load(sym: str, tf: str, days: float) -> list:
    """История символа. Монета моложе окна: первая страница биржи пустая и
    пейджер стоит — окно сокращается на 20%, пока не дойдёт до истории; как в
    htf_trend_test/donchian_universe — до 120 дней (у M15/M5 окно и так
    короче). (#tf-test-young-coins-2026-12-10) Прежде сжатие останавливалось
    на 30% окна (900 дней у D1), и монеты моложе — HYPE, PI, ZEC, CHIP, ENA —
    выпадали из замера с «0 баров»."""
    from services import candle_store

    bars_per_day = E.DAY_MS / E.TF_MS[tf]
    d, cs = days, []
    floor = min(120.0, days * 0.3)
    while d >= floor:
        need = d * bars_per_day
        cs = candle_store.get(sym, tf=tf, days=d, max_pages=int(need / 100) + 20)
        if len(cs) >= need * 0.5:
            break
        candle_store.forget(sym, tf)       # монета моложе окна — укорачиваем
        d *= 0.8
    return cs


def _worker(tf: str) -> None:
    from services import candle_store, tp_reachability

    groups = _groups()
    cost_fn = lambda s: float(tp_reachability.round_trip_cost_pct(s))  # noqa: E731
    try:
        acc: dict = {}        # (группа, вариант, параметры) → сделки
        spans: dict = {}
        errors: dict = {}
        syms = [(g, s) for g, ss in groups.items() for s in ss]
        for idx, (group, sym) in enumerate(syms):
            with _LOCK:
                _STATE["progress"] = f"{idx}/{len(syms)} {sym}"
            try:
                cs = _load(sym, tf, DAYS[tf])
            except Exception as exc:  # noqa: BLE001
                errors[sym] = str(exc)[:200]
                continue
            if len(cs) < 150:
                errors[sym] = f"мало истории: {len(cs)} баров {tf}"
                candle_store.forget(sym, tf)
                continue
            spans.setdefault(group, {})[sym] = H._span(cs)
            cost = cost_fn(sym)
            for variant in E.VARIANTS_BY_TF[tf]:
                for p in PARAMS:
                    acc.setdefault((group, variant, p), []).extend(
                        symbol_trades(sym, cs, p, tf=tf, variant=variant, cost=cost))
            candle_store.forget(sym, tf)   # память: держим сделки, а не свечи
        verdicts: dict = {}
        for group in groups:
            for variant in E.VARIANTS_BY_TF[tf]:
                cell = {p: acc.get((group, variant, p), []) for p in PARAMS}
                res = cell_result(cell, spans.get(group, {}), tf)
                v = U.verdict(res)
                covered = sorted(spans.get(group, {}))
                verdicts.setdefault(group, {})[variant] = {"verdict": v, "summary": _brief(res),
                                                           "symbols": covered}
                try:
                    E.get_book(tf).record_validation(group, variant, v, symbols=covered)
                except Exception as exc:  # noqa: BLE001
                    errors[f"record:{group}:{variant}"] = str(exc)[:200]
        result = {"tf": tf, "rule": E.rule_params(), "days": DAYS[tf], "verdicts": verdicts, "errors": errors,
                  "verdict_rule": {"min_symbols": U.MIN_SYMBOLS, "min_trades": U.MIN_TRADES,
                                   "min_edge_r": U.MIN_EDGE_R, "min_positive_share": U.MIN_POSITIVE_SHARE},
                  "variants": list(E.VARIANTS_BY_TF[tf]), "finished_at": time.time()}
        with _LOCK:
            _RESULTS[tf] = result
            _STATE.update({"status": "done", "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "tf": None, "error": f"{tf}: {str(exc)[:500]}"})


def _stored(tf: str) -> dict | None:
    """Вердикты из книги (переживают рестарт), если прогона в памяти нет."""
    try:
        book = E.get_book(tf)
    except Exception:  # noqa: BLE001
        return None
    if not book.validation:
        return None
    return {"tf": tf, "stored": True, "validation": book.validation,
            "note": "вердикты из книги; refresh=true — пересчитать"}


def start_or_get(tf: str, refresh: bool = False) -> dict:
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            if st.get("tf") == tf:
                return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                        "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
            return {"status": "busy", "running_tf": st.get("tf"), "progress": st.get("progress"),
                    "note": "одновременно считается один таймфрейм — повтори после него"}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{tf}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        res = _RESULTS.get(tf)
        if res and not refresh:
            return {"status": "done", **res}
        if not refresh:
            stored = _stored(tf)
            if stored:
                return {"status": "done", **stored}
        _STATE.clear()
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(tf,), daemon=True).start()
    hint = {"1w": "минуты", "1d": "1–3 минуты", "4h": "~10–20 минут", "1h": "~20–40 минут",
            "15m": "~40–60 минут", "5m": "~60–90 минут"}[tf]
    return {"status": "computing", "tf": tf, "progress": "0",
            "note": f"качается история {tf} по {sum(len(v) for v in _groups().values())} символам — {hint}; "
                    f"опрашивай без refresh"}
