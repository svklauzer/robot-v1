"""Траектории по свечам меряются от ИСХОДНОГО стопа, а не от замка после TP1
(#market-path-initial-stop-2026-12-10).

Выгрузка 10.12, окно 01.10–10.12, 720 закрытых: у 179 прибыльных траектории
не было вовсе («no_entry_or_stop»), у 61 прибыльной стоп лежал на стороне
прибыли. Выборка гейта, TP2-кэпа и отчётов была обогащена проигравшими
(средний R −0.38 против −0.11 по всем сделкам окна).
"""
from __future__ import annotations

import pytest

from core.config import settings
from services import market_path as mp


class _Sig:
    def __init__(self, plan, *, side="long", stop=None, reason="post_tp1_lock_stop",
                 net_pnl_stop=None, qty=None, status="closed"):
        self.plan_json, self.side, self.stop_price = plan, side, stop
        self.closed_reason, self.net_pnl_stop, self.qty, self.status = reason, net_pnl_stop, qty, status


def _planned_loss(*, side, entry, stop, qty, maker_in, taker, slip, maker):
    """Убыток на стопе так, как его считает план (services/cost_engine.py)."""
    c_in = maker if maker_in else taker + slip
    c_out = taker + slip
    return qty * abs(entry - stop) + qty * entry * c_in + qty * stop * c_out


@pytest.fixture
def fees(monkeypatch):
    monkeypatch.setattr(settings, "FUTURES_MAKER_FEE", 0.0002, raising=False)
    return {"taker": 0.0005, "slip": 0.0002, "maker": 0.0002}


def _plan(entry, *, maker_in, fees, lc_entry=None):
    return {"lifecycle": {"entry_price": lc_entry or entry},
            "entry_zone_plan": {"entry_price": entry},
            "execution": {"entry_liquidity": "maker" if maker_in else "taker"},
            "config": {"market": {"taker_fee": fees["taker"], "slippage_buffer_pct": fees["slip"]}}}


@pytest.mark.parametrize("side,stop,lock", [("long", 98.0, 101.2), ("short", 102.0, 98.8)])
@pytest.mark.parametrize("maker_in", [True, False])
def test_stop_after_the_lock_is_restored_from_the_planned_loss(fees, side, stop, lock, maker_in):
    """Замок после TP1 стоит на стороне прибыли; исходный стоп восстанавливается
    из планового убытка на нём, а не берётся с замка."""
    loss = _planned_loss(side=side, entry=100.0, stop=stop, qty=3.0, maker_in=maker_in, **fees)
    sig = _Sig(_plan(100.0, maker_in=maker_in, fees=fees), side=side, stop=lock,
               net_pnl_stop=-loss, qty=3.0)
    assert mp.initial_stop(sig) == pytest.approx(stop, rel=1e-6)


def test_a_stop_on_the_profit_side_is_never_returned(fees):
    sig = _Sig({"lifecycle": {"entry_price": 100.0}}, side="long", stop=101.2)
    assert mp.initial_stop(sig) is None
    short = _Sig({"lifecycle": {"entry_price": 100.0}}, side="short", stop=98.8)
    assert mp.initial_stop(short) is None


def test_an_unmoved_stop_is_taken_exactly(fees):
    """Стоп не двигался (закрытие по стопу): signal.stop_price согласуется с
    плановым риском и берётся как есть, без погрешности восстановления."""
    loss = _planned_loss(side="long", entry=100.0, stop=98.0, qty=3.0, maker_in=False, **fees)
    sig = _Sig(_plan(100.0, maker_in=False, fees=fees), side="long", stop=97.9,
               reason="stop_loss", net_pnl_stop=-(loss * 1.04), qty=3.0)
    assert mp.initial_stop(sig) == 97.9


def test_a_breakeven_stop_on_the_loss_side_is_not_mistaken_for_the_risk(fees):
    """Безубыток с буфером может стоять чуть ниже входа (на стороне убытка), но
    его дистанция в разы меньше плановой — берётся восстановленный стоп."""
    loss = _planned_loss(side="long", entry=100.0, stop=98.0, qty=3.0, maker_in=True, **fees)
    sig = _Sig(_plan(100.0, maker_in=True, fees=fees), side="long", stop=99.9,
               reason="breakeven_lock", net_pnl_stop=-loss, qty=3.0)
    assert mp.initial_stop(sig) == pytest.approx(98.0, rel=1e-6)


def test_without_planned_loss_only_a_stop_exit_trusts_stop_price():
    plan = {"lifecycle": {"entry_price": 100.0}}
    assert mp.initial_stop(_Sig(plan, stop=98.0, reason="stop_loss")) == 98.0
    assert mp.initial_stop(_Sig(plan, stop=98.0, reason="post_tp1_giveback_trail")) is None
    assert mp.initial_stop(_Sig(plan, stop=98.0, reason=None, status="expired")) == 98.0


