"""(#donchian-wfo-2026-12-16, #donchian-atrail-2026-12-16) Подбор настроек
Дончиана под таймфрейм: сетка со ступенчатым трейлингом, стороны раздельно,
walk-forward без заглядывания вперёд, контроль из многих случайных входов,
пороги вердикта по ТФ, применение в книге и перестановка стопа на бирже.

Сетка, правило отбора и пороги заданы вне тестов; тесты проверяют процедуру
и то, что книга торгует тем же, что мерил подбор, — а не «выгодность» чисел.
Пороги вердикта в тестах задаются через monkeypatch, а не берутся из модуля."""
from __future__ import annotations

import math
import random
import time
from datetime import datetime, timezone

import pytest

from core.config import settings
from services import donchian_engine as de
from services import donchian_live as dl
from services import donchian_tf_test as tt
from services import donchian_universe as U
from services import donchian_wfo as W
from services import htf_trend_test as H

DAY = de.DAY_MS
H4 = de.TF_MS["4h"]
T0 = 1_600_000_000_000 // DAY * DAY


def _walk(n, seed, step=DAY, start=T0, vol=0.025):
    """Цена с чередой трендов: есть пробои, выходы и развороты."""
    rnd = random.Random(seed)
    px, out, drift = 100.0, [], 0.0
    for i in range(n):
        if i % 60 == 0:
            drift = rnd.gauss(0, 0.006)
        o = px
        c = max(1.0, o * math.exp(drift + rnd.gauss(0, vol)))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 3)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, vol / 3)))
        out.append([start + i * step, o, h, l, c, 1.0])
        px = c
    return out


