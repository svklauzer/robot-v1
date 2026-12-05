"""Течи капитала, найденные 04.12.2026 (scripts/leak_audit.py).

Проверяются механизмы, а не значения порогов: значения закреплены в
render.yaml, а здесь пороги прибиваются monkeypatch'ем внутри теста.
"""
from __future__ import annotations

import pytest

from core.config import Settings, settings
from services.entry_zone import evaluate as entry_zone_evaluate
from services.exit_policy import ExitPolicyService


# ── полоса фиксации до TP1: только для движков из списка ─────────────────────

def _tz_ctx_intact():
    return {"kama": 100.0, "adx": 20.0, "adx_peak": 20.0, "obv": 1000.0, "obv_ema20": 800.0}


def _band_setup(monkeypatch):
    monkeypatch.setattr(settings, "TZ_TREND_EXIT_ONLY", True, raising=False)
    monkeypatch.setattr(settings, "TZ_USE_DYNAMIC_ATR_STOPS", False, raising=False)
    monkeypatch.setattr(settings, "TZ_EXIT_KAMA_BUFFER_PCT", 0.50, raising=False)
    monkeypatch.setattr(settings, "TZ_EXIT_ADX_PEAK_MIN", 35.0, raising=False)
    monkeypatch.setattr(settings, "TZ_EXIT_CONDITIONS", "kama,adx", raising=False)
    monkeypatch.setattr(settings, "TZ_MFE_GIVEBACK_BACKSTOP_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "TREND_CAPTURE_BAND_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "TREND_CAPTURE_ARM_PCT", 0.60, raising=False)
    monkeypatch.setattr(settings, "TREND_CAPTURE_GIVEBACK_SHARE", 0.30, raising=False)
    monkeypatch.setattr(settings, "TREND_CAPTURE_FLOOR_PCT", 0.30, raising=False)
    monkeypatch.setattr(settings, "TREND_RIDE_MIN_MFE_TO_PROTECT_PCT", 1.20, raising=False)
    monkeypatch.setattr(settings, "MIN_PROTECTIVE_NET_USDT", 0.0, raising=False)


def _band_call(regime: str):
    # MFE 0.90%, текущий +0.55%: отдано 39% пика (>30%), уровень 0.63% выше пола.
    return ExitPolicyService().before_tp1_decision(
        side="long", entry_price=100.0, current_price=100.55,
        stop_price=99.0, tp1_price=101.5, mfe_pct=0.90,
        trade_mode="trend", position_notional_usdt=500.0,
        market_type="swap", symbol=None, regime=regime,
        tz_context=_tz_ctx_intact(),
    )


def test_band_fires_for_crt(monkeypatch):
    _band_setup(monkeypatch)
    monkeypatch.setattr(settings, "TREND_CAPTURE_BAND_ENGINES", "crt", raising=False)

    d = _band_call("crt")
    assert d.exit is True and d.reason == "trend_capture_band"


def test_band_holds_a_breathing_trend(monkeypatch):
    """Тренд, откативший 30% от MFE до TP1, чаще доходит до TP1, чем до стопа:
    полоса здесь резала прибыльные сделки."""
    _band_setup(monkeypatch)
    monkeypatch.setattr(settings, "TREND_CAPTURE_BAND_ENGINES", "crt", raising=False)

    for regime in ("trend_up_candidate", "trend_down_candidate", "reversal_long_candidate"):
        d = _band_call(regime)
        assert d.reason != "trend_capture_band", regime


def test_band_engine_list_is_the_switch(monkeypatch):
    _band_setup(monkeypatch)
    monkeypatch.setattr(settings, "TREND_CAPTURE_BAND_ENGINES", "crt,trend", raising=False)
    assert _band_call("trend_up_candidate").reason == "trend_capture_band"

    monkeypatch.setattr(settings, "TREND_CAPTURE_BAND_ENGINES", "", raising=False)
    assert _band_call("crt").reason != "trend_capture_band"


# ── скальп входит только лимитом ─────────────────────────────────────────────

def _fresh_book(**over):
    # Спред узкий, первые уровни плотные, CVD нейтральный — «книга в порядке».
    snap = {
        "bids": [[99.99, 50], [99.98, 40], [99.97, 30], [99.96, 20], [99.95, 10]],
        "asks": [[100.01, 50], [100.02, 40], [100.03, 30], [100.04, 20], [100.05, 10]],
        "ts": None,
    }
    snap.update(over)
    return snap


