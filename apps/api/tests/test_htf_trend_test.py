"""(#htf-trend-test-2026-12-07) Тренд на старших ТФ: стоп/гэп, funding только
лонгу, выход на открытии после сигнала, на блуждании края нет, на тренде есть."""
import random

from services import htf_trend_test as ht

D = 86_400_000


def _walk(n, *, seed, drift=0.0, vol=0.03):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n):
        o = px
        c = o * (1 + drift + rnd.gauss(0, vol))
        hi = max(o, c) * (1 + abs(rnd.gauss(0, vol / 3)))
        lo = min(o, c) * (1 - abs(rnd.gauss(0, vol / 3)))
        out.append([i * D, o, hi, lo, c, 1.0])
        px = c
    return out


def test_gap_through_stop_exits_at_open_and_funding_hits_longs_only():
    cs = [[0, 100, 100, 100, 100, 1], [D, 100, 101, 99.5, 100, 1], [2 * D, 90, 91, 89, 90, 1]]
    no_exit = lambda j, side: False  # noqa: E731
    r = ht.simulate(cs, 1, "long", risk_pct=5.0, atr_abs=2.5, exit_kind="channel",
                    channel_exit=no_exit, cost_pct=0.0, bar_days=1.0)
    assert r["r"] == (-10.0 - ht.FUNDING_PER_DAY_PCT * 2) / 5.0     # гэп до 90, не стоп 95
    r2 = ht.simulate(cs, 1, "short", risk_pct=5.0, atr_abs=2.5, exit_kind="channel",
                     channel_exit=no_exit, cost_pct=0.0, bar_days=1.0)
    assert r2["r"] == 2.0 and r2["held_days"] == 2                 # горизонт: по закрытию, без funding


def test_channel_signal_exits_on_next_open():
    cs = [[i * D, 100, 101, 99, 100, 1] for i in range(5)]
    cs[3] = [3 * D, 100, 101, 99, 98, 1]
    cs[4] = [4 * D, 97, 98, 96, 97, 1]
    sig = lambda j, side: j == 3  # noqa: E731
    r = ht.simulate(cs, 1, "long", risk_pct=10.0, atr_abs=5.0, exit_kind="channel",
                    channel_exit=sig, cost_pct=0.0, bar_days=1.0)
    assert r["exit_j"] == 4 and abs(r["r"] - (-3.0 - ht.FUNDING_PER_DAY_PCT * 4) / 10.0) < 1e-9


def test_no_edge_on_random_walk_and_edge_on_persistent_trends():
    flat = {f"S{i}": _walk(1500, seed=i) for i in range(12)}
    res = ht.run("donchian", flat, cost_fn=lambda s: 0.0)
    g = res["groups"]["both.channel"]["rule"]
    assert g["n"] > 100 and abs(g["avg_r"]) < 0.35

    # блоки по 200 дней с постоянным дрейфом то вверх, то вниз
    def regime_walk(seed):
        rnd = random.Random(seed)
        out, px = [], 100.0
        for i in range(1500):
            d = 0.006 if (i // 200) % 2 == 0 else -0.006
            o = px
            c = o * (1 + d + rnd.gauss(0, 0.02))
            out.append([i * D, o, max(o, c) * 1.003, min(o, c) * 0.997, c, 1.0])
            px = c
        return out
    trend = {f"T{i}": regime_walk(100 + i) for i in range(12)}
    res2 = ht.run("donchian", trend, cost_fn=lambda s: 0.1)
    g2 = res2["groups"]["both.channel"]
    assert g2["rule"]["avg_r"] > 0.3 and g2["rule"]["avg_r"] > g2["control"]["avg_r"]
    assert set(res2["neighbors"]) == {"10/5", "30/15", "55/20"}


def test_ema_cross_system_runs_on_4h_bars():
    cs = _walk(3000, seed=5, vol=0.01)
    for c in cs:
        c[0] = c[0] // 6
    out = ht.run("ema_cross", {"A": cs}, cost_fn=lambda s: 0.1)
    assert out["tf"] == "4h" and out["groups"]["both.trail"]["rule"]["n"] > 5


def test_worker_runs_both_systems_and_frees_memory(monkeypatch):
    from services import candle_store

    forgot = []
    d1 = _walk(1200, seed=7)
    h4 = _walk(1200 * 6, seed=8, vol=0.01)
    monkeypatch.setattr(candle_store, "get",
                        lambda sym, *, tf, days, max_pages: (d1 if tf == "1d" else h4)[-int(days * ht.TF_DAYS_INV[tf]):])
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: forgot.append((s, tf)))
    monkeypatch.setattr("services.tp_reachability.round_trip_cost_pct", lambda s: 0.1)
    ht._STATE.clear(); ht._STATE.update({"status": "running", "days": 1000.0})
    ht._worker(1000.0, ["A/USDT"])
    st = ht._STATE
    assert st["status"] == "done", st
    assert set(st["result"]["systems"]) == {"donchian", "ema_cross"}
    assert ("A/USDT", "1d") in forgot and ("A/USDT", "4h") in forgot
    assert ht.start_or_get(days=1000.0)["status"] == "done"
    ht._STATE.clear(); ht._STATE["status"] = "idle"


def test_young_coin_window_shrinks_in_20pct_steps(monkeypatch):
    from services import candle_store

    calls = []
    d1 = _walk(2500, seed=9)

    def get(sym, *, tf, days, max_pages):
        calls.append((tf, round(days)))
        if days > 2000:          # до листинга — пусто
            return []
        return (d1 if tf == "1d" else _walk(int(days * 6), seed=3, vol=0.01))[-int(days * ht.TF_DAYS_INV[tf]):]

    monkeypatch.setattr(candle_store, "get", get)
    monkeypatch.setattr(candle_store, "forget", lambda s, tf: None)
    monkeypatch.setattr("services.tp_reachability.round_trip_cost_pct", lambda s: 0.1)
    ht._STATE.clear(); ht._STATE.update({"status": "running", "days": 3000.0})
    ht._worker(3000.0, ["A/USDT"])
    assert ("1d", 1920) in calls                       # 3000 → 2400 → 1920, а не сразу 1500
    g = ht._STATE["result"]["systems"]["donchian"]["groups"]["both.channel"]
    assert len(g["rule_minus_control_halves"]) == 2 and "control_by_year" in g
    ht._STATE.clear(); ht._STATE["status"] = "idle"


def test_polling_with_refresh_does_not_restart_a_fresh_result(monkeypatch):
    import time as _t

    started = []
    monkeypatch.setattr(ht.threading, "Thread",
                        lambda target, args, daemon: type("T", (), {"start": lambda self: started.append(1)})())
    ht._STATE.clear()
    ht._STATE.update({"status": "done", "days": 3000.0, "result": {"systems": {}}, "finished_at": _t.time()})
    assert ht.start_or_get(days=3000.0, refresh=True)["status"] == "done" and not started
    ht._STATE["finished_at"] = _t.time() - 3600
    assert ht.start_or_get(days=3000.0, refresh=True)["status"] == "computing" and started
    out = ht.start_or_get(days=3000.0, refresh=True)          # идёт расчёт — не перезапускать
    assert out["status"] == "computing" and "elapsed_sec" in out and len(started) == 1
    ht._STATE.clear(); ht._STATE["status"] = "idle"