def _ms(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


# ── сетка и выходы ──────────────────────────────────────────────────────────

def test_grid_has_staged_trailing_instead_of_trailing_from_the_first_bar():
    keys = [de.params_key(p) for p in W.combos()]
    assert len(keys) == 144 == len(set(keys))
    assert W.REFS["rule_0712"] in keys
    assert not any(".trail" in k for k in keys), "trail2/3/4 убраны из сетки"
    assert all(de.params_key(de.parse_params(k)) == k for k in keys)
    assert de.parse_params(W.REFS["video"])["exit"] == "trail3", "опорная клетка видео считается и вне сетки"
    assert de.parse_atrail("at10_20_20_10") == {"be_r": 1.0, "act_r": 2.0, "k": 2.0, "tight_k": 1.0,
                                                "tight_r": de.TIGHTEN_R}
    assert de.parse_atrail("at15_25_25_12")["tight_k"] == pytest.approx(1.2)
    assert de.parse_atrail("atrail_1.0_2.0_2.0_1.0") is None, "точка — разделитель полей клетки"
    assert de.parse_atrail("at10_20_20") is None and de.parse_atrail("channel") is None
    for kind in ("at10_15_15_08", "trail3", "chandelier3"):
        assert de.is_trailing_exit(kind) and de.live_exit_ok(kind)
    assert de.live_exit_ok("channel") and not de.live_exit_ok("tp2r") and not de.live_exit_ok("half1r_be")
    assert de.cell_rule("wfo_long") == {**de.rule_params(), "wfo": de.WFO_GRID_ID, "side": "long"}


def test_choppiness_index():
    trend = [[T0 + i * DAY, i + 0.5, i + 1.0, float(i), i + 0.5, 1.0] for i in range(40)]
    v = de.chop(trend, 14)
    assert v[13] is None and v[20] == pytest.approx(100 * math.log10(21 / 14) / math.log10(14))
    saw = [[T0 + i * DAY, 100.5, 101.0, 100.0, 100.2 if i % 2 else 100.8, 1.0] for i in range(40)]
    assert de.chop(saw, 14)[30] > 90


# ── механика сделок ─────────────────────────────────────────────────────────

def test_fast_channels_and_signals_are_the_reference_ones():
    cs = _walk(700, 3)
    D = W.SymbolData("X", cs, "1d", 0.1)
    hs, ls = [b[2] for b in cs], [b[3] for b in cs]
    for n in (5, 10, 20, 55):
        hi, lo = D.hi(n), D.lo(n)
        assert hi[:n] == [None] * n and lo[:n] == [None] * n
        assert all(hi[i] == max(hs[i - n:i]) and lo[i] == min(ls[i - n:i]) for i in range(n, len(cs)))
    for n in (10, 20, 55):
        assert D.signals(n) == H.donchian_signals(cs, n)


@pytest.mark.parametrize("exit_kind", ["channel", "trail2", "trail3"])
def test_channel_and_k_atr_trailing_follow_the_tf_test_mechanics(exit_kind):
    from services.vol_trend_test import atr

    cs = _walk(600, 11)
    D = W.SymbolData("X", cs, "1d", 0.12)
    a = atr(cs, tt.ATR_N)
    k = de.trail_mult(exit_kind)
    checked = 0
    for n in (10, 20, 55):
        if k is None:
            chan = H._channel_exit_fn("donchian", cs, de.exit_n_of(n))
        else:
            opp: dict = {"long": set(), "short": set()}
            for i0, sd in H.donchian_signals(cs, n):
                opp[sd].add(i0 - 1)
            chan = lambda j, side, _o=opp: j in _o["short" if side == "long" else "long"]  # noqa: E731
        for i0 in [i for i, _ in H.donchian_signals(cs, n)][:40] + list(range(5, 590, 41)):
            for side in ("long", "short"):
                mine = D._simulate(n, exit_kind, i0, side)
                if not a[i0 - 1]:
                    assert mine is None
                    continue
                ref = tt.simulate_x(cs, i0, side, entry=float(cs[i0][1]),
                                    stop_dist=(k or H.STOP_ATR) * a[i0 - 1], atr_abs=a[i0 - 1],
                                    exit_kind=exit_kind, chan=chan, cost_pct=0.12, bar_days=1.0)
                assert (mine is None) == (ref is None)
                if ref:
                    checked += 1
                    assert mine[1] == ref["exit_j"] and mine[0] == pytest.approx(ref["r"], abs=1e-12)
    assert checked > 100


def _flat(n, start=T0, step=DAY):
    return [[start + i * step, 100.0, 101.0, 99.0, 100.0, 1.0] for i in range(n)]


def test_staged_trailing_breakeven_then_trail_then_tighten(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    # ATR 2 (диапазон баров 2), вход 100 → стоп 96, R = 4
    cs = _flat(30) + [
        [T0 + 30 * DAY, 100.0, 101.0, 99.0, 100.0, 1],
        [T0 + 31 * DAY, 100.0, 104.5, 99.5, 104.0, 1],     # +1.125R → стоп в безубыток 100 + издержки
        [T0 + 32 * DAY, 104.0, 109.0, 103.0, 108.0, 1],    # +2.25R → трейлинг 2 ATR: 109 − 4 = 105
        [T0 + 33 * DAY, 108.0, 113.0, 107.0, 112.0, 1],    # +3.25R → сужение до 1 ATR: 113 − 2 = 111
        [T0 + 34 * DAY, 112.0, 112.5, 110.0, 110.5, 1],    # касание 111 → выход по стопу
        [T0 + 35 * DAY, 110.0, 111.0, 109.0, 110.0, 1],
    ]
    D = W.SymbolData("X", cs, "1d", 0.1)
    r, exit_j, _held = D._simulate(20, "at10_20_20_10", 30, "long")
    assert exit_j == 34 and r == pytest.approx((11.0 - 0.1) / 4.0)
    # не дошла до +2R — выход в безубыток (с запасом на издержки ровно в ноль)
    cs2 = _flat(30) + [
        [T0 + 30 * DAY, 100.0, 101.0, 99.0, 100.0, 1],
        [T0 + 31 * DAY, 100.0, 105.0, 99.5, 104.0, 1],     # +1.25R → безубыток
        [T0 + 32 * DAY, 104.0, 104.5, 99.0, 99.5, 1],      # откат ниже входа
        [T0 + 33 * DAY, 99.5, 100.0, 98.0, 98.5, 1],
    ]
    D2 = W.SymbolData("X", cs2, "1d", 0.1)
    r2, exit_j2, _ = D2._simulate(20, "at10_20_20_10", 30, "long")
    assert exit_j2 == 32 and r2 == pytest.approx(0.0, abs=1e-9)
    # шорт зеркально: безубыток вниз
    cs3 = _flat(30) + [
        [T0 + 30 * DAY, 100.0, 101.0, 99.0, 100.0, 1],
        [T0 + 31 * DAY, 100.0, 100.5, 95.5, 96.0, 1],      # −1.125R по цене = +1.125R шорта
        [T0 + 32 * DAY, 96.0, 101.0, 95.8, 100.5, 1],      # возврат выше входа
        [T0 + 33 * DAY, 100.5, 101.0, 100.0, 100.5, 1],
    ]
    D3 = W.SymbolData("X", cs3, "1d", 0.1)
    r3, exit_j3, _ = D3._simulate(20, "at10_20_20_10", 30, "short")
    assert exit_j3 == 32 and r3 == pytest.approx(0.0, abs=1e-9)


def test_rule_of_07_12_is_a_grid_cell_with_the_same_trades():
    cs = _walk(900, 5)
    D = W.SymbolData("X/USDT", cs, "1d", 0.1)
    mine = D.trades(de.parse_params(W.REFS["rule_0712"]))
    ref = tt.symbol_trades("X/USDT", cs, (20, 10), tf="1d", variant="none", cost=0.1, with_control=False)
    assert len(mine) == len(ref) > 10
    for (i0, side, r, xj, _h), t in zip(mine, ref):
        assert (cs[i0][0], side, xj) == (t["ts"], t["side"], t["exit_j"]) and r == pytest.approx(t["r"], abs=1e-12)


def test_filters_are_the_books_filters_on_the_signal_bar():
    cs = _walk(900, 8)
    D = W.SymbolData("X", cs, "1d", 0.1)
    sigs = D.signals(20)
    for key in ("n20.channel.ema50.adx0.chop0", "n20.channel.ema0.adx20.chop0",
                "n20.channel.ema0.adx0.chop40", "n20.at10_20_20_10.ema50.adx20.chop40"):
        p = de.parse_params(key)
        ind = de.params_indicators(cs, p)
        ok = D.passes(p)
        assert ok == [de.params_pass(p, ind, i0 - 1, sd) for i0, sd in sigs], key
        taken = {i0 for i0, *_ in D.trades(p)}
        assert taken <= {i0 for (i0, _sd), good in zip(sigs, ok) if good}
    assert 0 < sum(D.passes(de.parse_params("n20.channel.ema50.adx0.chop0"))) < len(sigs)
    assert D.passes(de.parse_params(W.REFS["rule_0712"])) is None


# ── контроль из многих входов: сводка как у htf_trend_test ─────────────────

def test_control_arrays_summarize_exactly_like_the_reference_summary():
    rnd = random.Random(4)
    rule, ctrl_rows, ctrl = [], [], W.Ctrl()
    for i in range(300):
        side = "long" if rnd.random() < 0.5 else "short"
        ts = T0 + rnd.randrange(0, 2000) * DAY
        rule.append(W._trade(f"S{i % 7}", side, "rule", ts, rnd.gauss(0.2, 2.0), rnd.uniform(1, 30)))
        cts = T0 + rnd.randrange(0, 2000) * DAY
        cr, ch = rnd.gauss(0.0, 2.0), rnd.uniform(1, 30)
        ctrl_rows.append(W._trade(f"S{i % 7}", side, "control", cts, cr, ch))
        ctrl.add(cts, cr, side, ch)
    ref = H.summarize(rule + ctrl_rows)
    mine = W.summarize_rc(rule, ctrl)
    for key in ("both.channel", "long.channel", "short.channel"):
        assert mine[key] == ref[key], key
    assert len(ctrl.subset("long")) + len(ctrl.subset("short")) == len(ctrl)


def test_verdict_thresholds_come_from_the_timeframe_of_the_summary(monkeypatch):
    monkeypatch.setattr(U, "TF_THRESHOLDS", {"1h": {"min_trades": 100, "min_edge_r": 0.05, "min_pos_share": 0.5},
                                             "1d": {"min_trades": 100, "min_edge_r": 0.30, "min_pos_share": 0.5}})
    g = {"rule": {"n": 200}, "halves": [{"avg_r": 0.2}, {"avg_r": 0.2}],
         "rule_minus_control_halves": [0.1, 0.1], "symbols_positive": "8/10"}
    res = {"groups": {"both.channel": g}, "data_span": {f"S{i}": [] for i in range(10)},
           "neighbors": {"a": {"both.channel": {"rule": 0.2, "control": 0.1}}}}
    assert U.verdict({**res, "tf": "1h"})["verdict"] == "accept"
    v = U.verdict({**res, "tf": "1d"})
    assert v["verdict"] == "reject" and v["checks"]["thresholds"]["min_edge_r"] == 0.30
    assert U.verdict({**res, "tf": "1h", "groups": {"both.channel": {**g, "rule": {"n": 99}}}})["verdict"] == "insufficient"


# ── отбор без заглядывания вперёд ───────────────────────────────────────────

def test_selection_counts_only_trades_closed_before_the_fold_start():
    a, b, c = W.DayAgg(T0, 30), W.DayAgg(T0, 30), W.DayAgg(T0, 30)
    for d in range(10):
        a.add(T0 + d * DAY + 3_600_000, 1.0)
    b.add(T0 + 5 * DAY, -1.0)
    c.add(T0 + 5 * DAY + 1, 9.0)
    assert a.upto(T0 + 5 * DAY) == (5, 5.0) and b.upto(T0 + 5 * DAY) == (1, -1.0)
    assert c.upto(T0 + 5 * DAY) == (0, 0.0) and c.upto(None) == (1, 9.0)
    assert W.select({"a": a, "b": b, "c": c}, T0 + 5 * DAY, min_trades=1)["key"] == "a"
    assert W.select({"a": a, "b": b, "c": c}, None, min_trades=1)["key"] == "c"
    assert W.select({"a": a, "b": b}, T0 + 5 * DAY, min_trades=6) is None
    twin = W.DayAgg(T0, 30)
    for d in range(10):
        twin.add(T0 + d * DAY + 3_600_000, 1.0)
    assert W.select({"z": twin, "a": a}, None, min_trades=1)["key"] == "a", "поровну — по имени"


def _data(n_sym=12, n=1500, seed=0, start=T0, step=DAY):
    return {f"S{i:02d}/USDT": _walk(n, seed + i, step=step, start=start) for i in range(n_sym)}


def test_future_bars_do_not_change_past_selections_of_either_side():
    data = _data()
    now = T0 + 1501 * DAY
    groups = {"base": sorted(data), "ext": []}
    g1 = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)["groups"]["base"]
    b2 = _ms(g1["folds"][2])
    rnd = random.Random(99)
    data2 = {}
    for s, cs in data.items():
        out, k = [], 1.0
        for b in cs:
            if b[0] >= b2:
                k *= math.exp(rnd.gauss(0.002, 0.04))
                out.append([b[0], b[1] * k, b[2] * k, b[3] * k, b[4] * k, 1.0])
            else:
                out.append(list(b))
        data2[s] = out
    g2 = W.evaluate(data2, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)["groups"]["base"]
    for sd in ("long", "short"):
        for f in (0, 1):
            x1, x2 = g1["sides"][sd]["per_fold"][f], g2["sides"][sd]["per_fold"][f]
            assert x1["selected"] and x1["selected"] == x2["selected"], (sd, f)
            assert x1["in_sample"] == x2["in_sample"]
    assert g1["sides"]["long"]["oos"] != g2["sides"]["long"]["oos"], "сделки вне выборки зависят от будущего"


def test_out_of_sample_trades_of_a_side_come_from_later_folds_with_controls_in_the_same_fold():
    cs = _walk(1200, 4)
    D = W.SymbolData("X/USDT", cs, "1d", 0.1)
    bounds = W.fold_bounds(cs[0][0], cs[-1][0] + DAY)
    plan = {1: "n20.channel.ema0.adx0.chop0", 2: "n10.at10_20_20_10.ema0.adx0.chop0", 3: None}
    store: dict = {}
    W.oos_side(D, "1d", "long", plan, bounds, 5, store)
    assert set(store) == {"sel", "n_alt1", "n_alt2"}
    rule = store["sel"]["rule"].dicts()
    assert rule and all(t["side"] == "long" for t in rule)
    ctrl = store["sel"]["ctrl"]
    assert 0 < len(ctrl) <= 5 * len(rule) and len(ctrl) > 2 * len(rule)
    for f, fs in store["sel"]["folds"].items():
        assert f in (1, 2) and fs["n"] > 0
    assert all(bounds[1] <= t["ts"] < bounds[3] for t in rule)
    assert all(bounds[1] <= ts < bounds[3] for ts in ctrl.ts)
    assert set(ctrl.side) == {1}


def test_walk_forward_gives_each_side_its_own_selection_and_verdict():
    data = _data()
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups={"base": sorted(data), "ext": []},
                     now_ms=T0 + 1501 * DAY)
    assert res["grid"] == de.WFO_GRID_ID and res["controls_per_trade"] == W.CONTROLS_PER_TRADE["1d"]
    g = res["groups"]["base"]
    assert set(g["sides"]) == {"long", "short"} and len(g["folds"]) == 5
    for sd, x in g["sides"].items():
        assert x["verdict"] in ("accept", "reject", "insufficient")
        assert [f["fold"] for f in x["per_fold"]] == [2, 3, 4]
        assert de.parse_params(x["selected"]) and x["selected_in_sample"]["n"] >= W.MIN_TRADES_SIDE
        assert x["oos"]["n"] == sum(f["oos"]["n"] for f in x["per_fold"])
        brief = x["summary"]
        other = "short" if sd == "long" else "long"
        assert brief[f"{other}.channel"]["rule"]["n"] == 0, "в вердикте стороны — только её сделки"
        if x["verdict"] != "insufficient":
            assert set(x["checks"]["neighbors_above_control"]) == {"n_alt1", "n_alt2"}
    for name in ("rule_0712", "video"):
        r = g["refs"][name]
        assert set(r) == {"cell", "both", "long", "short"}
        assert r["both"]["n"] == r["long"]["n"] + r["short"]["n"]
    rows = W.table(res)
    assert {(r["group"], r["side"]) for r in rows} == {("base", "long"), ("base", "short")}


