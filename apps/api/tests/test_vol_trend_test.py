"""(#vol-trend-test-2026-12-05) Замер «тренд + разгон волатильности»: нет
заглядывания вперёд, на случайном блуждании нет края, на дрейфе вниз после
всплеска шорт плюсовой, издержки вычитаются."""
import random

from services import vol_trend_test as vt

H = vt.BAR_MS


def _walk(n, *, seed, drift=0.0, vol=0.004, surge_at=None, surge_len=0, surge_vol=0.02, surge_drift=0.0):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n):
        in_surge = surge_at is not None and surge_at <= i < surge_at + surge_len
        v = surge_vol if in_surge else vol
        d = surge_drift if in_surge else drift
        o = px
        c = o * (1 + d + rnd.gauss(0, v))
        hi = max(o, c) * (1 + abs(rnd.gauss(0, v / 3)))
        lo = min(o, c) * (1 - abs(rnd.gauss(0, v / 3)))
        out.append([i * H, o, hi, lo, c, 1.0])
        px = c
    return out


def test_simulate_books_stop_before_target_in_one_bar_and_costs():
    cs = [[0, 100, 100, 100, 100, 1], [H, 100, 103, 97, 100, 1]] + [[(i + 2) * H, 100, 100, 100, 100, 1]
                                                                      for i in range(5)]
    r = vt.simulate(cs, [None] * len(cs), 1, side="short", risk_pct=2.0, cost_pct=0.2)
    assert r["t1r"] == -1.0 - 0.1           # бар задел и стоп, и цель — стоп
    cs2 = [[0, 100, 100, 100, 100, 1], [H, 100, 100.5, 95, 95.5, 1]] + [[(i + 2) * H, 95.5, 95.6, 95.4, 95.5, 1]
                                                                        for i in range(5)]
    r2 = vt.simulate(cs2, [None] * len(cs2), 1, side="short", risk_pct=2.0, cost_pct=0.0)
    assert r2["t2r"] == 2.0 and r2["t3r"] < 3.0   # 3R не достигнут — по закрытию


def test_entries_use_only_closed_bars():
    cs = _walk(2500, seed=3, surge_at=2000, surge_len=100, surge_drift=-0.004)
    ev = vt.entries(cs, n_ema=200, k=2.0)
    base = {(e["i"], e["side"], e["kind"]) for e in ev}
    # будущее после бара не меняет входов до него
    cut = 2050
    ev2 = vt.entries(cs[:cut], n_ema=200, k=2.0)
    assert {(e["i"], e["side"], e["kind"]) for e in ev2 if e["i"] < cut - 1} == \
        {x for x in base if x[0] < cut - 1}
    assert any(e["kind"] == "surge" and e["side"] == "short" for e in ev)


def test_random_walk_has_no_edge_and_drift_after_surge_does():
    flat = {f"S{i}": _walk(3000, seed=i, surge_at=1000 + i * 37, surge_len=60) for i in range(40)}
    r = vt.evaluate(flat, n_ema=200, k=2.0, cost_fn=lambda s: 0.0)
    g = r["groups"]
    for kind in ("surge", "control"):   # пул по сторонам и стопам: без дрейфа края нет
        n = sum(g[k][kind]["t1r"]["n"] for k in g)
        tot = sum(g[k][kind]["t1r"]["avg_r"] * g[k][kind]["t1r"]["n"] for k in g if g[k][kind]["t1r"]["n"])
        assert n >= 60 and abs(tot / n) < 0.2, (kind, n, tot / n)

    trend = {f"T{i}": _walk(3000, seed=100 + i, surge_at=1500 + i * 50, surge_len=150,
                            surge_drift=-0.004) for i in range(8)}
    r2 = vt.evaluate(trend, n_ema=200, k=2.0, cost_fn=lambda s: 0.0)
    s = r2["groups"]["short.atr2"]["surge"]
    assert s["t2r"]["n"] >= 5 and s["t2r"]["avg_r"] > 0.3


