"""(#donchian-risk-sim-2026-12-17, #donchian-risk-by-tf-2026-12-17) Риск книги
Дончиана по таймфрейму: портфель по сделкам вне выборки принятых сторон,
блочный бутстреп просадки, рекомендация по заранее заданному правилу; риск
книги — DONCHIAN_RISK_BY_TF поверх DONCHIAN_RISK_PCT.

Тесты проверяют механику, а не «выгодность»: пороги рекомендации задаются
через monkeypatch."""
from __future__ import annotations

import math
import random
import time

import pytest

from core.config import settings
from services import donchian_engine as de
from services import donchian_live as dl
from services import donchian_probe as P
from services import donchian_risk_sim as RS
from services import donchian_tf_test as tt
from services import donchian_wfo as W

DAY = de.DAY_MS
T0 = 1_600_000_000_000 // DAY * DAY


def _walk(n, seed, step=DAY, start=T0, vol=0.025):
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


def _data(n_sym=12, n=1500, seed=0):
    return {f"S{i:02d}/USDT": _walk(n, seed + i) for i in range(n_sym)}


def _t(d_in, d_out, r, stop=2.0, sym="A", marks=()):
    return (T0 + int(d_in * DAY), T0 + int(d_out * DAY), float(r), float(stop), sym,
            tuple((T0 + int(d * DAY), float(m)) for d, m in marks))


# ── счёт книги ──────────────────────────────────────────────────────────────

def test_account_compounds_risk_and_measures_drawdown_from_the_peak():
    s = RS.simulate([_t(0, 1, 2.0), _t(2, 3, -1.0, sym="B")], 0.01, 10.0)
    assert s["final"] == pytest.approx(1.02 - 0.0102) and s["taken"] == 2
    assert s["max_dd"] == pytest.approx(0.0102 / 1.02)
    both = RS.simulate([_t(0, 2, -1.0, sym="A"), _t(1, 3, -1.0, sym="B")], 0.01, 10.0)
    assert both["final"] == pytest.approx(0.98), "одновременные позиции — от одного капитала"


def test_marks_catch_the_giveback_of_open_profit():
    t = _t(0, 5, 1.0, marks=[(1, 3.0), (2, -0.5)])
    s = RS.simulate([t], 0.01, 10.0)
    assert s["final"] == pytest.approx(1.01)
    assert s["max_dd"] == pytest.approx(1 - 0.995 / 1.03), "пик +3R открытой прибыли → −0.5R"
    assert RS.simulate([_t(0, 5, 1.0)], 0.01, 10.0)["max_dd"] == 0.0


def test_leverage_limit_and_busy_symbol_skip_entries_like_the_book():
    # стоп 2% при риске 1% → номинал 0.5 капитала; плечо 1 — третья не входит
    s = RS.simulate([_t(0, 5, 1, sym="A"), _t(1, 5, 1, sym="B"), _t(2, 5, 1, sym="C")], 0.01, 1.0)
    assert (s["taken"], s["skipped_margin"]) == (2, 1)
    s = RS.simulate([_t(0, 5, 1, sym="A"), _t(1, 3, 1, sym="A"), _t(6, 7, 1, sym="A")], 0.01, 10.0)
    assert (s["taken"], s["skipped_symbol"]) == (2, 1)


def test_marks_are_taken_at_utc_midnights_net_of_costs():
    cs = [[T0 + i * DAY, 100.0, 101.0, 99.0, 100.0, 1.0] for i in range(30)] + [
        [T0 + 30 * DAY, 100.0, 101.0, 99.0, 100.0, 1],
        [T0 + 31 * DAY, 100.0, 104.0, 99.5, 103.0, 1],
        [T0 + 32 * DAY, 103.0, 103.5, 95.0, 95.5, 1],
        [T0 + 33 * DAY, 95.5, 96.0, 95.0, 95.5, 1]]
    D = W.SymbolData("X/USDT", cs, "1d", 0.1, keep_diag=True)
    p = de.parse_params("n20.channel.ema0.adx0.chop0")
    r, xj, _h = D.sim(20, "channel", 30, "long")
    t = RS._trade(D, p, 30, xj, "long", r)
    assert t[3] == pytest.approx(4.0) and t[0] == T0 + 30 * DAY
    old = RS.H.FUNDING_PER_DAY_PCT
    try:
        RS.H.FUNDING_PER_DAY_PCT = 0.0
        marks = RS._marks(D, 30, xj, "long", D.diag(20, "channel", 30, "long"))
    finally:
        RS.H.FUNDING_PER_DAY_PCT = old
    assert [m[0] % DAY for m in marks] == [0] * len(marks) and len(marks) == xj - 30
    assert marks[0][1] == pytest.approx((0.0 - 0.1) / 4) and marks[1][1] == pytest.approx((3.0 - 0.1) / 4)