def _maker_setup(monkeypatch, fresh=True):
    monkeypatch.setattr(settings, "ENTRY_ORDER_TYPE", "limit", raising=False)
    monkeypatch.setattr(settings, "MAKER_ONLY_ENTRY_REGIMES", "scalp", raising=False)
    monkeypatch.setattr(settings, "ENTRY_ZONE_DEPTH_AWARE", True, raising=False)
    from services import entry_zone as ez
    from services.orderbook_analyzer import DepthSignal

    real = ez.OrderBookAnalyzer.analyze

    def _analyze(snapshot):
        sig = real(snapshot)
        return DepthSignal(**{**sig.__dict__, "fresh": fresh, "spread_pct": 0.02,
                              "cvd_ratio": 0.0, "cvd_trades": 0})

    monkeypatch.setattr(ez.OrderBookAnalyzer, "analyze", staticmethod(_analyze))


def test_scalp_joins_the_best_level_instead_of_crossing_the_spread(monkeypatch):
    _maker_setup(monkeypatch)
    d = entry_zone_evaluate(side="long", last_price=100.0, snapshot=_fresh_book(), regime="scalp")
    assert d.allowed and d.mode == "limit_join" and d.entry_price == 99.99

    d = entry_zone_evaluate(side="short", last_price=100.0, snapshot=_fresh_book(), regime="scalp")
    assert d.allowed and d.mode == "limit_join" and d.entry_price == 100.01


def test_trend_keeps_market_entry_on_a_healthy_book(monkeypatch):
    _maker_setup(monkeypatch)
    d = entry_zone_evaluate(side="long", last_price=100.0, snapshot=_fresh_book(),
                            regime="trend_up_candidate")
    assert d.mode == "market"


def test_scalp_without_a_fresh_book_has_no_trade(monkeypatch):
    _maker_setup(monkeypatch, fresh=False)
    d = entry_zone_evaluate(side="long", last_price=100.0, snapshot=_fresh_book(), regime="scalp")
    assert d.allowed is False and d.mode == "reject"


def test_maker_only_is_inert_when_entries_go_by_market(monkeypatch):
    _maker_setup(monkeypatch)
    monkeypatch.setattr(settings, "ENTRY_ORDER_TYPE", "market", raising=False)
    d = entry_zone_evaluate(side="long", last_price=100.0, snapshot=_fresh_book(), regime="scalp")
    assert d.mode == "market"


# ── объявления настроек ─────────────────────────────────────────────────────

def test_new_settings_are_declared():
    names = set(Settings.model_fields)
    for key in ("TREND_CAPTURE_BAND_ENGINES", "MAKER_ONLY_ENTRY_REGIMES",
                "LIMIT_FILL_REQUIRE_TRADE_THROUGH"):
        assert key in names


# ── аварийный стоп ТЗ подписан своей причиной ────────────────────────────────

def test_hard_stop_is_not_reported_as_unknown(monkeypatch):
    from services.tz_trend_exit import evaluate as tz_evaluate

    monkeypatch.setattr(settings, "TZ_HARD_STOP_LOSS_PCT", 3.0, raising=False)
    monkeypatch.setattr(settings, "TZ_EXIT_CONDITIONS", "kama,adx", raising=False)
    monkeypatch.setattr(settings, "TZ_USE_DYNAMIC_ATR_STOPS", False, raising=False)
    # шорт от 100, цена 103.2: аварийный стоп 3% пройден, KAMA выше цены — не пробита
    v = tz_evaluate(side="short", close=103.2, kama=110.0, adx=20.0, adx_peak=20.0,
                    obv=None, obv_ema=None, entry_price=100.0)
    assert v.exit is True and v.reason == "tz_hard_stop"


# ── после TP1: ATR-трейл взводится за TP1, трейл отдачи с гейтом нетто ───────

def _after_tp1(**kw):
    base = dict(side="long", entry_price=100.0, tp2_price=104.0, tp1_price=101.0,
                symbol=None, market_type="swap")
    base.update(kw)
    return ExitPolicyService().after_tp1_decision(**base)


def _post_tp1_setup(monkeypatch):
    monkeypatch.setattr(settings, "TZ_USE_DYNAMIC_ATR_STOPS", True, raising=False)
    monkeypatch.setattr(settings, "TP2_PROGRESSIVE_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_ATR_TRAIL_ARM_MULT", 1.5, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_ATR_TRAIL_BUFFER_MULT", 2.2, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_TRAIL_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_TRAIL_MIN_MFE_PCT", 0.60, raising=False)
    monkeypatch.setattr(settings, "POST_TP1_TRAIL_GIVEBACK_SHARE", 0.40, raising=False)
    monkeypatch.setattr(settings, "MIN_PROTECTIVE_NET_USDT", 0.15, raising=False)


