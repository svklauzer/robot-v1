"""Ход цены после входа и лестница плана на нём (#market-path-2026-12-04)."""
from __future__ import annotations

import pytest

from core.config import settings
from services import market_path as mp
from services import tp_reachability as tr


def _c(h, l, c):
    return [0, 0, h, l, c, 0]


# ── траектория ──────────────────────────────────────────────────────────────

def test_path_is_in_r_and_stops_at_the_stop():
    # лонг 100, стоп 98 (R = 2): 101 → +0.5R; 97.9 → касание стопа
    bars = mp.build_path(side="long", entry=100, stop=98,
                         candles=[_c(101, 99.5, 100.5), _c(102, 97.9, 98.5), _c(110, 100, 105)])
    assert bars == [[0.5, -0.25, 0.25], [1.0, -1.05, -0.75]]


def test_short_path_mirrors():
    bars = mp.build_path(side="short", entry=100, stop=101,
                         candles=[_c(100.5, 98, 99)])
    assert bars == [[2.0, -0.5, 1.0]]


# ── лестница: TP1 → замок → TP2 ─────────────────────────────────────────────

def test_stop_before_tp1_is_minus_one_r():
    assert mp.simulate([[0.5, -0.2, 0], [0.6, -1.0, -1]], r1=1, r2=2, lock_r=1) == -1.0


def test_stop_and_tp1_in_one_bar_counts_the_stop():
    assert mp.simulate([[1.2, -1.1, 0]], r1=1, r2=2, lock_r=1) == -1.0


def test_tp1_then_runner_to_tp2():
    assert mp.simulate([[1.1, -0.1, 1], [2.1, 1.2, 2]], r1=1, r2=2, lock_r=1) == 2.0


def test_tp1_then_pullback_exits_at_the_lock():
    """С POST_TP1_LOCK_FRAC=1.0 откат к TP1 закрывает раннер на TP1 — это НЕ
    промах цели, как считал журнал MFE, а +1R."""
    assert mp.simulate([[1.1, -0.1, 1], [1.5, 0.9, 1]], r1=1, r2=2, lock_r=1) == 1.0


def test_partial_share_and_costs():
    r = mp.simulate([[1.1, -0.1, 1], [1.5, 0.0, 0.2]], r1=1, r2=2, lock_r=0.0,
                    partial_share=0.4, cost_r=0.1)
    assert r == pytest.approx(0.4 * 1 + 0.6 * 0.0 - 0.1)


def test_horizon_without_stop_or_tp1_exits_at_close():
    assert mp.simulate([[0.4, -0.3, 0.2]], r1=1, r2=2, lock_r=1) == pytest.approx(0.2)


# ── выбор TP2 и знак плана ──────────────────────────────────────────────────

def _paths_reach(top_r: float, n: int) -> list:
    # дошли до TP1 (1R), развернулись на top_r и откатились к замку
    return [[[1.05, -0.1, 1.0], [top_r, 1.1, top_r - 0.1], [top_r, 0.5, 0.6]] for _ in range(n)]


def test_best_tp2_is_where_the_market_actually_turns():
    paths = _paths_reach(2.6, 40)
    r2, stats = mp.best_tp2(paths, r1=1.0, r2_max=6.0, lock_r=1.0)
    assert r2 == pytest.approx(2.5) and stats["ev_r"] == pytest.approx(2.5)


def test_best_tp2_never_moves_the_target_further():
    paths = _paths_reach(5.0, 40)
    r2, _ = mp.best_tp2(paths, r1=1.0, r2_max=3.0, lock_r=1.0)
    assert r2 == 3.0