# ── фоновый прогон и книга ──────────────────────────────────────────────────

class Market:
    def __init__(self, bars, price, stop_bars=None):
        self.bars, self.price, self.stop_bars = bars, price, stop_bars or {}

    def ohlcv_since(self, symbol, tf, since, limit):
        src = self.bars if tf == "4h" else self.stop_bars
        return [b for b in src.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


@pytest.fixture
def cfg(monkeypatch):
    de.DonchianEngine._inst = None
    de._BOOKS.clear()
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.0))
    for k, v in {"DONCHIAN_SYMBOLS": "A/USDT", "DONCHIAN_EXTRA_SYMBOLS": "", "DONCHIAN_TIMEFRAMES": "4h",
                 "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_RISK_BY_TF": "", "DONCHIAN_FILTERS": "",
                 "DONCHIAN_STOP_CHECK_SEC": 0.0, "DONCHIAN_EXECUTION_MODE": "paper",
                 "DONCHIAN_MAX_LATE_ENTRY_HOURS": 6.0, "DONCHIAN_EXITS": "", "DONCHIAN_WFO_APPLY": "4h",
                 "DONCHIAN_LIVE_TIMEFRAMES": "1d", "DONCHIAN_STOP_ATR": 2.0}.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield monkeypatch
    de.DonchianEngine._inst = None
    de._BOOKS.clear()


