"""Paper и live — одна система: отбор входа не зависит от TRADING_MODE
(#paper-live-parity-entry-2026-12-10).

Раньше в live/live_limited (ровно те режимы, которых требует live_preflight)
фильтр публикации пропускал только A+/A при setup ≥ 70 и confidence ≥ 68, а
production gate требовал net RR до TP1 ≥ 0.85–0.95. По выгрузке 10.12 (тренд и
разворот с 05.09, n=772) live взял бы 16.5% входов, грейд B — ни одного, и
отобранная часть не лучше отсечённой (по половинам знак разницы меняется).
"""
from __future__ import annotations

import inspect
import itertools

import pytest

from core.config import settings
from services.production_entry_gate import ProductionEntryGate
from services.signal_quality import SignalQualityService

MODES = ["paper_trade", "paper_signal", "live", "live_limited", "live_signal", "live_trade"]
GRADES = ["A+", "A", "B", "C"]


def _publish(monkeypatch, mode, grade, setup, conf):
    monkeypatch.setattr(settings, "TRADING_MODE", mode, raising=False)
    sq = {"weak_volume_count": 0, "trend_alignment": 40.0, "entry_timing": 20.0, "volume_confirmation": 10.0}
    return SignalQualityService().should_publish_to_clients(
        grade=grade, setup_score=setup, effective_confidence=conf,
        setup_decision="approve", setup_quality=sq)


def test_publish_decision_is_the_same_in_every_mode(monkeypatch):
    for grade, setup, conf in itertools.product(GRADES, [55, 59, 61, 63, 71, 77, 81, 90], [59, 61, 69, 73, 75]):
        decisions = {mode: _publish(monkeypatch, mode, grade, setup, conf) for mode in MODES}
        assert len(set(decisions.values())) == 1, (grade, setup, conf, decisions)


def test_grade_b_is_traded_in_live_as_in_paper(monkeypatch):
    """Грейд B (не хуже A при равных месяце и движке) больше не отсекается live."""
    paper = _publish(monkeypatch, "paper_trade", "B", 75.0, 70.0)
    live = _publish(monkeypatch, "live_limited", "B", 75.0, 70.0)
    assert paper is True and live is True


def _gate(monkeypatch, mode, grade, setup, conf, rr1, rr2):
    monkeypatch.setattr(settings, "TRADING_MODE", mode, raising=False)
    for g in ("A_PLUS", "A", "B"):
        monkeypatch.setattr(settings, f"PROD_GATE_{g}_MIN_RR_TP1_PAPER", 0.10, raising=False)
    return ProductionEntryGate().check(grade=grade, setup_score=setup, effective_confidence=conf,
                                       net_rr_tp1=rr1, net_rr_tp2=rr2, priority_score=100.0)


def test_production_gate_is_the_same_in_every_mode(monkeypatch):
    for grade, setup, conf, rr1, rr2 in itertools.product(
            GRADES, [60, 70, 80], [61, 66, 70], [0.05, 0.3, 0.9, 1.2], [1.2, 1.4, 2.5]):
        outs = {mode: _gate(monkeypatch, mode, grade, setup, conf, rr1, rr2) for mode in MODES}
        verdicts = {(o.allowed, o.reason, o.payload["thresholds"]["min_rr_tp1"] if "thresholds" in o.payload else None)
                    for o in outs.values()}
        assert len(verdicts) == 1, (grade, setup, conf, rr1, rr2, verdicts)


def test_live_no_longer_demands_a_far_tp1(monkeypatch):
    """TP1 — точка фиксации, близкая по замыслу; net_rr_tp1 0.5 проходит и в live."""
    out = _gate(monkeypatch, "live_limited", "A", 70.0, 66.0, 0.5, 2.5)
    assert out.allowed is True and out.payload["thresholds"]["min_rr_tp1"] == pytest.approx(0.10)


def test_live_only_thresholds_are_gone_from_settings_and_code():
    for g in ("A_PLUS", "A", "B"):
        assert not hasattr(settings, f"PROD_GATE_{g}_MIN_RR_TP1")
    import services.production_entry_gate as peg

    assert "TRADING_MODE" not in inspect.getsource(peg)
    body = inspect.getsource(SignalQualityService.should_publish_to_clients)
    assert "TRADING_MODE" not in body and "trading_mode" not in body
