"""(#paradigm-2026-12-10) Решение владельца 10.12: внутридневной каскад —
песочница для данных, капитал — туда, где перевес доказан.

  * лонги трендового движка выключены (TREND_LONG_ENABLED);
  * CRT торгует и против тренда старшего ТФ (CRT_REQUIRE_TREND_ALIGN);
  * право на live каскад получает новой когортой ≥ VALIDATION_MIN_CLOSED_SIGNALS
    сделок с VALIDATION_COHORT_START.

Значения — решения владельца; тесты проверяют механику и то, что дефолт кода
совпадает с блупринтом, а не зашивают сами числа."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.config import Settings, settings
from core.db import Base
from models.signal import Signal
from services.market_intelligence import MarketIntelligenceEngine, MarketIntelligenceResult
from services.validation_gates import ValidationGateService


def _blueprint() -> dict:
    root = Path(__file__).resolve().parents[3]
    with (root / "render.yaml").open(encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    api = next(s for s in doc["services"] if s["name"] == "robot-api")
    return {row["key"]: row.get("value") for row in api["envVars"] if "key" in row}


@pytest.mark.parametrize("key", ["TREND_LONG_ENABLED", "CRT_REQUIRE_TREND_ALIGN",
                                 "VALIDATION_MIN_CLOSED_SIGNALS"])
def test_code_default_matches_the_blueprint(key):
    bp = _blueprint()
    assert key in bp, f"{key} должен быть закреплён в render.yaml"
    assert str(getattr(Settings(), key)).lower() == str(bp[key]).lower()


def test_cohort_start_in_the_blueprint_is_a_date():
    value = _blueprint()["VALIDATION_COHORT_START"]
    assert ValidationGateService._parse_cohort(value) is not None


# ── лонги тренда ────────────────────────────────────────────────────────────

def _engine(monkeypatch, *, action: str, regime: str):
    eng = MarketIntelligenceEngine.__new__(MarketIntelligenceEngine)
    cand = MarketIntelligenceResult(
        symbol="SOL/USDT", source="test", action=action, regime=regime,
        entry_zone=[100.0, 101.0], stop_price=99.0, tp={"tp1": 102.0, "tp2": 104.0},
        confidence_hint=60.0, reason="test", scores={}, timeframes={},
        setup_quality={}, setup_decision="approve", radar_state="none")
    monkeypatch.setattr(eng, "_snapshot_cached", lambda s: {"source": "test", "timeframes": {"1h": object()}})
    monkeypatch.setattr(eng, "_analyze_timeframe", lambda df, tf: {"trend": "trend_up"})
    monkeypatch.setattr(eng, "_score_multi_timeframe", lambda contexts: {})
    monkeypatch.setattr(eng, "_detect_multi_timeframe_regime", lambda contexts, scores: regime)
    monkeypatch.setattr(eng, "_build_multi_timeframe_candidate", lambda **kw: cand)
    for flag in ("ENABLE_CRT_STRATEGY", "ENABLE_RANGE_STRATEGY", "ENABLE_SCALP_STRATEGY"):
        monkeypatch.setattr(settings, flag, False, raising=False)
    return eng


def test_trend_long_is_set_aside_and_the_cascade_is_reopened(monkeypatch):
    monkeypatch.setattr(settings, "TREND_LONG_ENABLED", False, raising=False)
    res = _engine(monkeypatch, action="long", regime="trend_up_candidate").analyze_symbol("SOL/USDT")
    assert res.setup_decision == "trend_long_disabled"


def test_trend_shorts_and_the_switch_back_are_untouched(monkeypatch):
    monkeypatch.setattr(settings, "TREND_LONG_ENABLED", False, raising=False)
    res = _engine(monkeypatch, action="short", regime="trend_down_candidate").analyze_symbol("SOL/USDT")
    assert res.setup_decision == "approve"
    monkeypatch.setattr(settings, "TREND_LONG_ENABLED", True, raising=False)
    res = _engine(monkeypatch, action="long", regime="trend_up_candidate").analyze_symbol("SOL/USDT")
    assert res.setup_decision == "approve"


def test_reversal_longs_are_not_the_trend_engine(monkeypatch):
    monkeypatch.setattr(settings, "TREND_LONG_ENABLED", False, raising=False)
    res = _engine(monkeypatch, action="long", regime="reversal_long_candidate").analyze_symbol("SOL/USDT")
    assert res.setup_decision == "approve"


# ── когорта гейта live ──────────────────────────────────────────────────────

def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[Signal.__table__])
    return sessionmaker(bind=engine)()


def _signal(idx: int, created: datetime) -> Signal:
    return Signal(id=idx, bot_id=1, symbol="BTC/USDT", side="short", status="closed",
                  entry_zone_json={"from": 100, "to": 101}, stop_price=102, tp_json={"tp1": 98},
                  closed_reason="tp2_reached", closed_net_pnl=1.0, net_pnl_stop=-1.0,
                  plan_json={"lifecycle": {}}, created_at=created)


def test_only_the_new_cohort_counts_towards_live():
    db = _db()
    try:
        old = datetime(2026, 12, 1, tzinfo=timezone.utc)
        new = datetime(2026, 12, 12, tzinfo=timezone.utc)
        for i in (1, 2):
            db.add(_signal(i, old))
        for i in (3, 4, 5):
            db.add(_signal(i, new))
        db.flush()
        all_rows = ValidationGateService(min_closed=5, cohort_start="").evaluate(db)
        cohort = ValidationGateService(min_closed=5, cohort_start="2026-12-11").evaluate(db)
        assert all_rows["closed_count"] == 5 and all_rows["gates"]["min_closed_outcomes"] is True
        assert cohort["closed_count"] == 3 and cohort["gates"]["min_closed_outcomes"] is False
        assert cohort["cohort_start"].startswith("2026-12-11")
        assert any("new cohort" in b for b in cohort["blockers"])
    finally:
        db.close()


def test_a_bad_cohort_date_does_not_silently_drop_the_whole_history():
    assert ValidationGateService._parse_cohort("") is None
    assert ValidationGateService._parse_cohort("11.12.2026") is None
    parsed = ValidationGateService._parse_cohort("2026-12-11")
    assert parsed.tzinfo is not None and parsed.isoformat().startswith("2026-12-11T00:00:00")