def test_run_writes_each_side_into_the_book_and_the_paper_book_trades_it(cfg):
    from services import candle_store, tp_reachability

    syms = [f"S{i:02d}/USDT" for i in range(11)]
    cfg.setattr(settings, "DONCHIAN_SYMBOLS", ",".join(syms), raising=False)
    cfg.setattr(settings, "DONCHIAN_EXTRA_SYMBOLS", "Z/USDT", raising=False)
    start = (int(time.time() * 1000) // H4 - 1300) * H4
    cfg.setattr(tt, "_load", lambda sym, tf, days: _walk(1300, sum(map(ord, sym)), step=H4, start=start))
    cfg.setattr(tp_reachability, "round_trip_cost_pct", lambda s: 0.1)
    cfg.setattr(candle_store, "forget", lambda s, tf: None)
    W._RESULTS.clear()
    W._STATE.clear()
    W._STATE.update({"status": "running", "tf": "4h"})
    W._worker("4h")
    assert W._STATE["status"] == "done", W._STATE.get("error")
    res = W._RESULTS["4h"]
    assert {(r["group"], r["side"]) for r in res["table"]} == {(g, s) for g in ("base", "ext") for s in ("long", "short")}
    g = res["groups"]["base"]
    book = de.get_book("4h")
    w = book.wfo["base"]
    assert w["grid"] == de.WFO_GRID_ID and set(w["sides"]) == {"long", "short"}
    assert "summary" not in w["sides"]["long"], "в строку книги — короткая сводка"
    assert set(w["refs"]["video"]) == {"cell", "both", "long", "short"}
    for sd in ("long", "short"):
        assert w["sides"][sd]["selected"] == g["sides"][sd]["selected"]
        v = book.validation["base"][f"wfo_{sd}"]
        assert v["rule"] == de.cell_rule(f"wfo_{sd}") and v["verdict"] == g["sides"][sd]["verdict"]
        assert de.params_key(book.params_for("base", sd)) == g["sides"][sd]["selected"], "бумага — сразу"
        assert res["params_now"]["base"][sd] == g["sides"][sd]["selected"]
    small = W.start_or_get("4h", compact=True)
    assert set(small["per_fold"]["base"]) == {"long", "short"} and "groups" not in small
    W._RESULTS.clear()
    W._STATE.clear()
    stored = W.start_or_get("4h")
    assert stored["stored"] and {r["side"] for r in stored["table"]} == {"long", "short"}


def test_finished_results_are_served_while_another_timeframe_runs(monkeypatch):
    monkeypatch.setattr(tt, "_stored", lambda tf: None)
    monkeypatch.setattr(W, "_stored", lambda tf: None)
    try:
        W._RESULTS["4h"] = {"tf": "4h", "groups": {}, "table": []}
        W._STATE.clear()
        W._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        assert W.start_or_get("4h")["status"] == "done", "готовый итог 4h отдаётся, пока считается 1h"
        assert W.start_or_get("15m")["status"] == "busy"
        tt._STATE.clear()
        tt._STATE.update({"status": "idle"})
        tt._RESULTS.pop("4h", None)
        r = tt.start_or_get("4h", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-wfo"
        W._STATE.clear()
        W._STATE.update({"status": "idle"})
        W._RESULTS.pop("4h", None)
        tt._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        r = W.start_or_get("4h", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-tf-test"
    finally:
        tt._STATE.clear()
        tt._STATE.update({"status": "idle"})
        W._STATE.clear()
        W._STATE.update({"status": "idle"})
        W._RESULTS.pop("4h", None)
    assert W.start_or_get("2h")["status"] == "error"


def test_endpoint_is_registered():
    from routers import analytics

    assert any(getattr(r, "path", "").endswith("/donchian-wfo") for r in analytics.router.routes)


def _wfo(book, long_key=None, short_key=None, verdict="reject", group="base"):
    sides = {}
    if long_key:
        sides["long"] = {"selected": long_key, "verdict": verdict}
    if short_key:
        sides["short"] = {"selected": short_key, "verdict": verdict}
    book.wfo[group] = {"grid": de.WFO_GRID_ID, "sides": sides}


def _bars(n_flat=80, step=H4):
    bars = [[T0 + i * step, 100, 101, 99, 100, 1.0] for i in range(n_flat)]
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]
    return bars


def test_each_side_trades_its_own_channel(cfg):
    # 55 баров назад — минимум 90: пробой вниз 10-барного канала не пробой 55-барного
    bars = [[T0 + i * H4, 100, 101, 99, 100, 1.0] for i in range(80)]
    bars[40] = [bars[40][0], 100, 101, 90, 100, 1.0]
    bars[-1] = [bars[-1][0], 100, 100.5, 95, 95.5, 1]
    close = bars[-1][0] + H4
    book = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 95.5}))
    _wfo(book, long_key="n10.channel.ema0.adx0.chop0", short_key="n55.channel.ema0.adx0.chop0")
    book.tick(close + 60_000)
    assert "A/USDT" not in book.positions, "шорт на канале 55 — пробоя нет"
    assert book.watch["A/USDT"]["params"] == {"long": "n10.channel.ema0.adx0.chop0",
                                              "short": "n55.channel.ema0.adx0.chop0"}
    de._BOOKS.clear()
    book2 = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 95.5}))
    _wfo(book2, long_key="n55.channel.ema0.adx0.chop0", short_key="n10.channel.ema0.adx0.chop0")
    book2.tick(close + 60_000)
    p = book2.positions["A/USDT"]
    assert (p["side"], p["n"], p["exit_n"], p["params"]) == ("short", 10, 5, "n10.channel.ema0.adx0.chop0")


