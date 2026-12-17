"""(#donchian-probe-2026-12-17) Проба фиксированных клеток Дончиана: механика
и контроль опорных клеток подбора, разбор выхода (причина, издержки, лучший
ход), набор be05 задан в коде до замера; в книги проба не пишет и сетку
подбора не меняет.

Тесты проверяют процедуру, а не «выгодность» чисел: вердикт сверяется по
структуре, пороги нигде не зашиты."""
from __future__ import annotations

import math
import random
import time

import pytest

from services import donchian_engine as de
from services import donchian_probe as P
from services import donchian_tf_test as tt
from services import donchian_wfo as W
from services import htf_trend_test as H

DAY = de.DAY_MS
T0 = 1_600_000_000_000 // DAY * DAY
AT05 = "at05_10_12_06"
REASONS = {"stop", "be", "trail", "reverse", "channel", "time"}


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


def _data(n_sym=11, n=900, seed=0):
    return {f"S{i:02d}/USDT": _walk(n, seed + i) for i in range(n_sym)}


def _flat(n):
    return [[T0 + i * DAY, 100.0, 101.0, 99.0, 100.0, 1.0] for i in range(n)]


def _bar(i, o, h, l, c):
    return [T0 + i * DAY, o, h, l, c, 1.0]


def _one(cs, exit_kind, n=20):
    """Сделка лонга с открытия бара 30: ATR 2 (диапазон баров 2), вход 100 →
    стоп 96, R = 4; издержки круга 0.1% → безубыток 100.1."""
    D = W.SymbolData("X/USDT", cs, "1d", 0.1, keep_diag=True)
    res = D.sim(n, exit_kind, 30, "long")
    return res, D.diag(n, exit_kind, 30, "long")


def test_be05_set_is_fixed_before_the_run_and_does_not_touch_the_grid():
    keys, err = P.parse_cells()
    assert err is None and keys == P.PROBE_SETS[P.DEFAULT_SET] and len(keys) == 6
    assert W.REFS["rule_0712"] in keys, "вход правила 07.12 с его выходом — точка отсчёта"
    assert f"n20.{AT05}.ema0.adx0.chop0" in keys and f"n55.{AT05}.ema200.adx20.chop40" in keys
    assert de.parse_atrail(AT05) == {"be_r": 0.5, "act_r": 1.0, "k": 1.2, "tight_k": 0.6,
                                     "tight_r": de.TIGHTEN_R}
    assert de.live_exit_ok(AT05)
    assert AT05 not in de.WFO_GRID["exit"], "проба не меняет сетку подбора — выбор книг прежний"
    one, err = P.parse_cells(f"n20.{AT05}.ema0.adx0.chop0, n20.{AT05}.ema0.adx0.chop0")
    assert err is None and one == [f"n20.{AT05}.ema0.adx0.chop0"]