# ── сделки вне выборки ──────────────────────────────────────────────────────

def _wfo_of(res, group="base"):
    g = res["groups"][group]
    return {"grid": de.WFO_GRID_ID, "sides": g["sides"], "folds": g["folds"]}


def test_out_of_sample_trades_are_exactly_those_of_the_walk_forward():
    data = _data()
    now = T0 + 1501 * DAY
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups={"base": sorted(data), "ext": []}, now_ms=now)
    wfo = _wfo_of(res)
    bounds = [RS._ms(d) for d in wfo["folds"]]
    for side in ("long", "short"):
        x = wfo["sides"][side]
        trades = []
        for sym, cs in data.items():
            D = W.SymbolData(sym, cs, "1d", 0.1, keep_diag=True)
            trades += RS.oos_trades(D, side, x["per_fold"], bounds)
        assert len(trades) == x["oos"]["n"], side
        if trades:
            assert sum(t[2] for t in trades) / len(trades) == pytest.approx(x["oos"]["rule_r"], abs=1e-3)
            assert all(t[0] >= bounds[1] and t[1] > t[0] and t[3] > 0 for t in trades)


# ── бутстреп и рекомендация ─────────────────────────────────────────────────

def test_bootstrap_keeps_a_crash_together_and_is_reproducible():
    crash = [_t(1, 2, -1.0, sym=s) for s in ("A", "B", "C")]          # три стопа в один день — неделя 0
    calm = [_t(7 * w + 1, 7 * w + 2, 1.0, sym="A") for w in range(1, 6)]
    t0, t1 = T0, T0 + 42 * DAY
    a = RS.bootstrap(crash + calm, t0, t1, 7, (0.01,), 10.0, kill=0.025, paths=300, seed=1, horizon_days=7)
    b = RS.bootstrap(crash + calm, t0, t1, 7, (0.01,), 10.0, kill=0.025, paths=300, seed=1, horizon_days=7)
    assert a == b and a["blocks"] == 6
    v = a["by_risk"][0.01]
    assert v["dd_p99"] == pytest.approx(0.03), "три одновременных стопа — одна просадка 3%, не порознь"
    assert 0.08 < v["p_kill"] < 0.3, "неделя обвала — примерно каждая шестая траектория"
    assert RS.bootstrap(crash, t0, t0 + 10 * DAY, 7, (0.01,), 10.0, kill=0.5)["error"]


def test_recommendation_is_the_largest_risk_within_both_limits(monkeypatch):
    monkeypatch.setattr(RS, "DD_P95_MAX", 0.10)
    monkeypatch.setattr(RS, "DD_P99_MAX", 0.20)
    by = {0.002: {"dd_p95": 0.05, "dd_p99": 0.10}, 0.005: {"dd_p95": 0.09, "dd_p99": 0.15},
          0.0075: {"dd_p95": 0.09, "dd_p99": 0.25}, 0.01: {"dd_p95": 0.20, "dd_p99": 0.30}}
    assert RS.recommend(by) == 0.005
    assert RS.recommend({0.01: {"dd_p95": 0.5, "dd_p99": 0.6}}) is None


