"""Сетка v2 (#grid-v2-2026-12-05): механика ячеек на ручных свечах."""
import pytest

from services import grid_v2 as g


def _spec(**kw):
    base = dict(lower=90.0, upper=110.0, grids=4, mode="neutral", spacing="arithmetic",
                investment=100.0, leverage=1.0, maker_fee=0.0, taker_fee=0.0, slippage=0.0)
    base.update(kw)
    return g.GridSpec(**base)


def test_levels_arithmetic_and_geometric():
    assert g.levels(_spec()) == pytest.approx([90, 95, 100, 105, 110])
    lv = g.levels(_spec(spacing="geometric", lower=100, upper=121, grids=2))
    assert lv == pytest.approx([100, 110, 121])
    assert g.step_pct(_spec(spacing="geometric", lower=100, upper=121, grids=2)) == pytest.approx(10.0)


def test_neutral_grid_earns_on_oscillation_without_start_position():
    st = g.start(_spec(), 100.0)
    assert st.position() == 0
    q = st.cells[0].qty
    # вниз до 94: покупка на 95; вверх до 101: продажа на 100 → +5·q
    g.run_bar(st, 100, 100, 94, 94)
    assert st.position() == pytest.approx(q)
    g.run_bar(st, 94, 101, 94, 101)
    assert st.round_trips == 1 and st.realized == pytest.approx(5 * q)
    # вверх до 106: шорт на 105; вниз до 99: откуп на 100 → ещё +5·q
    g.run_bar(st, 101, 106, 101, 106)
    assert st.position() == pytest.approx(-q)
    g.run_bar(st, 106, 106, 99, 99)
    assert st.round_trips == 2 and st.realized == pytest.approx(10 * q)


def test_long_grid_buys_cells_above_start_and_sells_them_on_the_way_up():
    st = g.start(_spec(mode="long"), 100.0)
    q = st.cells[0].qty
    assert st.position() == pytest.approx(2 * q)          # ячейки 100–105 и 105–110
    g.run_bar(st, 100, 110, 100, 110)
    assert st.position() == 0 and st.realized == pytest.approx(5 * q + 10 * q)


def test_a_cell_does_not_close_in_the_bar_it_opened():
    st = g.start(_spec(), 100.0)
    # 100 → 94 → 101: покупка на 95; продажа на 100 — только со следующей свечи
    g.run_bar(st, 100, 101, 94, 101)
    assert st.round_trips == 0 and st.position() > 0
    g.run_bar(st, 101, 101, 100.5, 100.8)       # цена уже выше 100, но касания нет
    assert st.round_trips == 0
    g.run_bar(st, 100.8, 101, 99.9, 100.2)
    assert st.round_trips == 1 and st.position() == 0


def test_stop_below_range_closes_everything_at_the_stop():
    st = g.start(_spec(stop_lower=85.0), 100.0)
    q = st.cells[0].qty
    g.run_bar(st, 100, 100, 80, 80)
    assert st.stopped == "stop_lower" and st.position() == 0
    # купили на 95 и 90, закрыли на 85: (85−95 + 85−90)·q
    assert st.realized == pytest.approx(-15 * q)
    g.run_bar(st, 80, 120, 80, 120)                       # после стопа бот стоит
    assert st.realized == pytest.approx(-15 * q)


def test_fees_and_profit_per_grid():
    sp = _spec(maker_fee=0.0002)
    assert g.profit_per_grid_pct(sp) == pytest.approx(g.step_pct(sp) - 0.04)
    st = g.start(sp, 100.0)
    g.run_bar(st, 100, 100, 94, 94)
    g.run_bar(st, 94, 101, 94, 101)
    q = st.cells[0].qty
    assert st.realized == pytest.approx(5 * q - q * (95 + 100) * 0.0002)


def test_leverage_liquidates_a_one_sided_book():
    st = g.start(_spec(leverage=20.0, mode="long", lower=90, upper=110), 100.0)
    g.run_bar(st, 100, 100, 70, 70)
    assert st.stopped == "liquidated" and st.equity(70) == pytest.approx(0.0, abs=1e-9)


def test_auto_spec_uses_only_history_and_respects_fee_floor():
    hist = [[i, 100, 101, 99, 100 + (i % 10) * 0.2, 1] for i in range(300)]
    sp = g.auto_spec(hist, price=100.5)
    assert sp.lower < 100.5 < sp.upper
    assert g.step_pct(sp) >= 0.25 - 1e-9 and sp.stop_lower < sp.lower and sp.stop_upper > sp.upper


def test_walk_forward_restarts_and_reports_halves():
    import math
    cs = []
    for i in range(2000):           # синус ±2%: сетка должна зарабатывать
        p = 100 * (1 + 0.02 * math.sin(i / 15))
        cs.append([i * 300000, p, p * 1.001, p * 0.999, p, 1])
    rep = g.walk_forward(cs, fit_hours=24, run_hours=24, leverage=2.0)
    assert rep["grids_run"] >= 3 and rep["round_trips"] > 0
    assert rep["mean_return_pct"] > 0 and len(rep["mean_return_pct_halves"]) == 2


def test_candle_store_pages_and_caches(tmp_path, monkeypatch):
    import time
    from services import candle_store as cs

    monkeypatch.setattr(cs, "_DIR", tmp_path)
    cs._MEM.clear()
    now = int(time.time() * 1000) // 300_000 * 300_000
    all_c = [[now - i * 300_000, 1, 2, 0.5, 1.5, 10] for i in range(1, 700)][::-1]
    calls = []

    class M:
        def ohlcv_since(self, sym, tf, since, limit):
            calls.append(since)
            return [c for c in all_c if c[0] >= since][:limit]

    got = cs.get("X/USDT", tf="5m", days=2, market=M())
    assert len(got) == 2 * 288 - 1 or len(got) >= 570
    n = len(calls)
    cs.get("X/USDT", tf="5m", days=2, market=M())        # из кеша: только хвост
    assert len(calls) - n <= 1


def test_grid_v2_routes_are_registered():
    import main

    paths = set(main.app.openapi()["paths"])
    assert "/grid/v2/backtest" in paths and "/grid/v2/compare" in paths


def test_walk_forward_splits_grid_income_from_direction():
    import math
    cs = []
    for i in range(4000):           # падение 30% + колебания: шорт-сетка «выигрывает» бетой
        p = 100 * (1 - 0.3 * i / 4000) * (1 + 0.01 * math.sin(i / 10))
        cs.append([i * 300000, p, p * 1.001, p * 0.999, p, 1])
    rep = g.walk_forward(cs, fit_hours=24, run_hours=24, mode="short", leverage=1.0)
    ab = rep["alpha_beta"]
    assert ab["beta"] < 0 and ab["mean_underlying_pct"] < 0
    assert set(rep["grids"][0]) >= {"underlying_pct", "return_pct"}


def test_robustness_selects_on_first_half_and_checks_holdout():
    import math
    def series(phase):
        out = []
        for i in range(5000):
            p = 100 * (1 + 0.02 * math.sin(i / 15 + phase))
            out.append([i * 300000, p, p * 1.001, p * 0.999, p, 1])
        return out
    data = {"A": series(0), "B": series(1), "C": series(2)}
    rep = g.robustness(data, select_symbols=["A", "B"], holdout_symbols=["C"],
                       fit_hours=24, run_hours=24)
    assert rep["configs"] == 27 and rep["best_on_first_half"] is not None
    assert "C" in rep["holdout"] and rep["holdout"]["C"]["grids_run"] > 0