def test_run_reports_primary_neighbors_and_span():
    data = {"A": _walk(2200, seed=7, surge_at=1500, surge_len=80, surge_drift=-0.003)}
    out = vt.run(data, cost_fn=lambda s: 0.1)
    assert out["primary"]["n_ema"] == 200 and len(out["neighbors"]) == len(vt.NEIGHBORS)
    assert out["data_span"]["A"][2] == 2200


def test_background_worker_shortens_window_for_young_coins_and_frees_memory(monkeypatch):
    from services import candle_store

    calls, forgot = [], []
    full = _walk(24 * 400, seed=11, surge_at=5000, surge_len=100, surge_drift=-0.004)

    def fake_get(sym, *, tf, days, max_pages):
        calls.append((sym, days))
        if sym == "YOUNG/USDT" and days > 200:
            return []                       # до листинга — пусто
        return full[-int(days * 24):]

    monkeypatch.setattr(candle_store, "get", fake_get)
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: forgot.append(s))
    monkeypatch.setattr("services.tp_reachability.round_trip_cost_pct", lambda s: 0.1)
    vt._STATE.clear(); vt._STATE.update({"status": "running", "days": 400.0})
    vt._worker(400.0, ["OLD/USDT", "YOUNG/USDT"])
    st = vt._STATE
    assert st["status"] == "done", st
    assert ("YOUNG/USDT", 200.0) in calls and st["result"]["data_span"]["YOUNG/USDT"][2] == 200 * 24
    assert "OLD/USDT" in forgot and "YOUNG/USDT" in forgot
    out = vt.start_or_get(days=400.0)
    assert out["status"] == "done" and "primary" in out


def test_fade_trades_go_against_the_trigger_and_book_time_exits():
    cs = _walk(3000, seed=21, surge_at=2000, surge_len=60, surge_drift=-0.004)
    tr = vt.symbol_trades_fade("A", cs, n_ema=200, k=2.0, cost=0.0)
    surge = [t for t in tr if t["kind"] == "surge"]
    assert surge and all(t["side"] == "long" for t in surge if t["ts"] >= 2000 * H)
    assert all(set(vt.FADE_EXITS) <= set(t) for t in tr)
    # время: цена стоит — выход по времени ≈ 0 минус издержки
    flat = [[i * H, 100, 100.1, 99.9, 100, 1] for i in range(100)]
    r = vt.simulate_fade(flat, 1, side="long", risk_pct=1.0, cost_pct=0.1)
    assert r["time24"] == -0.1 and r["time72"] == -0.1


def test_fade_worker_reports_fade_mode(monkeypatch):
    from services import candle_store

    full = _walk(24 * 400, seed=12, surge_at=5000, surge_len=100, surge_drift=-0.004)
    monkeypatch.setattr(candle_store, "get", lambda sym, *, tf, days, max_pages: full[-int(days * 24):])
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: None)
    monkeypatch.setattr("services.tp_reachability.round_trip_cost_pct", lambda s: 0.1)
    vt._STATE.clear(); vt._STATE.update({"status": "running", "days": 400.0, "mode": "fade"})
    vt._worker(400.0, ["A/USDT"], "fade")
    res = vt._STATE["result"]
    assert res["mode"] == "fade" and set(res["primary"]["groups"]) <= {"long.atr2", "short.atr2"}
    g = next(iter(res["primary"]["groups"].values()))
    assert set(g["surge"]) == set(vt.FADE_EXITS)
    started = []
    monkeypatch.setattr(vt.threading, "Thread",
                        lambda target, args, daemon: type("T", (), {"start": lambda self: started.append(args)})())
    assert vt.start_or_get(days=400.0, mode="fade")["status"] == "done"
    assert vt.start_or_get(days=400.0, mode="trend")["status"] == "computing"  # другой режим — новый прогон
    assert started and started[0][2] == "trend"
    vt._STATE.clear(); vt._STATE["status"] = "idle"