def test_paper_book_opens_with_the_staged_trailing_of_the_selection(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    book = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 105.0}))
    _wfo(book, long_key="n10.at10_20_20_10.ema0.adx0.chop0")
    assert book.cell_key_for("base", "long") == "wfo_long" and book.cell_key_for("base", "short") == book.cell_key
    assert book.exit_kind_for("base", "long") == "at10_20_20_10"
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    assert (p["exit_kind"], p["n"], p["exit_n"], p["variant"]) == ("at10_20_20_10", 10, 5, "wfo")
    assert p["stop_dist"] == pytest.approx(2 * p["atr"]), "ступенчатый — стоп 2 ATR"
    assert p["atrail"]["act_r"] == 2.0 and p["be_done"] is False and p["trail_active"] is False
    snap = book.snapshot(with_prices=False)
    assert snap["params"]["base"] == {"long": "n10.at10_20_20_10.ema0.adx0.chop0", "short": None}
    assert snap["positions"][0]["atrail"]["k"] == 2.0


def test_book_staged_trailing_exits_where_the_backtest_does(cfg):
    """Бумага = бэктест: та же сделка в книге (стопы по свечам) и в подборе (по барам)."""
    cfg.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    bars = _bars()
    close = bars[-1][0] + H4
    t = bars[-1][0]
    after = [[t + 1 * H4, 105.0, 106.0, 104.5, 105.5, 1], [t + 2 * H4, 105.5, 110.5, 105.0, 110.0, 1],
             [t + 3 * H4, 110.0, 115.5, 109.5, 115.0, 1], [t + 4 * H4, 115.0, 119.5, 114.5, 119.0, 1],
             [t + 5 * H4, 119.0, 119.2, 113.0, 113.5, 1], [t + 6 * H4, 113.5, 114.0, 112.0, 112.5, 1]]
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0}, stop_bars={"A/USDT": after})
    book = de.DonchianBook("4h", mkt)
    _wfo(book, long_key="n20.at10_20_20_10.ema0.adx0.chop0")
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    out = book.tick(after[-1][0] + 2 * H4)
    rec = out["closed"][0]
    cs = bars + after
    D = W.SymbolData("A/USDT", cs, "4h", 0.0)
    r, exit_j, _ = D._simulate(20, "at10_20_20_10", len(bars), "long")
    assert rec["reason"] == "trail_stop"
    assert rec["exit"] == pytest.approx(min(cs[exit_j][1], rec["exit"]))
    assert rec["r"] == pytest.approx(r, abs=1e-4), (rec, r)          # книга округляет R до 4 знаков
    assert p["entry"] == cs[len(bars)][1]


