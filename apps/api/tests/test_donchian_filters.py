"""(#donchian-filters-2026-12-07) Фильтры боковика: индикаторы по закрытым
барам, фильтр режет сигналы, отчёт сравнивает отсечённые и оставленные."""
import random

from services import donchian_filters as df
from services import donchian_portfolio as dp

D = dp.DAY_MS


def _series(n, *, seed, drift=0.0, vol=0.02, volume=None):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n):
        o = px
        c = o * (1 + drift + rnd.gauss(0, vol))
        v = volume(i) if volume else 1000.0
        out.append([i * D, o, max(o, c) * 1.003, min(o, c) * 0.997, c, v])
        px = c
    return out


def test_adx_high_in_steady_trend_low_in_noise():
    trend = dp.adx(_series(300, seed=1, drift=0.01, vol=0.003))
    noise = dp.adx(_series(300, seed=2, vol=0.02))
    assert trend[-1] > 40 and noise[-1] < 30
    assert all(v is None for v in trend[:27])


def test_sma200_filter_follows_side_and_needs_history():
    cs = _series(260, seed=3, drift=0.005, vol=0.005)
    ind = dp.indicators(cs)
    assert dp.filter_pass("sma200", ind, 250, "long") and not dp.filter_pass("sma200", ind, 250, "short")
    assert not dp.filter_pass("sma200", ind, 100, "long")          # SMA200 ещё нет


def test_volume_filter_compares_with_previous_20_days():
    cs = _series(60, seed=4, volume=lambda i: 5000.0 if i == 50 else 1000.0)
    ind = dp.indicators(cs)
    assert dp.filter_pass("volume", ind, 50, "long") and not dp.filter_pass("volume", ind, 49, "long")


def test_filter_reduces_portfolio_entries_and_report_has_verdicts():
    data = {f"S{i}": _series(700, seed=10 + i, vol=0.03) for i in range(4)}
    base = dp.simulate(data, risk=0.005, dir_cap=None, cost_fn=lambda s: 0.1)
    filt = dp.simulate(data, risk=0.005, dir_cap=None, cost_fn=lambda s: 0.1, filt="adx20")
    assert len(filt["trades"]) < len(base["trades"])
    out = df.run(data, cost_fn=lambda s: 0.1)
    assert set(out["verdict"]) == set(dp.FILTERS)
    f = out["trades"]["filters"]["sma200"]["all"]
    assert f["kept_n"] + f["removed_n"] == out["trades"]["trades"]
    assert "risk2%.volume" in out["portfolio"] and "mar_not_worse_both_halves" in out["portfolio"]["risk2%.adx20"]
