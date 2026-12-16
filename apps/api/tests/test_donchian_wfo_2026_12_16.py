"""(#donchian-wfo-2026-12-16) Подбор настроек Дончиана под таймфрейм:
сетка, механика сделок, walk-forward без заглядывания вперёд, применение в книге.

Сетка и правило отбора заданы до замера; тесты проверяют процедуру и то, что
книга торгует тем же, что мерил подбор, — а не «выгодность» каких-то чисел."""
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


# ── сетка ───────────────────────────────────────────────────────────────────

def test_grid_is_fixed_and_contains_the_07_12_rule_and_the_video_rule():
    keys = [de.params_key(p) for p in W.combos()]
    assert len(keys) == 144 == len(set(keys))
    assert W.REFS["rule_0712"] in keys and W.REFS["video"] in keys
    assert all(de.params_key(de.parse_params(k)) == k for k in keys)
    assert de.parse_params("мусор") is None and de.parse_params("n20.tp9.ema0.adx0.chop0") is None
    assert [de.exit_n_of(n) for n in (10, 20, 55)] == [5, 10, 20]
    assert de.trail_mult("trail3") == 3.0 and de.trail_mult("chandelier3") == de.CHANDELIER_ATR
    assert de.trail_mult("channel") is None and de.trail_mult("half1r_be") is None
    assert de.cell_rule("wfo") == {**de.rule_params(), "wfo": de.WFO_GRID_ID}


def test_choppiness_index():
    # ровный тренд: TR бара 1.5, диапазон 14 баров — 14
    trend = [[T0 + i * DAY, i + 0.5, i + 1.0, float(i), i + 0.5, 1.0] for i in range(40)]
    v = de.chop(trend, 14)
    assert v[13] is None and v[20] == pytest.approx(100 * math.log10(21 / 14) / math.log10(14))
    # пила в одном диапазоне — боковик, индекс у 100
    saw = [[T0 + i * DAY, 100.5, 101.0, 100.0, 100.2 if i % 2 else 100.8, 1.0] for i in range(40)]
    assert de.chop(saw, 14)[30] > 90


# ── механика сделок = donchian_tf_test ──────────────────────────────────────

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


@pytest.mark.parametrize("exit_kind", ["channel", "trail2", "trail3", "trail4"])
def test_trades_follow_the_tf_test_mechanics_trade_for_trade(exit_kind):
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
        bars = [i0 for i0, _ in H.donchian_signals(cs, n)][:50] + list(range(5, 590, 37))
        for i0 in bars:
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
                    assert mine[2] == pytest.approx(ref["held_days"])
    assert checked > 100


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
                "n20.channel.ema0.adx0.chop40", "n20.trail3.ema50.adx20.chop40"):
        p = de.parse_params(key)
        ind = de.params_indicators(cs, p)
        ok = D.passes(p)
        assert ok == [de.params_pass(p, ind, i0 - 1, sd) for i0, sd in sigs], key
        taken = {i0 for i0, *_ in D.trades(p)}
        assert taken <= {i0 for (i0, _sd), good in zip(sigs, ok) if good}
    assert 0 < sum(D.passes(de.parse_params("n20.channel.ema50.adx0.chop0"))) < len(sigs)
    assert D.passes(de.parse_params(W.REFS["rule_0712"])) is None


# ── отбор без заглядывания вперёд ───────────────────────────────────────────

def test_selection_counts_only_trades_closed_before_the_fold_start():
    a, b, c = W.DayAgg(T0, 30), W.DayAgg(T0, 30), W.DayAgg(T0, 30)
    for d in range(10):
        a.add(T0 + d * DAY + 3_600_000, 1.0)        # закрыты в течение дня d
    b.add(T0 + 5 * DAY, -1.0)                       # ровно в полночь дня 5 — до неё
    c.add(T0 + 5 * DAY + 1, 9.0)                    # на миллисекунду позже — уже нет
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