def test_selected_filters_block_entries_in_the_book(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    book = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 105.0}))
    _wfo(book, long_key="n20.channel.ema200.adx0.chop0")       # 80 баров — EMA200 ещё нет
    book.tick(close + 60_000)
    assert "A/USDT" not in book.positions
    assert book.skipped[-1]["reason"] == "filter_wfo" and book.skipped[-1]["params"] == "n20.channel.ema200.adx0.chop0"


def test_positions_keep_their_own_channel_when_the_selection_changes(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0})
    book = de.DonchianBook("4h", mkt)
    _wfo(book, long_key="n10.channel.ema0.adx0.chop0")
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    assert (p["n"], p["exit_n"], p["exit_kind"]) == (10, 5, "channel")
    _wfo(book, long_key="n55.channel.ema0.adx0.chop0")
    t = bars[-1][0]
    rise = [[t + (i + 1) * H4, 106, 110, 105, 108, 1] for i in range(5)]
    drop = [t + 6 * H4, 108, 108.5, 102.5, 103, 1]
    mkt.bars["A/USDT"] = bars + rise + [drop]
    mkt.price["A/USDT"] = 103.0
    out = book.tick(drop[0] + H4 + 60_000)
    assert out["closed"] and out["closed"][0]["reason"] == "channel_exit", "позиция выходит по своему каналу 5"


