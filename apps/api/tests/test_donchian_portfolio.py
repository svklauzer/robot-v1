"""(#donchian-portfolio-2026-12-07) Портфель Дончиана: размер от риска,
лимит направления, лимит маржи, переоценка и итоги по капиталу."""
import random

from services import donchian_portfolio as dp

D = dp.DAY_MS


def _flat_then_trend(n=200, *, up_from=60, step=0.01, seed=0, noise=0.002):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n):
        o = px
        d = step if i >= up_from else 0.0
        c = o * (1 + d + rnd.gauss(0, noise))
        out.append([i * D, o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1.0])
        px = c
    return out


def test_long_breakout_trend_grows_equity_and_books_one_risk_unit_sizing():
    cs = _flat_then_trend()
    res = dp.simulate({"A": cs}, risk=0.01, dir_cap=None, cost_fn=lambda s: 0.0, sides=("long",))
    assert res["curve"][-1][1] > 1.2
    assert res["max_concurrent"] == 1
    # убыток до стопа = 1% капитала: размер = риск / ширина стопа
    assert res["trades"] == [] or all(t["r"] > -1.05 for t in res["trades"])


def test_direction_cap_limits_same_side_risk():
    data = {f"S{i}": _flat_then_trend(seed=i) for i in range(6)}
    free = dp.simulate(data, risk=0.02, dir_cap=None, cost_fn=lambda s: 0.0)
    capped = dp.simulate(data, risk=0.02, dir_cap=0.05, cost_fn=lambda s: 0.0)
    assert free["max_same_direction"] >= 5
    assert free["max_open_risk_one_direction"] > 0.06
    assert capped["max_open_risk_one_direction"] <= 0.05 + 1e-9 and capped["skipped_dir_cap"] > 0


def test_margin_limit_skips_entries_beyond_leverage():
    data = {f"S{i}": _flat_then_trend(seed=i, noise=0.0005) for i in range(6)}
    res = dp.simulate(data, risk=0.02, dir_cap=None, cost_fn=lambda s: 0.0)
    assert res["max_notional_to_equity"] <= dp.LEVERAGE + 1e-6
    assert res["skipped_margin"] > 0      # узкий стоп: номинал упирается в плечо


def test_metrics_on_known_curve():
    curve = [(i * D, 1.0 + 0.001 * i) for i in range(400)]
    curve[200] = (200 * D, 0.9)
    m = dp._metrics(curve)
    assert m["max_drawdown"] < -0.1 and m["cagr"] > 0 and m["final_multiple"] > 1.3


def test_run_reports_grid_of_risk_and_caps():
    data = {f"S{i}": _flat_then_trend(seed=i) for i in range(3)}
    out = dp.run(data, cost_fn=lambda s: 0.1)
    assert len(out["variants"]) == 2 * len(dp.RISKS) * len(dp.DIR_CAPS)
    v = out["variants"]["both.risk1%.capnone"]
    assert {"cagr", "max_drawdown", "halves", "skipped_margin"} <= set(v)