def test_future_bars_do_not_change_past_selections():
    data = _data()
    now = T0 + 1501 * DAY
    groups = {"base": sorted(data), "ext": []}
    g1 = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)["groups"]["base"]
    b2 = _ms(g1["folds"][2])                         # начало третьего фолда
    rnd = random.Random(99)
    data2 = {}
    for s, cs in data.items():
        out, k = [], 1.0
        for b in cs:
            if b[0] >= b2:                           # всё после него — другой рынок
                k *= math.exp(rnd.gauss(0.002, 0.04))
                out.append([b[0], b[1] * k, b[2] * k, b[3] * k, b[4] * k, 1.0])
            else:
                out.append(list(b))
        data2[s] = out
    g2 = W.evaluate(data2, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)["groups"]["base"]
    for f in (0, 1):                                 # выбор на началах 2-го и 3-го фолда
        assert g1["per_fold"][f]["selected"] and g1["per_fold"][f]["selected"] == g2["per_fold"][f]["selected"]
        assert g1["per_fold"][f]["in_sample"] == g2["per_fold"][f]["in_sample"]
    assert g1["oos"] != g2["oos"], "сделки вне выборки зависят от будущих баров — подмена работает"


def test_out_of_sample_trades_come_from_later_folds_with_controls_in_the_same_fold():
    cs = _walk(1200, 4)
    D = W.SymbolData("X/USDT", cs, "1d", 0.1)
    bounds = W.fold_bounds(cs[0][0], cs[-1][0] + DAY)
    plan = {1: "n20.channel.ema0.adx0.chop0", 2: "n10.trail3.ema0.adx0.chop0", 3: None}
    out = W.oos_trades(D, "1d", plan, bounds)
    assert set(out) == {"sel", "n_alt1", "n_alt2"}
    for rows in out.values():
        for t in rows:
            assert t["fold"] in (1, 2) and bounds[t["fold"]] <= t["ts"] < bounds[t["fold"] + 1]
    rule = [t for t in out["sel"] if t["kind"] == "rule"]
    ctrl = [t for t in out["sel"] if t["kind"] == "control"]
    assert rule and 0 < len(ctrl) <= len(rule)
    assert {t["fold"] for t in rule} == {1, 2}


def test_walk_forward_verdict_is_measured_on_unseen_folds_only():
    data = _data()
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups={"base": sorted(data), "ext": []},
                     now_ms=T0 + 1501 * DAY)
    assert set(res["groups"]) == {"base"} and res["grid"] == de.WFO_GRID_ID
    g = res["groups"]["base"]
    assert g["verdict"] in ("accept", "reject", "insufficient")
    assert [f["fold"] for f in g["per_fold"]] == [2, 3, 4] and len(g["folds"]) == 5
    assert de.parse_params(g["selected"]) and g["selected_in_sample"]["n"] >= W.MIN_TRADES_SELECT
    assert g["oos"]["n"] == sum(f["oos"]["n"] for f in g["per_fold"])
    assert set(g["refs"]) == {"rule_0712", "video"}
    assert g["refs"]["rule_0712"]["cell"] == "n20.channel.ema0.adx0.chop0"
    assert g["top"] and g["top"][0]["avg_r"] >= g["top"][-1]["avg_r"]
    if g["verdict"] != "insufficient":
        assert set(g["checks"]["neighbors_above_control"]) == {"n_alt1", "n_alt2"}
    rows = W.table(res)
    assert rows[0]["group"] == "base" and rows[0]["selected_now"] == g["selected"]
    assert rows[0]["per_fold"].count("→") == 2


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
                 "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_FILTERS": "",
                 "DONCHIAN_STOP_CHECK_SEC": 0.0, "DONCHIAN_EXECUTION_MODE": "paper",
                 "DONCHIAN_MAX_LATE_ENTRY_HOURS": 6.0, "DONCHIAN_EXITS": "", "DONCHIAN_WFO_APPLY": "4h",
                 "DONCHIAN_LIVE_TIMEFRAMES": "1d"}.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield monkeypatch
    de.DonchianEngine._inst = None
    de._BOOKS.clear()


