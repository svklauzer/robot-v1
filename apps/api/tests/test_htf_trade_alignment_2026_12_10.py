"""Сделки робота против старшего режима (#htf-trade-alignment-2026-12-10).

Замер отвечает на вопрос «входить ли против старшего ТФ»: режим берётся только
по свечам, закрытым до сигнала; вердикт — по правилу, записанному до замера:
разница «с режимом − против» положительна с ДИ выше нуля, у обеих сторон и в
обеих половинах.
"""
from __future__ import annotations

import random

import pytest

from services import htf_trend_test as ht

D = 86_400_000
H4 = 14_400_000


def _bar(i, c, *, hi=None, lo=None, step=D):
    return [i * step, c, hi if hi is not None else c * 1.001, lo if lo is not None else c * 0.999, c, 1.0]


def test_daily_donchian_state_goes_up_flat_down():
    # канал около 100; у дней 8–10 провал до 95 — он держит минимум 20 дней
    # ниже минимума 10 дней, чтобы выход (flat) и пробой вниз (down) различались
    cs = [_bar(i, 100.0, lo=95.0 if 8 <= i <= 10 else None) for i in range(25)]
    cs += [_bar(25, 102.0), _bar(26, 103.0)]                  # пробой вверх → up
    cs += [_bar(27, 99.0)]                                    # ниже минимума 10 дней (99.9), выше 20 (95) → flat
    cs += [_bar(28, 99.5)]                                    # во флэте, пробоя нет
    cs += [_bar(29, 90.0)]                                    # ниже минимума 20 дней (95) → down
    series = dict(ht.regime_series(cs, "d1_donchian"))
    assert series[24 * D + D] == "flat"
    assert series[25 * D + D] == "up" and series[26 * D + D] == "up"
    assert series[27 * D + D] == "flat" and series[28 * D + D] == "flat"
    assert series[29 * D + D] == "down"


def test_channel_midline_reads_position_in_the_channel():
    cs = [_bar(i, 100.0 + (i % 2) * 10, hi=110.0, lo=100.0) for i in range(20)]
    cs += [_bar(20, 108.0, hi=108.5, lo=107.0), _bar(21, 102.0, hi=103.0, lo=101.0)]
    series = dict(ht.regime_series(cs, "d1_mid"))
    assert series[20 * D + D] == "up" and series[21 * D + D] == "down"


def test_h4_ema_state_follows_the_cross():
    up = [_bar(i, 100.0 * (1.002 ** i), step=H4) for i in range(160)]
    down = [_bar(160 + i, up[-1][4] * (0.995 ** (i + 1)), step=H4) for i in range(120)]
    series = ht.regime_series(up + down, "h4_ema")
    assert series[0][1] == "up"
    assert series[-1][1] == "down"
    assert all(t == int(b[0]) + H4 for (t, _), b in zip(series[-3:], (up + down)[-3:]))


def test_regime_at_uses_only_bars_closed_before_the_signal():
    series = [(21 * D, "up"), (22 * D, "down")]
    assert ht.regime_at(series, 21 * D - 1) is None          # ни один бар ещё не закрыт
    assert ht.regime_at(series, 22 * D - 1) == "up"          # день 22 ещё идёт — его не видно
    assert ht.regime_at(series, 22 * D) == "down"


@pytest.mark.parametrize("side,regime,expected", [
    ("long", "up", "with"), ("long", "down", "against"),
    ("short", "down", "with"), ("short", "up", "against"),
    ("long", "flat", "flat"), ("short", None, "unknown"),
])
def test_alignment_mapping(side, regime, expected):
    assert ht.alignment(side, regime) == expected


def _trades(spec, *, seed=1, engine="trend"):
    """spec: {(side, align): (count_per_half, mean_r)} → сделки в двух половинах."""
    rnd = random.Random(seed)
    out, i = [], 0
    for half in (0, 1):
        for (side, al), (n, mu) in spec.items():
            for _ in range(n):
                i += 1
                r = mu + rnd.gauss(0, 0.3)
                out.append({"id": i, "sym": "X/USDT", "side": side, "engine": engine,
                            "ts": half * 10_000 * D + i, "r": r, "gross_r": r + 0.1,
                            "align": {d: al for d in ht.ALIGN_DEFS}})
    return out


def test_verdict_confirmed_needs_both_sides_and_both_halves():
    spec = {("long", "with"): (15, 0.3), ("long", "against"): (15, -0.3),
            ("short", "with"): (15, 0.3), ("short", "against"): (15, -0.3)}
    rep = ht.alignment_report(_trades(spec))["engines"]["trend"]
    assert rep[ht.ALIGN_PRIMARY]["verdict"] == "confirmed"
    assert rep[ht.ALIGN_PRIMARY]["with_minus_against"]["ci95"][0] > 0
    assert rep["d1_mid"]["verdict"] == "reference_only"


