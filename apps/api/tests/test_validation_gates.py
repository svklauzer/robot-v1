from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db import Base
from models.signal import Signal
from services.validation_gates import ValidationGateService


def _db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[Signal.__table__])
    return sessionmaker(bind=engine)()


def _signal(idx: int, *, pnl: float, reason: str = "tp2_reached", positive_then_negative: bool = False,
            risk: float = 2.0) -> Signal:
    return Signal(
        id=idx,
        bot_id=1,
        symbol="BTC/USDT",
        side="long",
        status="closed",
        entry_zone_json={"from": 100, "to": 101},
        stop_price=99,
        tp_json={"tp1": 102, "tp2": 104},
        closed_reason=reason,
        closed_net_pnl=pnl,
        net_pnl_stop=-risk,
        plan_json={"lifecycle": {"positive_then_negative": positive_then_negative}},
    )


def test_validation_gates_pass_when_profit_quality_and_sample_are_met():
    db = _db_session()
    try:
        for idx in range(1, 6):
            db.add(_signal(idx, pnl=2.0, reason="tp2_reached", positive_then_negative=False))
        db.flush()

        result = ValidationGateService(min_closed=5, failed_setup_max_pct=35, positive_then_negative_max_pct=25).evaluate(db)

        assert result["ready"] is True
        assert result["blockers"] == []
        assert result["closed_count"] == 5
        assert result["net_pnl_usdt"] == 10.0
        assert result["gates"]["rolling_net_pnl_positive"] is True
        assert result["gates"]["expectancy_proven_positive"] is True
        assert result["gates"]["failed_setup_below_threshold"] is True
        assert result["gates"]["positive_then_negative_below_threshold"] is True
        assert result["gates"]["min_closed_outcomes"] is True
    finally:
        db.close()


def test_validation_gates_block_negative_pnl_bad_reasons_and_small_sample():
    db = _db_session()
    try:
        db.add(_signal(1, pnl=-5.0, reason="failed_setup_exit", positive_then_negative=True))
        db.add(_signal(2, pnl=1.0, reason="tp2_reached", positive_then_negative=False))
        db.flush()

        result = ValidationGateService(min_closed=5, failed_setup_max_pct=35, positive_then_negative_max_pct=25).evaluate(db)

        assert result["ready"] is False
        assert result["closed_count"] == 2
        assert result["net_pnl_usdt"] == -4.0
        assert result["failed_setup_share_pct"] == 50.0
        assert result["positive_then_negative_rate_pct"] == 50.0
        assert "validation rolling net PnL is not positive after costs (honest fills)" in result["blockers"]
        assert "validation failed_setup_exit share is above threshold" in result["blockers"]
        assert any(b.startswith("validation expectancy is not proven positive") for b in result["blockers"])
        assert "validation requires at least 5 closed paper/live_shadow outcomes" in result["blockers"]
        # (#validation-expectancy-2026-12-10) описание, не блокер
        assert result["gates"]["positive_then_negative_below_threshold"] is False
        assert not any("positive_then_negative" in b for b in result["blockers"])
    finally:
        db.close()


def test_validation_gates_only_block_runtime_when_live_enabled(monkeypatch):
    db = _db_session()
    try:
        db.add(_signal(1, pnl=-5.0, reason="failed_setup_exit", positive_then_negative=True))
        db.flush()

        monkeypatch.setattr("services.validation_gates.settings.ENABLE_LIVE_ORDERS", False)
        monkeypatch.setattr("services.validation_gates.settings.TRADING_MODE", "paper_signal")
        paper_state = ValidationGateService(min_closed=5).live_blockers(db)
        assert paper_state["enforced"] is False
        assert paper_state["live_blockers"] == []

        monkeypatch.setattr("services.validation_gates.settings.ENABLE_LIVE_ORDERS", True)
        monkeypatch.setattr("services.validation_gates.settings.TRADING_MODE", "live_limited")
        live_state = ValidationGateService(min_closed=5).live_blockers(db)
        assert live_state["enforced"] is True
        assert live_state["live_blockers"]
        assert "validation rolling net PnL is not positive after costs (honest fills)" in live_state["live_blockers"]
    finally:
        db.close()


# ── (#validation-expectancy-2026-12-10) доказанное ожидание, а не монетка ─────

def _window(db, values, start=1):
    for i, r in enumerate(values, start=start):
        db.add(_signal(i, pnl=round(2.0 * r, 6), reason="tp2_reached", risk=2.0))
    db.flush()


def test_positive_sum_by_luck_does_not_open_live():
    """Сумма окна положительна, но ожидание не доказано: большой разброс, мало
    сделок. Прежний гейт открывал live на таком окне."""
    db = _db_session()
    try:
        _window(db, [1.6, -1.0, 2.2, -1.0, -1.0, 1.3, -1.0, 0.4])
        result = ValidationGateService(min_closed=8, failed_setup_max_pct=35).evaluate(db)
        assert result["gates"]["rolling_net_pnl_positive"] is True
        assert result["expectancy"]["mean_r"] > 0
        assert result["expectancy"]["lower95_r"] < 0
        assert result["gates"]["expectancy_proven_positive"] is False
        assert result["ready"] is False
    finally:
        db.close()


def test_edge_concentrated_in_one_half_is_not_proven():
    """Окно прибыльно с запасом, но всё заработано старшей половиной."""
    db = _db_session()
    try:
        _window(db, [1.0] * 10 + [-0.2] * 10)
        result = ValidationGateService(min_closed=20, failed_setup_max_pct=35).evaluate(db)
        exp = result["expectancy"]
        assert exp["first_half_mean_r"] > 0 > exp["second_half_mean_r"]
        assert result["gates"]["expectancy_proven_positive"] is False
    finally:
        db.close()


def test_consistent_edge_opens_the_gate_even_with_high_positive_then_negative():
    db = _db_session()
    try:
        for i in range(1, 21):
            r = 0.8 if i % 2 else 0.2
            db.add(_signal(i, pnl=2.0 * r, reason="post_tp1_lock_stop", positive_then_negative=True, risk=2.0))
        db.flush()
        result = ValidationGateService(min_closed=20, failed_setup_max_pct=35,
                                       positive_then_negative_max_pct=25).evaluate(db)
        assert result["positive_then_negative_rate_pct"] == 100.0
        assert result["gates"]["expectancy_proven_positive"] is True
        assert result["ready"] is True
    finally:
        db.close()


def test_trades_without_planned_risk_do_not_enter_the_mean():
    db = _db_session()
    try:
        _window(db, [0.5, 0.6, 0.7, 0.5, 0.6, 0.7])
        db.add(_signal(99, pnl=-50.0, risk=0.0))
        db.flush()
        exp = ValidationGateService(min_closed=7, failed_setup_max_pct=35).evaluate(db)["expectancy"]
        assert exp["n"] == 6
        assert exp["mean_r"] == 0.6
    finally:
        db.close()