def test_run_takes_only_accepted_sides_of_the_current_grid():
    data = _data()
    now = T0 + 1501 * DAY
    groups = {"base": sorted(data), "ext": []}
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)
    wfo = {"base": _wfo_of(res)}
    wfo["base"]["sides"]["long"]["verdict"] = "accept"
    wfo["base"]["sides"]["short"]["verdict"] = "reject"
    out = RS.run("1d", wfo, groups, lambda s: data[s], lambda s: 0.1, now, paths=40)
    assert [(a["group"], a["side"]) for a in out["accepted"]] == [("base", "long")]
    assert out["oos"]["trades"] == wfo["base"]["sides"]["long"]["oos"]["n"]
    assert [r["risk_pct"] for r in out["rows"]] == [round(x * 100, 3) for x in RS.RISKS]
    assert out["full"]["trades"] > 0 and out["bootstrap"]["block_days"] == 30
    p95 = [r["boot"]["dd_p95"] for r in out["rows"]]
    assert p95 == sorted(p95), "просадка растёт с риском"
    best = RS.recommend({x: r["boot"] for x, r in zip(RS.RISKS, out["rows"])})
    assert out["recommended_risk_pct"] == (round(best * 100, 3) if best else None)
    assert out["risk_now_pct"] == de.risk_pct_for("1d")

    wfo["base"]["grid"] = "wfo-old"
    old = RS.run("1d", wfo, groups, lambda s: data[s], lambda s: 0.1, now, paths=10)
    assert old["stale_groups"] == ["base"] and old["rows"] == [] and old["note"]


def test_recent_block_is_the_last_fold_only_and_does_not_move_the_recommendation():
    """(#donchian-recalc-2026-12-28) Блок «последний фолд» — те же факт и
    бутстреп только по сделкам последнего проверочного фолда; общая
    рекомендация считается как раньше, по всем сделкам вне выборки."""
    data = _data()
    now = T0 + 1501 * DAY
    groups = {"base": sorted(data), "ext": []}
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)
    wfo = {"base": _wfo_of(res)}
    wfo["base"]["sides"]["long"]["verdict"] = "accept"
    wfo["base"]["sides"]["short"]["verdict"] = "reject"
    out = RS.run("1d", wfo, groups, lambda s: data[s], lambda s: 0.1, now, paths=40)
    bounds = [RS._ms(d) for d in wfo["base"]["folds"]]
    trades = []
    for sym, cs in data.items():
        D = W.SymbolData(sym, cs, "1d", 0.1, keep_diag=True)
        trades += RS.oos_trades(D, "long", wfo["base"]["sides"]["long"]["per_fold"], bounds)
    last = [t for t in trades if t[0] >= bounds[-2]]      # последний фолд: [B_k-1, конец)
    rec = out["recent"]
    assert rec["from"] == wfo["base"]["folds"][-2] and rec["trades"] == len(last) > 0
    assert rec["avg_r"] == pytest.approx(sum(t[2] for t in last) / len(last), abs=1e-4)
    assert [r["risk_pct"] for r in rec["rows"]] == [round(x * 100, 3) for x in RS.RISKS]
    if rec["bootstrap_error"] is None:
        best = RS.recommend({x: r["boot"] for x, r in zip(RS.RISKS, rec["rows"])})
        assert rec["recommended_risk_pct"] == (round(best * 100, 3) if best else None)
    best_all = RS.recommend({x: r["boot"] for x, r in zip(RS.RISKS, out["rows"])})
    assert out["recommended_risk_pct"] == (round(best_all * 100, 3) if best_all else None)
    assert out["oos"]["trades"] == len(trades) > len(last)