def test_one_side_carrying_the_edge_is_the_market_not_the_logic():
    """Шорты с режимом сильно лучше, а у лонгов разницы нет или она обратная —
    это медвежий год, а не правило «с дневкой»."""
    spec = {("long", "with"): (15, -0.2), ("long", "against"): (15, 0.0),
            ("short", "with"): (30, 0.6), ("short", "against"): (15, -0.6)}
    rep = ht.alignment_report(_trades(spec))["engines"]["trend"]
    assert rep[ht.ALIGN_PRIMARY]["by_side"]["long"]["diff"] < 0
    assert rep[ht.ALIGN_PRIMARY]["verdict"] == "side_or_period_only"


def test_no_difference_is_not_confirmed_and_small_cells_are_insufficient():
    same = {("long", "with"): (15, 0.0), ("long", "against"): (15, 0.0),
            ("short", "with"): (15, 0.0), ("short", "against"): (15, 0.0)}
    assert ht.alignment_report(_trades(same, seed=3))["engines"]["trend"][ht.ALIGN_PRIMARY]["verdict"] == "not_confirmed"
    few = {("long", "with"): (3, 1.0), ("long", "against"): (3, -1.0),
           ("short", "with"): (15, 1.0), ("short", "against"): (15, -1.0)}
    assert ht.alignment_report(_trades(few))["engines"]["trend"][ht.ALIGN_PRIMARY]["verdict"] == "insufficient"


def test_if_only_with_counts_kept_and_dropped():
    spec = {("long", "with"): (10, 0.2), ("long", "flat"): (10, -0.5), ("short", "against"): (10, -0.1)}
    block = ht.alignment_report(_trades(spec))["engines"]["trend"][ht.ALIGN_PRIMARY]["if_only_with"]
    assert block["kept"]["n"] == 20 and block["dropped"]["n"] == 40


def test_closed_trades_read_r_from_planned_risk():
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.db import Base
    from models.bot import Bot
    from models.signal import Signal
    from models.user import User

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[User.__table__, Bot.__table__, Signal.__table__])
    db = sessionmaker(bind=engine)()
    user = User(email="o@e.com", password_hash="h")
    db.add(user); db.flush()
    bot = Bot(user_id=user.id, name="Main", status="running", mode="paper", config_json={})
    db.add(bot); db.flush()

    def sig(**kw):
        base = dict(bot_id=bot.id, symbol="ETH/USDT", side="short", status="closed",
                    entry_zone_json={}, stop_price=1.0, tp_json={}, confidence=60, rationale="t",
                    created_at=datetime(2026, 11, 1, 12, tzinfo=timezone.utc),
                    closed_net_pnl=1.5, closed_total_cost=0.3, net_pnl_stop=-3.0,
                    plan_json={"regime": "trend_down_candidate"})
        base.update(kw)
        db.add(Signal(**base))

    sig()
    sig(plan_json={"trade_mode": "scalp"}, side="long")
    sig(net_pnl_stop=None)                       # без планового риска — не входит
    sig(status="expired")                        # не закрыта — не входит
    db.flush()
    rows = sorted(ht._closed_trades(db), key=lambda t: t["engine"])
    assert [t["engine"] for t in rows] == ["scalp", "trend"]
    trend = rows[1]
    assert trend["r"] == pytest.approx(0.5) and trend["gross_r"] == pytest.approx(0.6)
    assert trend["ts"] == int(datetime(2026, 11, 1, 12, tzinfo=timezone.utc).timestamp() * 1000)
    db.close()


def test_worker_aligns_each_trade_with_its_own_symbol(monkeypatch):
    import core.db
    from services import candle_store

    class _DB:
        def close(self):
            pass

    rising = [_bar(i, 100.0 * (1.01 ** i)) for i in range(80)]
    falling = [_bar(i, 100.0 * (0.99 ** i)) for i in range(80)]
    ts = 70 * D + 3600_000
    trades = [{"id": 1, "sym": "UP/USDT", "side": "long", "engine": "trend", "ts": ts, "r": 1.0, "gross_r": 1.1},
              {"id": 2, "sym": "DN/USDT", "side": "long", "engine": "trend", "ts": ts, "r": -1.0, "gross_r": -0.9}]
    monkeypatch.setattr(core.db, "SessionLocal", lambda: _DB())
    monkeypatch.setattr(ht, "_closed_trades", lambda db: [dict(t) for t in trades])
    monkeypatch.setattr(candle_store, "get", lambda sym, tf, days, max_pages: rising if sym.startswith("UP") else falling)
    monkeypatch.setattr(candle_store, "forget", lambda sym, tf: None)
    ht._ALIGN_STATE.clear()
    ht._align_worker()
    res = ht._ALIGN_STATE["result"]
    cells = res["engines"]["trend"]["d1_donchian"]["cells"]
    assert cells["long.with"]["n"] == 1 and cells["long.with"]["avg_r"] == 1.0
    assert cells["long.against"]["n"] == 1 and cells["long.against"]["avg_r"] == -1.0
    assert res["errors"] == {} and res["symbols_with_candles"] == 2
    ht._ALIGN_STATE.clear()
    ht._ALIGN_STATE["status"] = "idle"