def test_exit_reasons_costs_and_best_move(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    entry = _bar(30, 100.0, 101.0, 99.0, 100.0)

    # +0.625R → стоп в безубыток 100.1; откат → выход в безубытке, ≈ 0R
    (r, _x, _h), d = _one(_flat(30) + [entry, _bar(31, 100, 102.5, 99.5, 102), _bar(32, 102, 102.2, 99, 99.5),
                                       _bar(33, 99.5, 100, 99, 99.5)], AT05)
    assert d["reason"] == "be" and r == pytest.approx(0.0, abs=1e-9)
    assert d["mfe_r"] == pytest.approx(0.625) and d["cost_r"] == pytest.approx(0.025) and d["funding_r"] == 0

    # сразу вниз → исходный стоп 96: −1R и издержки
    (r, _x, _h), d = _one(_flat(30) + [entry, _bar(31, 100, 100.5, 95, 95.5), _bar(32, 95.5, 96, 95, 95.5)], AT05)
    assert d["reason"] == "stop" and r == pytest.approx(-1.025)
    assert d["mfe_r"] == pytest.approx(0.25), "бар выхода в лучший ход не входит"

    # +1.125R → трейлинг 1.2 ATR от 104.5 = 102.1; откат → выход 102.1: +0.5R после издержек
    (r, _x, _h), d = _one(_flat(30) + [entry, _bar(31, 100, 104.5, 99.5, 104), _bar(32, 104, 104.2, 101.5, 102),
                                       _bar(33, 102, 102.5, 101.5, 102)], AT05)
    assert d["reason"] == "trail" and r == pytest.approx(0.5)
    assert r + d["cost_r"] + d["funding_r"] == pytest.approx(2.1 / 4), "до издержек — ход цены в R"

    # закрытие под каналом входа 20 → обратный пробой у ступенчатого, канал 10 у выхода по каналу
    drop = _flat(30) + [entry, _bar(31, 100, 100.2, 98, 98.5), _bar(32, 98.4, 99, 98, 98.6),
                        _bar(33, 98.6, 99, 98, 98.5)]
    (r, _x, _h), d = _one(drop, AT05)
    assert d["reason"] == "reverse" and r == pytest.approx((98.4 - 100 - 0.1) / 4)
    (r, _x, _h), d = _one(drop, "channel")
    assert d["reason"] == "channel" and d["mfe_r"] is None and r == pytest.approx((98.4 - 100 - 0.1) / 4)

    # ни стопа, ни канала до конца данных → предел (время)
    up = _flat(30) + [entry] + [_bar(30 + i, 100 + i, 101.2 + i, 99.5 + i, 101 + i) for i in range(1, 11)]
    (_r, x, _h), d = _one(up, "channel")
    assert d["reason"] == "time" and x == len(up) - 1


def test_diag_changes_nothing_in_the_trades_and_costs_no_memory_in_the_wfo():
    cs = _walk(900, 7)
    cells = ["n20.channel.ema0.adx0.chop0", f"n20.{AT05}.ema0.adx0.chop0", "n55.at10_15_15_08.ema0.adx0.chop0",
             "n20.trail3.ema0.adx0.chop0"]
    plain = W.SymbolData("S/USDT", cs, "1d", 0.1)
    full = W.SymbolData("S/USDT", cs, "1d", 0.1, keep_diag=True)
    seen = set()
    for key in cells:
        p = de.parse_params(key)
        a, b = list(plain.trades(p)), list(full.trades(p))
        assert a == b and a, key
        for i0, sd, r, _xj, _held in b:
            d = full.diag(int(p["n"]), p["exit"], i0, sd)
            assert d["reason"] in REASONS and d["cost_r"] > 0
            assert (d["mfe_r"] is None) == (p["exit"] == "channel")
            if d["mfe_r"] is not None:
                assert d["mfe_r"] >= 0
            seen.add(d["reason"])
    assert plain._diag == {} and plain.diag(20, "channel", 100, "long") is None
    assert {"stop", "be", "trail", "channel"} <= seen


def test_probe_measures_fixed_cells_like_the_reference_cells():
    data = _data()
    now = T0 + 901 * DAY
    groups = {"base": sorted(data), "ext": []}
    key0, key1 = W.REFS["rule_0712"], f"n20.{AT05}.ema0.adx0.chop0"
    res = P.probe_evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, cells=[key0, key1],
                           side="long", now_ms=now)
    assert res["tf"] == "1d" and res["side"] == "long" and "ext" not in res["groups"]
    g = res["groups"]["base"]
    assert g["symbols"] == sorted(data) and g["controls_per_trade"] == W.CONTROLS_PER_TRADE["1d"]

    # сделки правила — те же, что у опорной клетки подбора (контроль — своё зерно)
    store, spans = {}, {}
    for sym, cs in data.items():
        D = W.SymbolData(sym, cs, "1d", 0.1)
        spans[sym] = H._span(cs)
        W.ref_into(D, "1d", key0, W.CONTROLS_PER_TRADE["1d"], store)
    ref = W._ref_result("1d", key0, store, spans, "long")["groups"]["both.channel"]
    got = g["cells"][key0]["sides"]["long"]
    assert got["n"] == ref["rule"]["n"] > 0 and got["rule_r"] == ref["rule"]["avg_r"]
    b = got["summary"]["both.channel"]
    assert b["rule"] == ref["rule"] and b["halves"] == ref["halves"]
    assert b["symbols_positive"] == ref["symbols_positive"]
    assert got["summary"]["short.channel"]["rule"]["n"] == 0, "просили лонг — шортов в замере нет"

    for key in (key0, key1):
        c = g["cells"][key]
        x = c["sides"]["long"]
        assert set(c["sides"]) == {"long"} and x["verdict"] in ("accept", "reject", "insufficient")
        d = c["diag"]["long"]
        assert d["rule"]["n"] == x["n"] and 0 < d["ctrl"]["n"] <= x["n"] * g["controls_per_trade"]
        assert d["rule"]["avg_r"] == pytest.approx(x["rule_r"], abs=1e-3)
        assert sum(d["rule"]["exit_share"].values()) == pytest.approx(1.0, abs=0.01)
        assert d["rule"]["avg_gross_r"] == pytest.approx(
            d["rule"]["avg_r"] + d["rule"]["avg_cost_r"] + d["rule"]["avg_funding_r"], abs=0.003)
        assert (d["rule"]["mfe_reached"] is None) == (key == key0)
    rows = P.table(res)
    assert {(r["cell"], r["side"]) for r in rows} == {(key0, "long"), (key1, "long")}

    both = P.probe_evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, cells=[key1], side="both",
                            now_ms=now)["groups"]["base"]["cells"][key1]
    assert set(both["sides"]) == {"long", "short", "both"} and set(both["diag"]) == {"long", "short"}
    assert both["sides"]["both"]["n"] == both["sides"]["long"]["n"] + both["sides"]["short"]["n"]


