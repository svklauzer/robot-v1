"""Вход, когда импульс уже смотрит по тренду (#momentum-late-2026-09-12).

79 сделок с импульсом 15m по тренду: −43.4 USDT, стопов 46%; 60 нейтральных:
+5.8, стопов 30%. Разрыв в обеих половинах 45 дней и в обе стороны. Гейт — в
тени по умолчанию, вердикт пишется в план каждой сделки.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from core.config import settings
from services import momentum_gate
from services.decision_config import snapshot
from services.stop_loss_forensics import _CATEGORICAL

ROOT = Path(__file__).resolve().parents[3]


def _set(monkeypatch, value):
    monkeypatch.setattr(settings, "MOMENTUM_GATE_MODE", value, raising=False)


def _flags(monkeypatch, *, aligned=False, opposed=True):
    monkeypatch.setattr(settings, "MOMENTUM_GATE_BLOCK_ALIGNED", aligned, raising=False)
    monkeypatch.setattr(settings, "MOMENTUM_GATE_BLOCK_OPPOSED", opposed, raising=False)


# (#momentum-reversal-2026-11-23) Гейт развёрнут: по ноябрьской когорте режется
# импульс ПРОТИВ стороны сделки (шорт при бычьем 15m), продолжение — нет.
# Тесты ниже переписаны 04.12 под эту версию; прежние проверяли вето ALIGNED.

def test_counter_momentum_is_the_wrong_side_of_a_reversal(monkeypatch):
    _set(monkeypatch, "shadow")
    _flags(monkeypatch)
    short_into_rally = momentum_gate.evaluate("mtf_trend_down_bullish_weak_structure_confirmed")
    long_into_dump = momentum_gate.evaluate("mtf_trend_up_bearish_normal_structure_confirmed")
    assert short_into_rally["opposed"] and short_into_rally["would_block"]
    assert long_into_dump["opposed"] and long_into_dump["would_block"]


def test_neutral_and_aligned_momentum_pass(monkeypatch):
    _set(monkeypatch, "enforce")
    _flags(monkeypatch)
    for reason in ("mtf_trend_up_neutral_weak_structure_confirmed",
                   "mtf_trend_down_neutral_normal_structure_confirmed",
                   "mtf_trend_down_bearish_strong_structure_confirmed",
                   "mtf_trend_up_bullish_normal_structure_confirmed"):
        assert momentum_gate.evaluate(reason)["blocks"] is False, reason


def test_shadow_records_the_verdict_but_never_blocks(monkeypatch):
    _set(monkeypatch, "shadow")
    _flags(monkeypatch)
    verdict = momentum_gate.evaluate("mtf_trend_down_bullish_strong_structure_confirmed")
    assert verdict["would_block"] is True and verdict["blocks"] is False


def test_enforce_blocks_only_what_the_flags_say(monkeypatch):
    _set(monkeypatch, "enforce")
    _flags(monkeypatch)
    assert momentum_gate.evaluate("mtf_trend_down_bullish_normal_structure_confirmed")["blocks"]
    _flags(monkeypatch, aligned=True, opposed=False)  # откат к версии 12.09 флагами
    assert momentum_gate.evaluate("mtf_trend_up_bullish_normal_structure_confirmed")["blocks"]
    assert not momentum_gate.evaluate("mtf_trend_down_bullish_normal_structure_confirmed")["blocks"]


def test_other_engines_and_off_mode_are_left_alone(monkeypatch):
    _set(monkeypatch, "enforce")
    assert momentum_gate.evaluate("crt_bull_sweep_CRL") is None
    assert momentum_gate.evaluate("micro_scalp_long_support_flow") is None
    _set(monkeypatch, "off")
    assert momentum_gate.evaluate("mtf_trend_up_bullish_normal_structure_confirmed") is None


def test_mode_is_the_same_everywhere():
    """(#momentum-reversal-2026-11-23) Гейт выведен в enforce. Стережём, что
    код, блупринт и снимок конфигурации сделки говорят одно и то же."""
    import yaml

    api = next(x for x in yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))["services"]
               if x["name"] == "robot-api")
    env = {row["key"]: row.get("value") for row in api["envVars"] if "key" in row}
    mode = str(settings.MOMENTUM_GATE_MODE)
    assert env["MOMENTUM_GATE_MODE"] == mode
    assert snapshot(market_type="swap", fee_rate=0.0005)["guards"]["momentum_gate_mode"] == mode


def test_the_loop_checks_it_and_records_it_in_the_plan():
    from workers.robot_loop import RobotLoop

    src = inspect.getsource(RobotLoop)
    assert "momentum_gate.evaluate(" in src
    assert '"momentum_gate": _momentum' in src
    assert 'decision="momentum_aligned_late_entry"' in src


def test_forensics_and_the_feed_know_the_verdict():
    assert any(path == "momentum_gate.would_block" for path, _ in _CATEGORICAL)
    page = (ROOT / "apps/web/app/intelligence/page.tsx").read_text(encoding="utf-8")
    assert '"momentum_aligned_late_entry"' in page
    assert "momentum_aligned_late_entry:" in page