def _with_paths(monkeypatch, paths, *, mode="enforce"):
    monkeypatch.setattr(settings, "TP_REACH_MODE", mode, raising=False)
    monkeypatch.setattr(settings, "TP2_MARKET_CAP_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TP2_MARKET_CAP_ENGINES", "trend", raising=False)
    monkeypatch.setattr(settings, "TP_REACH_MIN_SAMPLE", 30, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    monkeypatch.setattr(settings, "TP1_PARTIAL_ENABLED", False, raising=False)
    monkeypatch.setattr(mp, "load_paths", lambda db, regime: (paths, "regime"))


def test_gate_blocks_a_plan_the_market_never_pays(monkeypatch):
    losers = [[[0.3, -0.2, 0.1], [0.4, -1.1, -1.0]] for _ in range(40)]
    _with_paths(monkeypatch, losers)
    v = tr.evaluate_market(None, regime="trend_up_candidate", side="long",
                           entry=100, stop=98, tp1=102, tp2=106, cost_pct=0.12)
    assert v["evaluated"] and v["ev_r"] < 0 and v["blocks"] is True


def test_gate_passes_when_tp1_then_lock_pays(monkeypatch):
    """Ни одна траектория не дошла до TP2 — прежний гейт блокировал бы (0%),
    а план платит через TP1 и замок."""
    paths = _paths_reach(1.5, 25) + [[[0.3, -1.1, -1.0]] for _ in range(15)]
    _with_paths(monkeypatch, paths)
    v = tr.evaluate_market(None, regime="trend_up_candidate", side="long",
                           entry=100, stop=98, tp1=102, tp2=112, cost_pct=0.12)
    assert v["p_tp2_before_stop"] == 0.0 and v["ev_r"] > 0 and v["blocks"] is False


def test_gate_is_fail_open_on_a_small_sample(monkeypatch):
    _with_paths(monkeypatch, [[[0.1, -1.2, -1]]] * 10)
    v = tr.evaluate_market(None, regime="trend_up_candidate", side="long",
                           entry=100, stop=98, tp1=102, tp2=106)
    assert v["evaluated"] is False and v["blocks"] is False


def test_shadow_records_but_does_not_block(monkeypatch):
    losers = [[[0.3, -0.2, 0.1], [0.4, -1.1, -1.0]] for _ in range(40)]
    _with_paths(monkeypatch, losers, mode="shadow")
    v = tr.evaluate_market(None, regime="trend_up_candidate", side="long",
                           entry=100, stop=98, tp1=102, tp2=106)
    assert v["would_block"] is True and v["blocks"] is False


def test_cap_pulls_trend_tp2_to_the_turning_point(monkeypatch):
    _with_paths(monkeypatch, _paths_reach(2.6, 40))
    cap = tr.cap_tp2(None, regime="trend_down_candidate", side="short",
                     entry=100, stop=102, tp1=98, tp2=88)   # 6R
    assert cap["applied"] and cap["r2_market"] == pytest.approx(2.5)
    assert cap["tp2"] == pytest.approx(95.0)


def test_cap_leaves_crt_edge_alone(monkeypatch):
    _with_paths(monkeypatch, _paths_reach(2.6, 40))
    cap = tr.cap_tp2(None, regime="crt", side="long", entry=100, stop=98, tp1=101, tp2=106)
    assert cap["applied"] is False


# ── исходный стоп и встраивание ─────────────────────────────────────────────

class _Sig:
    def __init__(self, plan, side="long", stop=101.0, reason="post_tp1_lock_stop"):
        self.plan_json, self.side, self.stop_price, self.closed_reason = plan, side, stop, reason


def test_initial_stop_survives_the_post_tp1_lock():
    plan = {"lifecycle": {"entry_price": 100.0}, "ml": {"features": {"stop_distance_pct": 2.0}}}
    assert mp.initial_stop(_Sig(plan)) == pytest.approx(98.0)
    assert mp.initial_stop(_Sig({**plan, "initial_stop": 97.5})) == 97.5
    assert mp.initial_stop(_Sig({"lifecycle": {"entry_price": 100.0}})) is None


def test_the_loop_decides_by_market_paths_and_records_the_initial_stop():
    import inspect
    from workers.robot_loop import RobotLoop

    src = inspect.getsource(RobotLoop)
    assert "tp_reachability.evaluate_market(" in src
    assert "tp_reachability.cap_tp2(" in src
    assert '"initial_stop": stop' in src
    assert 'decision="tp2_reached_too_rarely"' not in src


def test_backfill_runs_in_the_main_loop():
    from pathlib import Path

    main = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "_market_path.backfill(db)" in main


class _Market:
    def __init__(self, candles):
        self.candles = candles
        self.calls = 0

    def ohlcv_since(self, symbol, tf, since, limit):
        self.calls += 1
        return [c for c in self.candles if c[0] >= since][:limit]


class _Closed:
    symbol, side, exchange, closed_reason, stop_price, opened_at = "BTC/USDT", "long", "okx", "stop_loss", 98.0, None

    def __init__(self, fill_iso):
        self.plan_json = {"lifecycle": {"entry_price": 100.0, "first_seen_at": fill_iso}}


def test_collect_starts_after_the_fill_and_stops_at_the_stop():
    from datetime import datetime, timedelta, timezone

    fill = datetime.now(timezone.utc) - timedelta(hours=60)
    start = (int(fill.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    candles = [[start - mp.BAR_MS, 0, 150, 50, 100, 0]]  # свеча входа — не берётся
    candles += [[start + i * mp.BAR_MS, 0, 101, 99.5, 100.5, 0] for i in range(5)]
    candles += [[start + 5 * mp.BAR_MS, 0, 100.2, 97.5, 98, 0]]
    candles += [[start + 6 * mp.BAR_MS, 0, 120, 100, 110, 0]]
    path = mp.collect(_Closed(fill.isoformat()), market=_Market(candles))
    assert path["complete"] and path["stopped"]
    assert len(path["bars"]) == 6 and path["bars"][0] == [0.5, -0.25, 0.25]


def test_collect_waits_until_the_horizon_has_passed():
    from datetime import datetime, timedelta, timezone

    fill = datetime.now(timezone.utc) - timedelta(hours=2)
    start = (int(fill.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    candles = [[start + i * mp.BAR_MS, 0, 101, 99.5, 100.5, 0] for i in range(10)]
    assert mp.collect(_Closed(fill.isoformat()), market=_Market(candles)) is None


def test_exchange_without_history_is_not_hammered():
    from datetime import datetime, timedelta, timezone

    fill = datetime.now(timezone.utc) - timedelta(hours=60)
    path = mp.collect(_Closed(fill.isoformat()), market=_Market([]))
    assert path["complete"] is False and path["error"] == "no_candles"


# ── дособор в БД и выборка из неё ───────────────────────────────────────────

@pytest.fixture
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.db import Base
    from models.bot import Bot
    from models.intelligence_event import IntelligenceEvent
    from models.signal import Signal
    from models.user import User

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[User.__table__, Bot.__table__, Signal.__table__,
                                                  IntelligenceEvent.__table__])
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


def _closed(db, regime="trend_up_candidate", days_ago=1.0):
    from datetime import datetime, timedelta, timezone
    from models.signal import Signal

    s = Signal(bot_id=db.bot_id, symbol="X/USDT", side="long", status="closed",
               entry_zone_json={"from": 100, "to": 100}, stop_price=98.0,
               tp_json={"tp1": 102, "tp2": 104}, confidence=70, rationale="t",
               closed_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
               closed_reason="stop_loss",
               plan_json={"regime": regime, "lifecycle": {"entry_price": 100.0}})
    db.add(s); db.flush()
    return s


def test_backfill_stores_paths_and_the_gate_reads_them(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "TP_REACH_MIN_SAMPLE", 2, raising=False)
    sigs = [_closed(db) for _ in range(3)] + [_closed(db, days_ago=100)]
    monkeypatch.setattr(mp, "collect", lambda s, market=None: {
        "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
        "bars": [[1.2, -0.1, 1.0], [1.3, 0.9, 1.0]]})
    out = mp.backfill(db, limit=10)
    assert out["collected"] == 3                      # старая — вне окна
    assert sigs[-1].plan_json.get("market_path") is None
    paths, source = mp.load_paths(db, regime="trend_up_candidate")
    assert len(paths) == 3 and source == "regime"


def test_backfill_gives_up_after_three_empty_attempts(db, monkeypatch):
    s = _closed(db)
    monkeypatch.setattr(mp, "collect", lambda s, market=None: {
        "v": mp.PATH_VERSION, "complete": False, "error": "no_candles"})
    for _ in range(5):
        mp.backfill(db, limit=10)
    assert s.plan_json["market_path"]["attempts"] == 3


# ── отчёт по ширине стопа на ходе цены ──────────────────────────────────────

def test_rescale_is_exact_for_a_tighter_stop():
    bars = [[0.5, -0.4, 0.1], [0.6, -0.8, -0.5], [0.7, -1.0, -1.0]]
    # стоп вдвое ближе: −0.4 исходных R = −0.8 новых; −0.8 исходных — касание
    assert mp.rescale(bars, 0.5) == [[1.0, -0.8, 0.2], [1.2, -1.6, -1.0]]
    with pytest.raises(ValueError):
        mp.rescale(bars, 1.5)


def test_stop_width_report_on_db(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    monkeypatch.setattr(settings, "TP1_PARTIAL_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0, raising=False)
    # лонг 100, исходный стоп 98 (2%), TP1 101.2 (0.6R), TP2 104: цена дошла
    # до −0.5R (−1%), развернулась и прошла TP1 и TP2
    for _ in range(4):
        s = _closed(db)
        s.tp_json = {"tp1": 101.2, "tp2": 104.0}
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[0.1, -0.5, -0.4], [0.7, -0.2, 0.6], [2.1, 0.7, 2.0]]}}
    db.flush()
    rep = mp.stop_width_report(db, engine="trend")
    assert rep["trades"] == 4 and rep["trades_tp1_below_stop"] == 4
    # исходный стоп: TP1 (0.6R) и TP2 (2R) взяты → ≈ +2R
    assert rep["by_k"]["1.0"]["ev_r"] == pytest.approx(2.0 - 0.0012 * 100 / 2, abs=0.01)
    # стоп 1.2% (= TP1): откат на −1% = −0.83R нового риска, не стоп → TP2 = 3.33R
    cap = rep["stop_capped_to_tp1"]["only_tp1_below_stop"]
    assert cap["n"] == 4 and cap["ev_r"] > 3.0
    # стоп 0.5 × исходного (1%) — откат на −1% его касается → −1R
    assert rep["by_k"]["0.5"]["ev_r"] < -0.9


def test_stop_width_report_compares_model_with_journal(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    monkeypatch.setattr(settings, "TP1_PARTIAL_ENABLED", False, raising=False)
    for _ in range(2):
        s = _closed(db)
        s.tp_json = {"tp1": 101.2, "tp2": 104.0}
        s.net_pnl_stop, s.closed_net_pnl = -10.0, -10.0   # журнал: стоп, −1R
        s.plan_json = {**s.plan_json, "tp1_partial": {"net_pnl": 3.0}, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[0.1, -1.0, -1.0]]}}
    db.flush()
    mva = mp.stop_width_report(db, engine="trend")["model_vs_actual"]
    # части уже внутри closed_net_pnl — tp1_partial не прибавляется повторно
    assert mva["actual_journal"]["ev_r"] == pytest.approx(-1.0)
    assert mva["model_same_trades"]["ev_r"] < -0.99
    assert mva["by_close_reason"]["stop_loss"]["n"] == 2


def test_entry_slices_cuts_come_from_the_first_half_only(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    monkeypatch.setattr(settings, "TP1_PARTIAL_ENABLED", False, raising=False)
    win = [[0.1, -0.2, 0.0], [2.5, 0.5, 2.4]]
    lose = [[0.1, -1.0, -1.0]]
    # 40 сделок: лонги выигрывают, шорты проигрывают — в обеих половинах
    for i in range(40):
        s = _closed(db, days_ago=40 - i * 0.5)
        is_long = i % 2 == 0
        s.side = "long" if is_long else "short"
        s.stop_price = 98.0 if is_long else 102.0
        s.tp_json = {"tp1": 102.0, "tp2": 104.0} if is_long else {"tp1": 98.0, "tp2": 96.0}
        s.net_pnl_stop = -10.0
        s.closed_net_pnl = 18.0 if is_long else -10.0
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0,
            "initial_stop": s.stop_price, "bars": win if is_long else lose}}
    db.flush()
    rep = mp.entry_slices_report(db, engine="trend", min_bucket=5)
    assert rep["trades"] == 40
    side = rep["categorical"]["side"]
    assert side["long"]["robust"] is True and side["short"]["robust"] is False
    assert side["long"]["first_half"]["n"] == 10 and side["long"]["second_half"]["n"] == 10
    assert "categorical.side.long" in rep["robust_slices"]


def test_pullback_path_rescales_to_the_smaller_risk():
    bars = [[0.2, -0.1, 0.1], [0.3, -0.6, -0.4], [1.5, -0.2, 1.4]]
    pb = mp.pullback_path(bars, 0.5, 12)
    # исполнение на второй свече; её максимум отброшен; −0.6 → −0.2, 1.5 → 4.0
    assert pb[0] == pytest.approx([0.2, -0.2, 0.2])
    assert pb[1] == pytest.approx([4.0, 0.6, 3.8])
    assert mp.pullback_path(bars, 0.5, 1) is None          # не дождались отката
    assert mp.pullback_path([[0.1, -1.2, -1.0]], 0.5, 12)[0][1] <= -1.0  # стоп в свече исполнения


def test_pullback_entry_report_on_db(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    monkeypatch.setattr(settings, "TP1_PARTIAL_ENABLED", False, raising=False)
    # сигнал: откат на −0.6R, затем ход к TP2 (2R). TP1 = 1R.
    for i in range(4):
        s = _closed(db, days_ago=10 - i)
        s.tp_json = {"tp1": 102.0, "tp2": 104.0}
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[0.1, -0.6, -0.5], [0.5, -0.3, 0.4], [2.2, 0.6, 2.1]]}}
    db.flush()
    rep = mp.pullback_entry_report(db, engine="trend")
    base = rep["baseline_signal_entry"]["first_half"]["per_signal_r"]
    pb = rep["pullback"]["q0.5_wait12bars"]
    assert pb["first_half"]["fill_rate"] == 1.0
    # тот же ход, риск вдвое меньше: TP2 = (2 + 0.5) / 0.5 = 5R против 2R
    assert pb["first_half"]["per_fill_r"] > base + 2.5 and pb["robust"] is True


