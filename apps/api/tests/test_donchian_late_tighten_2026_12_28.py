"""(#donchian-late-tighten-2026-12-28) Проба позднего сжатия выхода: выход по
каналу, а когда лучший ход сделки дошёл до порога — канал выхода теснее
(cx…) или трейлинг (ca…). Набор late задан в коде до замера; книги такие
выходы не торгуют; до порога сделка та же, что у канала.

Тесты проверяют механику, а не «выгодность»: пороги вердикта не зашиты."""
from __future__ import annotations

import math
import random

import pytest

from services import donchian_engine as de
from services import donchian_probe as P
from services import donchian_wfo as W
from services import htf_trend_test as H

DAY = de.DAY_MS
T0 = 1_600_000_000_000 // DAY * DAY


def _bar(i, o, h, l, c):
    return [T0 + i * DAY, o, h, l, c, 1.0]


def _walk(n, seed, vol=0.03):
    rnd = random.Random(seed)
    px, out, drift = 100.0, [], 0.0
    for i in range(n):
        if i % 50 == 0:
            drift = rnd.gauss(0, 0.008)
        o = px
        c = max(1.0, o * math.exp(drift + rnd.gauss(0, vol)))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 3)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, vol / 3)))
        out.append([T0 + i * DAY, o, h, l, c, 1.0])
        px = c
    return out


def _spike():
    """30 ровных баров (ATR 2 → вход 100, стоп 96, R = 4), подъём на 15 баров
    до 130 (+7.6R по максимуму), затем спуск по 2 за бар."""
    cs = [_bar(i, 100.0, 101.0, 99.0, 100.0) for i in range(30)]
    cs.append(_bar(30, 100.0, 101.0, 99.0, 100.0))
    px = 100.0
    for i in range(31, 46):
        o, px = px, px + 2.0
        cs.append(_bar(i, o, px + 0.5, o - 0.5, px))
    for i in range(46, 80):
        o, px = px, px - 2.0
        cs.append(_bar(i, o, o + 0.5, px - 0.5, px))
    return cs


def test_late_set_is_fixed_and_books_cannot_trade_it():
    keys, err = P.parse_cells(preset="late")
    assert err is None and keys == P.PROBE_SETS["late"] and len(keys) == 10
    for entry in ("ema0.adx0.chop0", "ema200.adx20.chop40"):
        for ex in ("channel", "cx30_08", "cx40_08", "cx30_05", "ca30_10"):
            assert f"n55.{ex}.{entry}" in keys
    for ex in ("cx30_08", "cx40_08", "cx30_05", "ca30_10"):
        assert de.parse_params(f"n55.{ex}.ema0.adx0.chop0") is None, "книги такой выход не принимают"
        assert not de.live_exit_ok(ex) and ex not in de.EXITS and ex not in de.WFO_GRID["exit"]
    assert P.PROBE_SETS["be05"] == P.PROBE_SETS[P.DEFAULT_SET], "набор по умолчанию прежний"


def test_parse_late_tighten():
    assert W.parse_late_tighten("cx30_08") == {"trigger_r": 3.0, "exit_n": 8}
    assert W.parse_late_tighten("cx40_05") == {"trigger_r": 4.0, "exit_n": 5}
    assert W.parse_late_tighten("ca30_10") == {"trigger_r": 3.0, "trail_k": 1.0}
    for bad in ("channel", "at10_15_15_08", "cx30", "cx30_", "cx_08", "cx00_08", "ca30_00", "cxa0_08", None):
        assert W.parse_late_tighten(bad) is None, bad


def test_tightening_after_the_trigger_keeps_more_of_a_spike(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    D = W.SymbolData("X/USDT", _spike(), "1d", 0.1, keep_diag=True)
    out = {}
    for ex in ("channel", "cx30_08", "ca30_10"):
        r, xj, _held = D.sim(55, ex, 30, "long")
        out[ex] = (r, xj, D.diag(55, ex, 30, "long"))
    (r_ch, x_ch, d_ch), (r_cx, x_cx, d_cx), (r_ca, x_ca, d_ca) = out["channel"], out["cx30_08"], out["ca30_10"]
    assert d_ch["mfe_r"] >= 3.0 and d_ch["reason"] == "channel"
    assert d_cx["reason"] == "tight" and x_cx < x_ch and r_cx > r_ch
    assert d_ca["reason"] == "trail" and x_ca <= x_cx and r_ca > r_cx
    # трейлинг 1.0 ATR входа (2) от максимума 130.5 → стоп 128.5, выход по стопу на первом баре спуска
    assert r_ca == pytest.approx((128.5 - 100 - 0.1) / 4)


def test_until_the_trigger_the_trade_is_the_channel_trade():
    seen_tail = 0
    for seed in range(6):
        D = W.SymbolData("S/USDT", _walk(900, seed), "1d", 0.1, keep_diag=True)
        for i0, side in D.signals(55):
            if side != "long":
                continue
            ch = D.sim(55, "channel", i0, side)
            if ch is None:
                continue
            mfe = D.diag(55, "channel", i0, side)["mfe_r"]
            for ex, trig in (("cx30_08", 3.0), ("cx40_08", 4.0), ("cx30_05", 3.0), ("ca30_10", 3.0)):
                got = D.sim(55, ex, i0, side)
                if mfe < trig:
                    assert got == ch, (seed, i0, ex)
                else:
                    assert got[1] <= ch[1], "теснее — не позже"
                    seen_tail += 1
    assert seen_tail > 0, "в данных должны быть сделки, дошедшие до порога"


def test_tail_of_the_breakdown():
    d = P.Diag()
    base = {"cost_r": 0.02, "funding_r": 0.0}
    d.add({**base, "reason": "channel", "mfe_r": 3.5}, 1.0)
    d.add({**base, "reason": "stop", "mfe_r": 0.5}, -1.02)
    d.add({**base, "reason": "channel", "mfe_r": 5.0}, 3.0)
    tail = d.out()["tail"]
    assert tail == {"from_r": P.TAIL_R, "n": 2, "share": round(2 / 3, 3), "avg_mfe_r": 4.25,
                    "avg_r": 2.0, "avg_giveback_r": 2.25, "sum_r": 4.0}
    empty = P.Diag()
    empty.add({**base, "reason": "stop", "mfe_r": 0.1}, -1.0)
    assert empty.out()["tail"] is None


def test_probe_runs_late_cells_and_reports_totals_and_tail():
    data = {f"S{i:02d}/USDT": _walk(900, 100 + i) for i in range(11)}
    groups = {"base": sorted(data), "ext": []}
    cells = ["n55.channel.ema0.adx0.chop0", "n55.cx30_08.ema0.adx0.chop0"]
    res = P.probe_evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, cells=cells, side="long",
                           now_ms=T0 + 901 * DAY)
    rows = {r["cell"]: r for r in P.table(res)}
    assert set(rows) == set(cells)
    for key, row in rows.items():
        assert row["verdict"] in ("accept", "reject", "insufficient") and row["n"] > 0
        assert row["total_r"] == pytest.approx(row["n"] * row["rule_r"], abs=0.02 * row["n"])
        assert len(row["halves_total_r"]) == 2
        assert sum(row["halves_total_r"]) == pytest.approx(row["total_r"], abs=0.05)
        assert row["mfe_reached"] is not None
    ch, cx = rows[cells[0]], rows[cells[1]]
    assert ch["tail"] is not None and ch["tail"]["n"] > 0, "в данных есть сделки, дошедшие до +3R"
    assert "tight" in cx["exit_share"] and "tight" not in ch["exit_share"]