def test_book_above_paper_switches_a_side_only_on_its_accept(cfg):
    cfg.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run", raising=False)
    cfg.setattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "4h", raising=False)
    book = de.DonchianBook("4h", Market({}, {}))
    assert "подбора ещё не было" in book.params_reason("base", "long")
    _wfo(book, long_key="n55.at10_20_20_10.ema0.adx0.chop0", short_key="n20.channel.ema0.adx0.chop0")
    assert book.params_for("base", "long") is None and "нужен accept" in book.params_reason("base", "long")
    book.wfo["base"]["sides"]["long"]["verdict"] = "accept"
    assert book.params_for("base", "long")["exit"] == "at10_20_20_10", "ступенчатый умеет live"
    assert book.params_for("base", "short") is None, "у шорта свой вердикт — reject"
    # деньги: лонг — по ячейке подбора, шорт — по правилу 07.12 и только с
    # accept своей стороны у опорной клетки (#donchian-sides-money-2026-12-17)
    book.validation = {"base": {"none": {"verdict": "accept", "rule": de.rule_params(), "symbols": ["A/USDT"]}}}
    assert not dl.cell_validated(book, "A/USDT", "short"), "без вердикта стороны правило 07.12 — бумага"
    book.wfo["base"]["refs"] = {"rule_0712": {"cell": "n20.channel.ema0.adx0.chop0",
                                              "long": {"verdict": {"verdict": "accept"}},
                                              "short": {"verdict": {"verdict": "accept"}}}}
    assert not dl.cell_validated(book, "A/USDT", "long") and dl.cell_validated(book, "A/USDT", "short")
    book.validation["base"]["wfo_long"] = {"verdict": "accept", "rule": de.cell_rule("wfo_long"),
                                           "symbols": ["A/USDT"]}
    assert dl.cell_validated(book, "A/USDT", "long") and dl.validated_groups(book) == ["base"]
    assert dl.entry_mode(book, "A/USDT", "long") == "dry_run"
    cfg.setattr(settings, "DONCHIAN_WFO_APPLY", "", raising=False)
    assert book.params_for("base", "long") is None and "не включён" in book.params_reason("base", "long")
    cfg.setattr(settings, "DONCHIAN_WFO_APPLY", "4h", raising=False)
    book.wfo["base"]["grid"] = "wfo-old"
    assert book.params_for("base", "long") is None and "сетка" in book.params_reason("base", "long")


def test_trailing_exits_are_allowed_in_live_but_profit_targets_are_not(cfg, monkeypatch):
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: False)
    book = de.DonchianBook("4h", Market({}, {}))
    _wfo(book, long_key="n20.at10_15_15_08.ema0.adx0.chop0")
    assert not any("в live пока не поддержан" in b for b in dl.live_blockers(book))
    cfg.setattr(settings, "DONCHIAN_EXITS", "4h:tp2r", raising=False)
    assert any("tp2r в live пока не поддержан" in b for b in dl.live_blockers(book))