def test_worker_writes_nothing_into_books(monkeypatch):
    from services import candle_store, tp_reachability

    data = _data()
    now = T0 + 1501 * DAY
    groups = {"base": sorted(data), "ext": []}
    res = W.evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, now_ms=now)
    wfo = {"base": _wfo_of(res)}
    wfo["base"]["sides"]["long"]["verdict"] = "accept"

    class Book:
        def __init__(self):
            self.wfo = wfo

    def no(*_a, **_k):
        raise AssertionError("расчёт риска не пишет в книги")

    monkeypatch.setattr(de, "get_book", lambda tf, market=None: Book())
    monkeypatch.setattr(de.DonchianBook, "record_wfo", no)
    monkeypatch.setattr(de.DonchianBook, "record_validation", no)
    monkeypatch.setattr(tt, "_groups", lambda: groups)
    monkeypatch.setattr(tt, "_load", lambda s, tf, days: data[s])
    monkeypatch.setattr(tp_reachability, "round_trip_cost_pct", lambda s: 0.1)
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: None)
    monkeypatch.setattr(RS, "PATHS", 20)
    try:
        RS._worker("4h")
        assert RS._STATE["status"] == "done", RS._STATE
        assert RS.start_or_get("4h")["status"] == "done"
        assert RS._RESULTS["4h"]["bootstrap"]["paths"] == 20
    finally:
        RS._RESULTS.pop("4h", None)
        RS._STATE.clear()
        RS._STATE.update({"status": "idle"})


def test_risk_sim_wfo_probe_and_tf_test_take_turns(monkeypatch):
    monkeypatch.setattr(W, "_stored", lambda tf: None)
    monkeypatch.setattr(tt, "_stored", lambda tf: None)
    try:
        for st, name in ((W._STATE, "donchian-wfo"), (P._STATE, "donchian-probe"), (tt._STATE, "donchian-tf-test")):
            st.clear()
            st.update({"status": "running", "tf": "1h", "key": "x", "started_at": time.time()})
            r = RS.start_or_get("4h", refresh=True)
            assert r["status"] == "busy" and r["running"] == name, name
            st.clear()
            st.update({"status": "idle"})
        RS._STATE.clear()
        RS._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        assert RS.start_or_get("1h")["status"] == "computing"
        assert RS.start_or_get("4h", refresh=True)["running"] == "donchian-risk-sim"
        W._RESULTS.pop("4h", None)
        assert W.start_or_get("4h", refresh=True)["running"] == "donchian-risk-sim"
        assert P.start_or_get("15m", refresh=True)["running"] == "donchian-risk-sim"
        RS._RESULTS["4h"] = {"tf": "4h", "rows": []}
        assert RS.start_or_get("4h")["status"] == "done", "готовый итог отдаётся, пока считается другой ТФ"
    finally:
        for st in (W._STATE, P._STATE, tt._STATE, RS._STATE):
            st.clear()
            st.update({"status": "idle"})
        RS._RESULTS.pop("4h", None)
    assert RS.start_or_get("2h")["status"] == "error"


# ── риск книги по таймфрейму ────────────────────────────────────────────────

class Market:
    def __init__(self, bars, price):
        self.bars, self.price = bars, price

    def ohlcv_since(self, symbol, tf, since, limit):
        return [b for b in self.bars.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


@pytest.fixture
def cfg(monkeypatch):
    de.DonchianEngine._inst = None
    de._BOOKS.clear()
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.0))
    for k, v in {"DONCHIAN_SYMBOLS": "A/USDT", "DONCHIAN_EXTRA_SYMBOLS": "", "DONCHIAN_TIMEFRAMES": "4h,1h",
                 "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_RISK_BY_TF": "",
                 "DONCHIAN_EXECUTION_MODE": "paper", "DONCHIAN_LIVE_MAX_RISK_PCT": 1.0,
                 "DONCHIAN_STOP_ATR": 2.0, "DONCHIAN_MAX_LEVERAGE": 10.0}.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield
    de._BOOKS.clear()


def test_risk_by_timeframe_overrides_the_common_risk(cfg, monkeypatch):
    assert de.risk_pct_for("4h") == 1.0, "пусто — у всех общий риск"
    monkeypatch.setattr(settings, "DONCHIAN_RISK_BY_TF", "1d:1.0, 4h:0.5,1h:0.35,15m:x,5m:-1", raising=False)
    assert (de.risk_pct_for("4h"), de.risk_pct_for("1h"), de.risk_pct_for("1d")) == (0.5, 0.35, 1.0)
    assert de.risk_pct_for("15m") == de.risk_pct_for("5m") == de.risk_pct_for("1w") == 1.0, \
        "запись без числа или с неположительным — общий риск"