def test_run_writes_the_selection_into_the_book_and_the_paper_book_trades_it(cfg):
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
    assert set(res["groups"]) == {"base", "ext"} and {r["group"] for r in res["table"]} == {"base", "ext"}
    g = res["groups"]["base"]
    assert [f["fold"] for f in g["per_fold"]] == [2, 3, 4] and g["selected"]
    book = de.get_book("4h")
    w = book.wfo["base"]
    assert w["grid"] == de.WFO_GRID_ID and w["selected"] == g["selected"] and w["verdict"] == g["verdict"]
    assert "summary" not in w and set(w["refs"]) == {"rule_0712", "video"}, "в строку книги — короткая сводка"
    v = book.validation["base"]["wfo"]
    assert v["rule"] == de.cell_rule("wfo") and v["symbols"] == g["symbols"] and v["verdict"] == g["verdict"]
    # бумага: книга торгует выбором сразу, какой бы ни был вердикт
    assert de.params_key(book.params_for("base")) == g["selected"]
    assert res["params_now"]["base"] == g["selected"] and res["applied"] is True
    assert W.start_or_get("4h")["status"] == "done"
    small = W.start_or_get("4h", compact=True)
    assert set(small["per_fold"]) == {"base", "ext"} and "groups" not in small
    # после рестарта — из книги
    W._RESULTS.clear()
    W._STATE.clear()
    stored = W.start_or_get("4h")
    assert stored["stored"] and stored["table"][0]["selected_now"] in (g["selected"], res["groups"]["ext"]["selected"])


def test_selection_and_the_tf_test_do_not_run_at_the_same_time(monkeypatch):
    monkeypatch.setattr(tt, "_stored", lambda tf: None)
    monkeypatch.setattr(W, "_stored", lambda tf: None)
    tt._RESULTS.pop("4h", None)
    W._RESULTS.pop("4h", None)
    try:
        W._STATE.clear()
        W._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        tt._STATE.clear()
        tt._STATE.update({"status": "idle"})
        r = tt.start_or_get("4h", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-wfo"
        W._STATE.clear()
        W._STATE.update({"status": "idle"})
        tt._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        r = W.start_or_get("4h", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-tf-test"
    finally:
        tt._STATE.clear()
        tt._STATE.update({"status": "idle"})
        W._STATE.clear()
        W._STATE.update({"status": "idle"})
    assert W.start_or_get("2h")["status"] == "error"


def test_endpoint_is_registered():
    from routers import analytics

    assert any(getattr(r, "path", "").endswith("/donchian-wfo") for r in analytics.router.routes)


def _wfo(book, key, verdict="reject", group="base"):
    book.wfo[group] = {"grid": de.WFO_GRID_ID, "selected": key, "verdict": verdict}


def _bars(n_flat=80):
    bars = [[T0 + i * H4, 100, 101, 99, 100, 1.0] for i in range(n_flat)]
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]
    return bars


def test_paper_book_opens_with_the_selected_channel_and_trailing_exit(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    book = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 105.0}))
    _wfo(book, "n10.trail2.ema0.adx0.chop0")
    assert book.params_for("base")["n"] == 10 and book.cell_key_for("base") == "wfo"
    assert book.exit_kind_for("base") == "trail2" and book.params_reason("base") == "торгуются настройки подбора"
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    assert (p["exit_kind"], p["n"], p["exit_n"], p["params"], p["variant"]) == (
        "trail2", 10, 5, "n10.trail2.ema0.adx0.chop0", "wfo")
    assert p["stop_dist"] == pytest.approx(2 * p["atr"]) and p["trail_dist"] == pytest.approx(2 * p["atr"])
    snap = book.snapshot(with_prices=False)
    assert snap["params"] == {"base": "n10.trail2.ema0.adx0.chop0", "ext": None} and snap["wfo_applied"]
    assert snap["positions"][0]["params"] == "n10.trail2.ema0.adx0.chop0"


def test_trailing_stop_of_the_selection_follows_k_atr(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0})
    book = de.DonchianBook("4h", mkt)
    _wfo(book, "n20.trail4.ema0.adx0.chop0")
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    assert p["trail_dist"] == pytest.approx(4 * p["atr"])
    mkt.stop_bars["A/USDT"] = [[close + 300_000, 105, 125, 104.9, 124, 1]]
    book.tick(close + 700_000)
    p = book.positions["A/USDT"]
    assert p["stop"] == pytest.approx(125 - 4 * p["atr"]) and p["trailed"]