def test_signal_direction_report(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    assert mp.first_touch([[0.5, -0.5, 0], [1.2, -1.1, 0]], 1.0) == "down"   # одна свеча — стоп
    assert mp.first_touch([[1.1, -0.2, 1.0]], 1.0) == "up"
    for i in range(4):                       # все четыре — к стопу
        s = _closed(db, days_ago=10 - i)
        s.tp_json = {"tp1": 101.0, "tp2": 104.0}          # TP1 = 0.5R
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[0.2, -0.5, -0.4], [0.1, -1.0, -1.0]]}}
    db.flush()
    t = mp.signal_direction_report(db)["trend"]["all"]
    assert t["n"] == 4 and t["box_1r_down_first"] == 1.0
    # обратная сделка: цель = наш стоп (2%), её стоп = наш TP1 (1%) → +2R минус круг
    assert t["inverse_trade_r"] == pytest.approx(2.0 - 0.1, abs=0.1)


class _Mkt:
    def __init__(self, candles):
        self.candles = candles

    def ohlcv_since(self, symbol, tf, since, limit):
        return [c for c in self.candles if c[0] >= since][:limit]


def test_signal_path_enters_at_the_open_after_the_signal(db, monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(settings, "TP_REACH_PATH_HORIZON_HOURS", 1.0, raising=False)
    s = _closed(db)
    s.status = "expired"
    s.created_at = datetime.now(timezone.utc) - timedelta(hours=3)
    t0 = (int(s.created_at.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    candles = [[t0, 101.0, 102.0, 100.5, 101.5, 1], [t0 + mp.BAR_MS, 101.5, 103.0, 101.0, 102.8, 1]]
    path = mp.collect_from_signal(s, market=_Mkt(candles))
    assert path["entry"] == 101.0 and path["complete"]
    assert path["bars"][0] == [pytest.approx(1 / 3, abs=1e-3), pytest.approx(-1 / 6, abs=1e-3),
                               pytest.approx(0.5 / 3, abs=1e-3)]
    # открытие уже за стопом — пути нет
    s2 = _closed(db)
    s2.created_at = s.created_at
    bad = mp.collect_from_signal(s2, market=_Mkt([[t0, 97.0, 98, 96, 97, 1]]))
    assert bad["error"] == "open_beyond_stop"


def test_signal_entry_report_splits_filled_and_not(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    for i in range(4):
        s = _closed(db)
        s.status = "closed" if i % 2 else "expired"
        s.plan_json = {**s.plan_json, "signal_path": {
            "v": mp.SIGNAL_PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[0.1, -1.0, -1.0]] if i % 2 else [[2.1, -0.1, 2.0]]}}
    db.flush()
    rep = mp.signal_entry_report(db)
    assert rep["trend"]["filled"]["all"]["box_1r_up_first"] == 0.0
    assert rep["trend"]["not_filled"]["all"]["box_1r_up_first"] == 1.0
    assert rep["trend"]["not_filled"]["all"]["plan_ev_r_taker"] > 0.5


def test_signal_path_backfill_skips_signals_younger_than_the_horizon(db, monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(settings, "TP_REACH_PATH_HORIZON_HOURS", 48.0, raising=False)
    young, old = _closed(db), _closed(db)
    young.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
    old.created_at = datetime.now(timezone.utc) - timedelta(hours=60)
    db.flush()
    seen = []
    monkeypatch.setattr(mp, "collect_from_signal",
                        lambda s, market=None: seen.append(s.id) or {"v": mp.SIGNAL_PATH_VERSION, "complete": True, "bars": []})
    out = mp.backfill_signal_paths(db, limit=5)
    assert seen == [old.id] and out["collected"] == 1


def test_signal_direction_reports_same_bar_bias_and_sides(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    for i, bars in enumerate(([[1.2, -1.1, 0.0]], [[1.1, -0.2, 1.0]])):
        s = _closed(db, days_ago=5 - i)
        s.side = "long" if i else "short"
        s.stop_price = 98.0 if i else 102.0
        s.tp_json = {"tp1": 102.0, "tp2": 104.0} if i else {"tp1": 98.0, "tp2": 96.0}
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0,
            "initial_stop": s.stop_price, "bars": bars}}
    db.flush()
    t = mp.signal_direction_report(db)["trend"]["all"]
    assert t["box_1r_same_bar_both"] == 0.5
    assert t["box_1r_up_first_by_side"]["long"]["up_first"] == 1.0
    assert t["box_1r_up_first_by_side"]["short"]["up_first"] == 0.0


def test_blocked_outcomes_counts_what_the_blocked_short_would_have_done(db):
    from datetime import datetime, timedelta, timezone
    from models.intelligence_event import IntelligenceEvent

    ts = datetime.now(timezone.utc) - timedelta(hours=3)
    ts = datetime.fromtimestamp(int(ts.timestamp()) // 900 * 900, tz=timezone.utc)  # начало 15 мин
    db.add(IntelligenceEvent(symbol="X/USDT", status="rejected", decision="target_below_stop",
                             action="short", created_at=ts,
                             payload_json={"entry": 100.0, "stop": 101.5, "tp1": 98.8}))
    db.add(IntelligenceEvent(symbol="X/USDT", status="blocked", decision="target_below_stop",
                             action="short", created_at=ts + timedelta(minutes=5)))   # повтор
    db.flush()
    t0 = (int(ts.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    candles = [[t0, 100.0, 100.3, 99.5, 99.6, 1], [t0 + mp.BAR_MS, 99.6, 99.7, 98.5, 98.6, 1]]
    out = mp.blocked_outcomes(db, hours=6, market=_Mkt(candles))
    assert out["events_deduped"] == 1
    cell = next(iter(out["by_decision"]["target_below_stop"]["short"].values()))
    assert cell["n"] == 1 and cell["box_up_first"] == 1.0          # шорт прошёл −1.2% раньше +1.2%
    geo = next(iter(out["target_below_stop_tp1_before_stop"].values()))
    assert geo["tp1_first"] == 1.0


def test_blocked_outcomes_breaks_down_tz_conditions_and_adx(db):
    from datetime import datetime, timedelta, timezone
    from models.intelligence_event import IntelligenceEvent

    ts = datetime.now(timezone.utc) - timedelta(hours=3)
    db.add(IntelligenceEvent(symbol="X/USDT", status="blocked", decision="tz_entry_conditions",
                             action="short", created_at=ts,
                             payload_json={"failed": ["price_above_kama", "stoch_not_in_pullback:12.7"],
                                           "adx": 48.0}))
    db.flush()
    t0 = (int(ts.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    out = mp.blocked_outcomes(db, hours=6, market=_Mkt([[t0, 100.0, 100.2, 98.0, 98.1, 1]]))
    assert out["tz_failed_condition"]["short.price_above_kama"]["box_up_first"] == 1.0
    assert out["tz_failed_condition"]["short.stoch_not_in_pullback"]["n"] == 1
    assert out["by_adx_1h"]["short.adx>=40"]["n"] == 1


def test_simulate_trail_lets_the_runner_run():
    bars = [[0.5, -0.3, 0.4], [1.2, 0.6, 1.1], [3.0, 1.5, 2.9], [6.0, 3.5, 5.8], [5.9, 4.5, 4.6]]
    # TP1 1R во второй свече; пик 3 → 6; на пятой стоп = 6 − 2 = 4 не задет → горизонт: 4.6
    assert mp.simulate_trail(bars, r1=1.0, k=2.0) == pytest.approx(4.6)
    # k = 1: на пятой стоп 5, минимум 4.5 ≤ 5 → выход 5
    assert mp.simulate_trail(bars, r1=1.0, k=1.0) == pytest.approx(5.0)
    assert mp.simulate_trail([[0.2, -1.1, -1.0]], r1=1.0, k=1.0, cost_r=0.1) == pytest.approx(-1.1)
    # без TP1: исходный стоп, потом за пиком
    assert mp.simulate_trail(bars, r1=None, k=2.5) == pytest.approx(4.6)


def test_ladder_variants_report_on_db(db, monkeypatch):
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 1.0, raising=False)
    for i in range(4):
        s = _closed(db, days_ago=10 - i)
        s.tp_json = {"tp1": 102.0, "tp2": 104.0}
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 98.0,
            "bars": [[1.2, 0.0, 1.1], [3.0, 1.5, 2.9], [6.0, 3.5, 5.8], [5.9, 4.5, 4.6]]}}
    db.flush()
    v = mp.ladder_variants_report(db, engine="trend")["variants"]
    assert v["current"]["ev_r"] < v["trail_after_tp1_2R"]["ev_r"]     # TP2 2R против раннера 4.6R


def test_breadth_counts_other_symbols_on_the_same_side(db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from models.intelligence_event import IntelligenceEvent

    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    now = datetime.now(timezone.utc)
    for sym in ("A/USDT", "B/USDT", "B/USDT", "X/USDT"):
        db.add(IntelligenceEvent(symbol=sym, status="blocked", action="long",
                                 created_at=now - timedelta(minutes=10)))
    db.add(IntelligenceEvent(symbol="C/USDT", status="blocked", action="short",
                             created_at=now - timedelta(minutes=10)))
    db.add(IntelligenceEvent(symbol="D/USDT", status="blocked", action="long",
                             created_at=now - timedelta(hours=2)))       # вне окна
    db.flush()
    idx = mp._breadth_index(db, now - timedelta(days=1))
    assert mp.breadth_at(idx, "long", now.timestamp(), "X/USDT") == 2      # A, B — без себя
    assert mp.breadth_at(idx, "short", now.timestamp(), "X/USDT") == 1


def test_geometry_vol_report_books_r_per_target_and_band(db):
    """(#geometry-vol-2026-12-05) Широкий стоп, цена идёт по шорту на 2 стопа:
    TP1 плана даёт t/s, 1R — +1, 2R — +2 (минус издержки); узкий стоп, цена
    против — −1 на всех целях. Повторы в пределах часа схлопнуты."""
    from datetime import datetime, timedelta, timezone
    from models.intelligence_event import IntelligenceEvent

    ts = datetime.now(timezone.utc) - timedelta(hours=30)
    ts = datetime.fromtimestamp(int(ts.timestamp()) // 3600 * 3600, tz=timezone.utc)
    db.add(IntelligenceEvent(symbol="W/USDT", status="rejected", decision="target_below_stop",
                             action="short", created_at=ts,
                             payload_json={"entry": 100.0, "stop": 104.0, "tp1": 98.5}))
    db.add(IntelligenceEvent(symbol="W/USDT", status="rejected", decision="target_below_stop",
                             action="short", created_at=ts + timedelta(minutes=10),
                             payload_json={"entry": 100.0, "stop": 104.0, "tp1": 98.5}))
    db.add(IntelligenceEvent(symbol="N/USDT", status="rejected", decision="target_below_stop",
                             action="long", created_at=ts,
                             payload_json={"entry": 100.0, "stop": 99.0, "tp1": 100.8}))
    db.flush()
    t0 = (int(ts.timestamp() * 1000) // mp.BAR_MS + 1) * mp.BAR_MS
    n = 12 * 26
    down = [[t0 + i * mp.BAR_MS, 100 - i * 0.03, 100 - i * 0.03 + 0.01, 100 - (i + 1) * 0.03, 100 - (i + 1) * 0.03, 1]
            for i in range(n)]
    flat_fall = [[t0, 100.0, 100.0, 98.5, 98.6, 1]] + [[t0 + i * mp.BAR_MS, 98.6, 98.7, 98.5, 98.6, 1]
                                                         for i in range(1, n)]
    out = mp.geometry_vol_report(db, days=3, horizon_h=24,
                                 candles_fn=lambda s: down if s == "W/USDT" else flat_fall)
    assert out["events_deduped"] == 2 and out["measured"] == 2
    wide = out["groups"]["short.stop>=3%"]["all"]
    assert wide["n"] == 1 and wide["avg_r_at_2r"] > 1.9 and 0.3 < wide["avg_r_plan_tp1"] < 0.4
    narrow = out["groups"]["long.stop<1.5%"]["all"]
    assert narrow["avg_r_plan_tp1"] < -1.0 and narrow["avg_r_at_2r"] < -1.0


def test_engine_diagnosis_splits_costs_direction_and_exits(db, monkeypatch):
    """(#engine-diagnosis-2026-12-05) Скальп: стоп 0.4%, TP1 0.3%, издержки
    0.12% = 0.3R. Половина сделок — стоп сразу, половина — +1R. Журнал −1R
    на стопах; брутто = факт + издержки; walk-forward выбирает клетку на
    первой половине и отдаёт её вторую половину."""
    monkeypatch.setattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_LOCK_FRAC", 0.0, raising=False)
    monkeypatch.setattr(settings, "FUTURES_TAKER_FEE", 0.0006, raising=False)
    monkeypatch.setattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0, raising=False)
    for i in range(8):
        s = _closed(db, regime="scalp", days_ago=2 - i * 0.1)
        s.stop_price = 99.6
        s.tp_json = {"tp1": 100.3, "tp2": 100.6}
        win = i % 2 == 1
        s.net_pnl_stop, s.closed_net_pnl = -10.0, (5.0 if win else -13.0)
        bars = [[1.2, -0.1, 1.1], [1.6, 0.9, 1.5]] if win else [[0.1, -1.0, -1.0]]
        s.plan_json = {**s.plan_json, "market_path": {
            "v": mp.PATH_VERSION, "complete": True, "entry": 100.0, "initial_stop": 99.6, "bars": bars}}
    _closed(db, regime="trend_up_candidate")     # чужой движок не попадает
    db.flush()
    rep = mp.engine_diagnosis_report(db, engine="scalp")
    assert rep["trades"] == 8
    g = rep["geometry"]
    assert g["median_cost_r"] == pytest.approx(0.3, abs=0.01) and g["median_tp1_r"] == pytest.approx(0.75, abs=0.01)
    j = rep["journal"]["all"]
    assert j["actual_r"] == pytest.approx((0.5 - 1.3) / 2, abs=1e-6)
    assert j["gross_r"] == pytest.approx(j["actual_r"] + 0.3, abs=1e-3)
    d = rep["direction"]["all"]
    assert d["box_1r_up_first"] == 0.5 and d["tp1_before_stop"] == 0.5
    assert d["breakeven_share_tp1_only"] == pytest.approx(1.3 / 1.75, abs=1e-3)
    ex = rep["exits"]
    assert ex["chosen_on_first_half"] in ex["grid_halves"]
    assert ex["its_second_half"] == ex["grid_halves"][ex["chosen_on_first_half"]][1]