# ── стоп на бирже следует за стопом книги ───────────────────────────────────

class StopExec:
    def __init__(self):
        self.stops: dict = {}
        self.seq = 0
        self.fail = 0
        self.cancel_ok = True
        self.calls: list = []

    def contracts_for(self, xsym, qty, market_type):
        return float(qty)

    def place_stop_order(self, xsym, side, contracts, trigger, *, market_type, margin_mode, purpose=""):
        self.calls.append(("place", trigger))
        if self.fail:
            self.fail -= 1
            return {"ok": False, "error": "rejected"}
        self.seq += 1
        oid = f"s{self.seq}"
        self.stops[oid] = {"order_id": oid, "trigger": trigger}
        return {"ok": True, "order_id": oid, "client_order_id": f"c{oid}"}

    def cancel_stop_order(self, xsym, order_id, market_type):
        self.calls.append(("cancel", order_id))
        if not self.cancel_ok:
            return False
        self.stops.pop(order_id, None)
        return True


def _live_pos():
    return {"symbol": "A/USDT", "side": "long", "mode": "live", "qty": 2.0, "stop": 100.0,
            "stop_order_id": "s0", "stop_trigger": 100.0, "swap_symbol": "A/USDT:USDT", "margin_mode": "isolated"}


def test_live_stop_is_moved_new_first_then_the_old_one_is_cancelled(cfg, monkeypatch):
    fake = StopExec()
    fake.stops["s0"] = {"order_id": "s0", "trigger": 100.0}
    monkeypatch.setattr(dl, "_executor", lambda: fake)
    cfg.setattr(settings, "DONCHIAN_LIVE_STOP_MIN_MOVE_PCT", 0.05, raising=False)
    book = de.DonchianBook("4h", Market({}, {}))
    p = _live_pos()
    assert dl.update_live_stop(book, p, 101.0)
    assert fake.calls == [("place", 101.0), ("cancel", "s0")], "сначала новый стоп, потом снять старый"
    assert p["stop_order_id"] == "s1" and p["stop_trigger"] == 101.0 and set(fake.stops) == {"s1"}
    assert not dl.update_live_stop(book, p, 101.03), "сдвиг меньше порога — биржу не трогаем"
    fake.fail = 1
    assert not dl.update_live_stop(book, p, 102.0)
    assert p["stop_order_id"] == "s1" and set(fake.stops) == {"s1"}, "новый не встал — старый остаётся"
    fake.cancel_ok = False
    assert dl.update_live_stop(book, p, 102.0)
    assert any(s["order_id"] == "s1" for s in book.live_state["stale_stops"]), "не снялся — повторит housekeeping"
    dry = {**_live_pos(), "mode": "dry_run"}
    n_calls = len(fake.calls)
    assert dl.update_live_stop(book, dry, 101.0) and len(fake.calls) == n_calls
    assert book.live_state["dry_run_stop_moves"] == 1 and not book.live_state.get("dry_run")


def test_stop_check_sends_one_exchange_update_with_the_final_stop(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(dl, "update_live_stop", lambda book, p, stop: calls.append(stop) or True)
    bars = _bars()
    close = bars[-1][0] + H4
    t = bars[-1][0]
    after = [[t + 1 * H4, 105.0, 106.0, 104.5, 105.5, 1], [t + 2 * H4, 105.5, 110.5, 105.0, 110.0, 1],
             [t + 3 * H4, 110.0, 115.5, 109.5, 115.0, 1]]
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0}, stop_bars={"A/USDT": after})
    book = de.DonchianBook("4h", mkt)
    _wfo(book, long_key="n20.at10_20_20_10.ema0.adx0.chop0")
    book.tick(close + 60_000)
    book.positions["A/USDT"]["mode"] = "dry_run"
    book.tick(after[-1][0] + 2 * H4)
    p = book.positions["A/USDT"]
    assert p["be_done"] and p["trail_active"] and calls == [p["stop"]]


def test_engine_helpers_for_positions_with_their_own_channel():
    bars = [[T0 + i * H4, 100, 101, 99, 100, 1.0] for i in range(30)]
    bars.append([T0 + 30 * H4, 100, 100.5, 97, 97.5, 1.0])
    assert de.last_breakout(bars, 20) == "short" and de.last_breakout(bars, 40) is None
    assert de.channel_exit_now(bars, "long", 5) and not de.channel_exit_now(bars, "short", 5)
    assert de.params_bars_needed(de.parse_params("n55.channel.ema200.adx20.chop40")) == 600
    assert de.params_bars_needed(de.parse_params("n20.channel.ema0.adx0.chop0")) == 50