def test_selected_filters_block_entries_in_the_book(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    book = de.DonchianBook("4h", Market({"A/USDT": bars}, {"A/USDT": 105.0}))
    _wfo(book, "n20.channel.ema200.adx0.chop0")       # 81 бар — EMA200 ещё нет
    book.tick(close + 60_000)
    assert "A/USDT" not in book.positions
    assert book.skipped[-1]["reason"] == "filter_wfo" and book.skipped[-1]["params"] == "n20.channel.ema200.adx0.chop0"


def test_positions_keep_their_own_channel_when_the_selection_changes(cfg):
    bars = _bars()
    close = bars[-1][0] + H4
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0})
    book = de.DonchianBook("4h", mkt)
    _wfo(book, "n10.channel.ema0.adx0.chop0")
    book.tick(close + 60_000)
    p = book.positions["A/USDT"]
    assert (p["n"], p["exit_n"], p["exit_kind"]) == (10, 5, "channel")
    _wfo(book, "n55.channel.ema0.adx0.chop0")         # новый выбор: выход по каналу 20
    t = bars[-1][0]
    rise = [[t + (i + 1) * H4, 106, 110, 105, 108, 1] for i in range(5)]
    drop = [t + 6 * H4, 108, 108.5, 102.5, 103, 1]    # ниже 5-барного минимума, выше 20-барного
    mkt.bars["A/USDT"] = bars + rise + [drop]
    mkt.price["A/USDT"] = 103.0
    out = book.tick(drop[0] + H4 + 60_000)
    assert out["closed"] and out["closed"][0]["reason"] == "channel_exit", "позиция выходит по своему каналу 5"


def test_book_above_paper_switches_only_on_accept_with_a_channel_exit(cfg):
    cfg.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run", raising=False)
    cfg.setattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "4h", raising=False)
    book = de.DonchianBook("4h", Market({}, {}))
    assert "подбора ещё не было" in book.params_reason("base")
    _wfo(book, "n55.channel.ema0.adx0.chop0", "reject")
    assert book.params_for("base") is None and "нужен accept" in book.params_reason("base")
    _wfo(book, "n55.trail3.ema0.adx0.chop0", "accept")
    assert book.params_for("base") is None and "trail3 в live не поддержан" in book.params_reason("base")
    _wfo(book, "n55.channel.ema0.adx0.chop0", "accept")
    assert book.params_for("base")["n"] == 55 and book.cell_key_for("base") == "wfo"
    # деньги — по вердикту именно ячейки подбора
    book.validation = {"base": {"none": {"verdict": "accept", "rule": de.rule_params(), "symbols": ["A/USDT"]}}}
    assert dl.validated_groups(book) == []
    book.validation["base"]["wfo"] = {"verdict": "accept", "rule": de.cell_rule("wfo"), "symbols": ["A/USDT"]}
    assert dl.validated_groups(book) == ["base"]
    # подбор выключен — снова правило 07.12 и его вердикт
    cfg.setattr(settings, "DONCHIAN_WFO_APPLY", "", raising=False)
    assert book.params_for("base") is None and dl.validated_groups(book) == ["base"]
    assert "не включён" in book.params_reason("base")
    # выбор по другой сетке не применяется
    cfg.setattr(settings, "DONCHIAN_WFO_APPLY", "4h", raising=False)
    book.wfo["base"]["grid"] = "wfo-old"
    assert book.params_for("base") is None and "сетка" in book.params_reason("base")


def test_trailing_exit_of_the_selection_is_a_live_blocker(cfg, monkeypatch):
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: False)
    book = de.DonchianBook("4h", Market({}, {}))
    _wfo(book, "n20.trail4.ema0.adx0.chop0")
    assert any("trail4 в live пока не поддержан" in b for b in dl.live_blockers(book))
    _wfo(book, "n20.channel.ema0.adx0.chop0")
    assert not any("в live пока не поддержан" in b for b in dl.live_blockers(book))


def test_engine_helpers_for_positions_with_their_own_channel():
    bars = [[T0 + i * H4, 100, 101, 99, 100, 1.0] for i in range(30)]
    bars.append([T0 + 30 * H4, 100, 100.5, 97, 97.5, 1.0])
    assert de.last_breakout(bars, 20) == "short" and de.last_breakout(bars, 40) is None
    assert de.channel_exit_now(bars, "long", 5) and not de.channel_exit_now(bars, "short", 5)
    assert de.params_bars_needed(de.parse_params("n55.channel.ema200.adx20.chop40")) == 600
    assert de.params_bars_needed(de.parse_params("n20.channel.ema0.adx0.chop0")) == 50