def test_recorded_initial_stop_and_ml_distance_keep_priority(fees):
    plan = {"lifecycle": {"entry_price": 100.0}, "initial_stop": 97.5}
    assert mp.initial_stop(_Sig(plan, stop=101.0)) == 97.5
    plan = {"lifecycle": {"entry_price": 100.0}, "ml": {"features": {"stop_distance_pct": 2.0}}}
    assert mp.initial_stop(_Sig(plan, stop=101.0)) == pytest.approx(98.0)


# ── одна проверка годности на всех читателей ──────────────────────────────────

def _path(v=None, entry=100.0, stop=98.0, complete=True):
    return {"v": mp.PATH_VERSION if v is None else v, "complete": complete, "entry": entry,
            "initial_stop": stop, "bars": [[0.5, -0.2, 0.3]]}


def test_usable_path_rejects_old_versions_incomplete_and_profit_side_stops():
    assert mp.usable_path({"market_path": _path()}, "long") is not None
    assert mp.usable_path({"market_path": _path(v=1)}, "long") is None
    assert mp.usable_path({"market_path": _path(complete=False)}, "long") is None
    assert mp.usable_path({"market_path": _path(stop=101.2)}, "long") is None
    assert mp.usable_path({"market_path": _path(stop=102.0)}, "short") is not None
    assert mp.usable_path({"market_path": _path(stop=98.8)}, "short") is None
    sp = {"v": mp.SIGNAL_PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0, "bars": []}
    assert mp.usable_path({"signal_path": sp}, "long", key="signal_path") is not None
    assert mp.usable_path({"signal_path": {**sp, "v": 1}}, "long", key="signal_path") is None


def test_version_was_bumped_so_v1_paths_are_recollected():
    assert mp.PATH_VERSION >= 2 and mp.SIGNAL_PATH_VERSION >= 2


def test_every_reader_goes_through_usable_path():
    """Ни один отчёт не читает plan["market_path"] мимо проверки годности."""
    import inspect

    src = inspect.getsource(mp)
    body = src.split("def usable_path", 1)[1]
    assert 'plan.get("market_path") if isinstance(plan.get("market_path"), dict) else None\n        if not mp or not mp.get("complete")' not in src
    assert body.count("usable_path(plan, s.side)") >= 7


def test_collect_refuses_a_stop_on_the_profit_side(monkeypatch):
    sig = _Sig({"lifecycle": {"entry_price": 100.0, "first_seen_at": "2026-12-01T00:00:00+00:00"}},
               side="long", stop=101.0)
    monkeypatch.setattr(mp, "initial_stop", lambda s: 101.0)
    out = mp.collect(sig, market=object())
    assert out["complete"] is False and out["error"] == "stop_not_on_loss_side"


# ── дособор перестраивает v1 ──────────────────────────────────────────────────

@pytest.fixture
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.db import Base
    from models.bot import Bot
    from models.signal import Signal
    from models.user import User

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[User.__table__, Bot.__table__, Signal.__table__])
    session = sessionmaker(bind=engine)()
    user = User(email="o@e.com", password_hash="h")
    session.add(user); session.flush()
    bot = Bot(user_id=user.id, name="Main", status="running", mode="paper", config_json={})
    session.add(bot); session.flush()
    session.bot_id = bot.id
    mp._CACHE["ts"] = 0.0
    yield session
    session.close()
    mp._CACHE["ts"] = 0.0


def _closed(db, *, market_path=None, side="long", reason="post_tp1_lock_stop"):
    from datetime import datetime, timedelta, timezone

    from models.signal import Signal

    plan = {"regime": "trend_up_candidate", "lifecycle": {"entry_price": 100.0}}
    if market_path is not None:
        plan["market_path"] = market_path
    s = Signal(bot_id=db.bot_id, symbol="X/USDT", side=side, status="closed",
               entry_zone_json={"from": 100, "to": 100}, stop_price=101.2,
               tp_json={"tp1": 101.2, "tp2": 104}, confidence=70, rationale="t",
               closed_at=datetime.now(timezone.utc) - timedelta(days=1),
               closed_reason=reason, plan_json=plan)
    db.add(s); db.flush()
    return s


def test_backfill_recollects_old_version_and_old_errors(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    old_complete = _closed(db, market_path=_path(v=1, stop=101.2))
    old_error = _closed(db, market_path={"v": 1, "complete": False, "error": "no_entry_or_stop", "attempts": 3})
    fresh = _closed(db, market_path=_path())
    seen = []
    monkeypatch.setattr(mp, "collect", lambda s, market=None: seen.append(s.id) or _path())
    out = mp.backfill(db, limit=10)
    assert sorted(seen) == sorted([old_complete.id, old_error.id])
    assert out["collected"] == 2 and fresh.id not in seen


def test_gate_sample_skips_old_and_profit_side_paths(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    _closed(db, market_path=_path(v=1))
    _closed(db, market_path=_path(stop=101.2))
    good = _closed(db, market_path=_path())
    rows = mp._load_rows(db, ttl_sec=0.0)
    assert len(rows) == 1 and rows[0][1] == good.plan_json["market_path"]["bars"]