def test_book_sizes_and_shows_the_risk_of_its_timeframe(cfg, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_RISK_BY_TF", "4h:0.5", raising=False)
    book = de.DonchianBook("4h", Market({}, {}))
    p = book._try_open("A/USDT", "long", 100.0, 2.0, T0, {}, T0, "paper", None)
    assert p["risk_usd"] == pytest.approx(0.005 * 1000.0) and p["notional"] == pytest.approx(5.0 / 0.04)
    assert book.snapshot(with_prices=False)["rule"]["risk_pct"] == 0.5
    other = de.DonchianBook("1h", Market({}, {}))
    q = other._try_open("A/USDT", "long", 100.0, 2.0, T0, {}, T0, "paper", None)
    assert q["risk_usd"] == pytest.approx(0.01 * 1000.0)


def test_live_ceiling_checks_the_risk_of_the_book_timeframe(cfg, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_RISK_BY_TF", "4h:2.0", raising=False)
    four, one = de.DonchianBook("4h", Market({}, {})), de.DonchianBook("1h", Market({}, {}))
    assert any("риск 2%" in b for b in dl.live_blockers(four))
    assert not any(b.startswith("риск ") for b in dl.live_blockers(one))


def test_risk_sim_endpoint_is_registered():
    from routers import analytics

    paths = {getattr(r, "path", "") for r in analytics.router.routes}
    assert any(p.endswith("/donchian-risk-sim") for p in paths)


# ── в деньги — только сторона со своим accept (#donchian-sides-money-2026-12-17) ──

def _rule_0712(book, long, short, grid=None, cell="n20.channel.ema0.adx0.chop0"):
    book.validation = {"base": {"none": {"verdict": "accept", "rule": de.rule_params(), "symbols": ["A/USDT"]}}}
    book.wfo = {"base": {"grid": grid or de.WFO_GRID_ID,
                         "refs": {"rule_0712": {"cell": cell, "long": {"verdict": {"verdict": long}},
                                                "short": {"verdict": {"verdict": short}}}}}}
    return book


def test_rule_0712_side_goes_above_paper_only_with_its_own_accept(cfg, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "4h", raising=False)
    book = _rule_0712(de.DonchianBook("4h", Market({}, {})), "accept", "reject")
    assert dl.rule_side_verdict(book, "base", "long") == "accept"
    assert dl.entry_mode(book, "A/USDT", "long") == "dry_run"
    assert dl.entry_mode(book, "A/USDT", "short") == "paper", "шорт без своего accept — бумага"
    assert dl.validated_groups(book) == ["base"]

    book.wfo = {}
    assert dl.entry_mode(book, "A/USDT", "long") == "paper", "замера сторон нет — бумага"
    _rule_0712(book, "accept", "accept", grid="wfo-old")
    assert dl.entry_mode(book, "A/USDT", "long") == "paper", "замер со старой сеткой не в счёт"
    _rule_0712(book, "accept", "accept", cell="n55.channel.ema0.adx0.chop0")
    assert dl.rule_side_verdict(book, "base", "long") is None, "опорная клетка — не правило книги"
    _rule_0712(book, "accept", "accept")
    monkeypatch.setattr(settings, "DONCHIAN_ENTRY_N", 55, raising=False)
    assert dl.rule_side_verdict(book, "base", "long") is None and dl.validated_groups(book) == []


def test_blueprint_pins_the_risk_by_timeframe_of_the_code():
    from pathlib import Path

    from core.config import Settings

    text = (Path(__file__).resolve().parents[3] / "render.yaml").read_text(encoding="utf-8")
    lines = text.splitlines()
    i = next(n for n, s in enumerate(lines) if s.strip() == "- key: DONCHIAN_RISK_BY_TF")
    value = lines[i + 1].split("value:", 1)[1].strip().strip('"')
    default = Settings.model_fields["DONCHIAN_RISK_BY_TF"].default
    assert value == default, "render.yaml и дефолт кода — одно число"
    cap = Settings.model_fields["DONCHIAN_LIVE_MAX_RISK_PCT"].default
    for part in default.split(","):
        tf, _, pct = part.partition(":")
        assert tf in de.TF_MS and 0 < float(pct) <= cap, part