def test_atr_trail_is_not_armed_just_past_tp1(monkeypatch):
    """MFE 1.4% при TP1 1% и ATR 0.5%: взвод на 1.75% не достигнут. Раньше ступень
    считалась взведённой всегда и своим «держим» глушила трейл отдачи."""
    _post_tp1_setup(monkeypatch)
    d = _after_tp1(current_price=100.80, lifecycle={"mfe_pct": 1.4},
                   tz_context={"atr": 0.5}, position_notional_usdt=500.0)
    assert d.exit is True and d.reason == "post_tp1_giveback_trail"


def test_atr_trail_rides_once_armed(monkeypatch):
    _post_tp1_setup(monkeypatch)
    # MFE 3.0% ≥ 1 + 1.5×0.5; уровень 3.0 − 1.1 = 1.9; цена 2.2 выше — держим
    d = _after_tp1(current_price=102.2, lifecycle={"mfe_pct": 3.0},
                   tz_context={"atr": 0.5}, position_notional_usdt=500.0)
    assert d.exit is False
    d = _after_tp1(current_price=101.8, lifecycle={"mfe_pct": 3.0},
                   tz_context={"atr": 0.5}, position_notional_usdt=500.0)
    assert d.exit is True and d.reason == "post_tp1_atr_trailing_stop"


def test_giveback_trail_does_not_book_a_net_loss(monkeypatch):
    """Гейт нетто, потерянный при переписывании 22.09."""
    _post_tp1_setup(monkeypatch)
    monkeypatch.setattr(settings, "MIN_PROTECTIVE_NET_USDT", 50.0, raising=False)
    d = _after_tp1(current_price=100.4, lifecycle={"mfe_pct": 0.9},
                   position_notional_usdt=10.0)
    assert d.exit is False


def test_post_tp1_steps_have_their_own_keys():
    import inspect
    from services import exit_policy, signal_lifecycle

    after = inspect.getsource(exit_policy.ExitPolicyService.after_tp1_decision)
    assert "ATR_TRAIL_START_MULT" not in after
    assert "POST_TP1_ATR_TRAIL_BUFFER_MULT" in after
    lifecycle = inspect.getsource(signal_lifecycle)
    assert '"ATR_FAILED_SETUP_SOFT_MULT"' not in lifecycle
    assert "POST_TP1_ELASTIC_STOP_ATR_MULT" in lifecycle
    assert "tp1_price=tp1" in lifecycle
    for mod in (exit_policy, signal_lifecycle):
        assert 'getattr(settings, "TZ_USE_DYNAMIC_ATR_STOPS"' not in inspect.getsource(mod)


# ── CRT: свой выход и цель на середине диапазона ────────────────────────────

def _crt_exit(monkeypatch, *, current, mfe, regime="crt"):
    _band_setup(monkeypatch)
    monkeypatch.setattr(settings, "TZ_EXIT_ENGINES", "trend,reversal", raising=False)
    monkeypatch.setattr(settings, "TZ_HARD_STOP_LOSS_PCT", 3.0, raising=False)
    return ExitPolicyService().before_tp1_decision(
        side="long", entry_price=100.0, current_price=current,
        stop_price=95.0, tp1_price=103.0, mfe_pct=mfe,
        trade_mode="trend", position_notional_usdt=500.0,
        market_type="swap", symbol=None, regime=regime,
        # KAMA пробита: трендовый путь закрыл бы сделку tz_kama
        tz_context={"kama": 110.0, "adx": 20.0, "adx_peak": 20.0, "obv": 1.0, "obv_ema20": 1.0},
    )


def test_crt_is_not_judged_by_kama(monkeypatch):
    d = _crt_exit(monkeypatch, current=99.5, mfe=0.2)
    assert d.reason != "tz_kama"
    assert _crt_exit(monkeypatch, current=99.5, mfe=0.2, regime="trend_up_candidate").reason == "tz_kama"


def test_crt_keeps_the_hard_stop(monkeypatch):
    d = _crt_exit(monkeypatch, current=96.9, mfe=0.2)
    assert d.exit is True and d.reason == "hard_stop"


def test_crt_targets_the_middle_of_the_range():
    assert str(settings.CRT_TARGETS_MODE).lower() == "range"