def test_probe_writes_nothing_into_books(monkeypatch):
    from services import candle_store, tp_reachability

    data = _data()

    def no(*_a, **_k):
        raise AssertionError("проба не пишет в книги")

    monkeypatch.setattr(de.DonchianBook, "record_wfo", no)
    monkeypatch.setattr(de.DonchianBook, "record_validation", no)
    monkeypatch.setattr(tt, "_groups", lambda: {"base": sorted(data), "ext": []})
    monkeypatch.setattr(tt, "_load", lambda s, tf, days: data[s])
    monkeypatch.setattr(tp_reachability, "round_trip_cost_pct", lambda s: 0.1)
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: None)
    cells = [f"n20.{AT05}.ema0.adx0.chop0"]
    rkey = P._rkey("1d", "long", cells)
    try:
        P._worker(rkey, "1d", cells, "long")
        assert P._STATE["status"] == "done", P._STATE
        assert P._RESULTS[rkey]["table"] and P._RESULTS[rkey]["groups"]["base"]["cells"]
        assert P.start_or_get("1d", cells=cells[0])["status"] == "done"
    finally:
        P._RESULTS.pop(rkey, None)
        P._STATE.clear()
        P._STATE.update({"status": "idle"})


def test_probe_wfo_and_tf_test_take_turns(monkeypatch):
    monkeypatch.setattr(W, "_stored", lambda tf: None)
    monkeypatch.setattr(tt, "_stored", lambda tf: None)
    cells = P.PROBE_SETS[P.DEFAULT_SET]
    try:
        W._STATE.clear()
        W._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        r = P.start_or_get("15m", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-wfo"
        W._STATE.clear()
        W._STATE.update({"status": "idle"})
        tt._STATE.clear()
        tt._STATE.update({"status": "running", "tf": "1h", "started_at": time.time()})
        r = P.start_or_get("15m", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-tf-test"
        tt._STATE.clear()
        tt._STATE.update({"status": "idle"})
        P._STATE.clear()
        P._STATE.update({"status": "running", "key": P._rkey("5m", "long", cells), "tf": "5m",
                         "started_at": time.time()})
        assert P.start_or_get("5m")["status"] == "computing", "тот же прогон — идёт"
        r = P.start_or_get("15m", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-probe"
        W._RESULTS.pop("4h", None)
        r = W.start_or_get("4h", refresh=True)
        assert r["status"] == "busy" and r["running"] == "donchian-probe", "подбор ждёт пробу"
        P._RESULTS[P._rkey("15m", "long", cells)] = {"tf": "15m", "groups": {}, "table": []}
        assert P.start_or_get("15m")["status"] == "done", "готовый итог отдаётся, пока идёт другая проба"
    finally:
        for st in (W._STATE, tt._STATE, P._STATE):
            st.clear()
            st.update({"status": "idle"})
        P._RESULTS.pop(P._rkey("15m", "long", cells), None)


def test_bad_requests_are_refused_before_any_run():
    assert P.start_or_get("2h")["status"] == "error"
    assert P.start_or_get("15m", side="up")["status"] == "error"
    assert P.start_or_get("15m", cells="n20.zzz.ema0.adx0.chop0")["status"] == "error"
    assert P.start_or_get("15m", preset="nope")["status"] == "error"
    many = ",".join(f"n{n}.{ex}.ema0.adx0.chop0" for n in (10, 20, 55)
                    for ex in ("channel", "at10_15_15_08", "at10_20_20_10", "at15_25_25_12", AT05))
    assert P.start_or_get("15m", cells=many)["status"] == "error"
    assert P._STATE.get("status") != "running"


def test_probe_endpoint_is_registered():
    from routers import analytics

    paths = {getattr(r, "path", "") for r in analytics.router.routes}
    assert any(p.endswith("/donchian-probe") for p in paths)