# ── цель оплачивает риск ─────────────────────────────────────────────────────

def test_trend_tp1_closer_than_the_stop_is_not_taken(monkeypatch):
    from services import target_geometry as tg

    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_ENGINES", "trend,crt", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0, raising=False)
    # свежая выгрузка: стоп 2.0%, TP1 1.25% → 0.625R
    v = tg.evaluate(side="long", entry=100.0, stop=98.0, tp1=101.25, tp2=104.0,
                    regime="trend_up_candidate")
    assert v["target_r"] == 0.625 and v["blocks"] is True
    v = tg.evaluate(side="short", entry=100.0, stop=101.0, tp1=98.8, tp2=97.0,
                    regime="trend_down_candidate")
    assert v["target_r"] == 1.2 and v["blocks"] is False


def test_crt_is_judged_by_the_far_edge(monkeypatch):
    from services import target_geometry as tg

    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_ENGINES", "trend,crt", raising=False)
    # TP1 (середина) 0.5R — нормально для CRT; край диапазона (TP2) 1.5R
    v = tg.evaluate(side="long", entry=100.0, stop=98.0, tp1=101.0, tp2=103.0, regime="crt")
    assert v["target_leg"] == "tp2" and v["blocks"] is False
    v = tg.evaluate(side="long", entry=100.0, stop=96.0, tp1=101.0, tp2=103.0, regime="crt")
    assert v["blocks"] is True


def test_geometry_gate_leaves_other_engines_and_obeys_shadow(monkeypatch):
    from services import target_geometry as tg

    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_ENGINES", "trend,crt", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_MODE", "enforce", raising=False)
    assert tg.evaluate(side="long", entry=100, stop=98, tp1=100.5, tp2=101, regime="scalp") is None
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_MODE", "shadow", raising=False)
    v = tg.evaluate(side="long", entry=100, stop=98, tp1=100.5, tp2=104, regime="trend_up_candidate")
    assert v["would_block"] is True and v["blocks"] is False


def test_the_loop_runs_the_geometry_gate_on_both_paths():
    import inspect
    from workers.robot_loop import RobotLoop

    src = inspect.getsource(RobotLoop)
    assert src.count("_tg.evaluate(") == 2


# ── пороги «против пыли» не зависят от плеча ────────────────────────────────

def test_dust_floor_does_not_shrink_with_leverage():
    import inspect
    from services.trade_plan import TradePlanBuilder

    src = inspect.getsource(TradePlanBuilder.build_plan)
    assert "relaxed_min_tp1 = entry_notional * relax_margin_pct" in src
    assert "required_margin * relax_margin_pct" not in src


def test_late_entry_is_full_size():
    assert float(settings.RSI_LATE_ENTRY_RISK_MULTIPLIER) == 1.0


# ── стоп не шире TP1 (за флагом) ─────────────────────────────────────────────

def test_stop_cap_is_off_until_checked():
    assert str(settings.TREND_STOP_CAP_MODE).lower() == "off"


def test_stop_cap_pulls_the_stop_to_one_r_of_tp1(monkeypatch):
    from services import target_geometry as tg

    monkeypatch.setattr(settings, "TREND_STOP_CAP_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0, raising=False)
    # лента 05.12, LINK: шорт 7.433, стоп 7.6105 (2.39%), TP1 7.3389 (1.27%)
    c = tg.cap_stop(side="short", entry=7.433, stop=7.6105128, tp1=7.3389, regime="trend_down_candidate")
    assert c["applied"] and c["stop"] == pytest.approx(7.433 + (7.433 - 7.3389))
    assert tg.evaluate(side="short", entry=7.433, stop=c["stop"], tp1=7.3389, tp2=7.0,
                       regime="trend_down_candidate")["blocks"] is False
    # CRT и уже хорошая геометрия — не трогаем
    assert tg.cap_stop(side="long", entry=100, stop=96, tp1=101, regime="crt")["applied"] is False
    assert tg.cap_stop(side="long", entry=100, stop=99, tp1=101.5,
                       regime="trend_up_candidate")["applied"] is False


def test_stop_cap_shadow_only_reports(monkeypatch):
    from services import target_geometry as tg

    monkeypatch.setattr(settings, "TREND_STOP_CAP_MODE", "shadow", raising=False)
    c = tg.cap_stop(side="long", entry=100, stop=98, tp1=101.2, regime="trend_up_candidate")
    assert c["would_apply"] and c["applied"] is False and c["stop"] == 98
