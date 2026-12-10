"""Список MAKER_ONLY_ENTRY_REGIMES принимает и режим целиком, и имя движка (10.12.2026).

Запись "scalp,trend" на trend не действовала: режимы называются
trend_up_candidate / trend_down_candidate, а режим сравнивался со списком
целиком, так что "trend" не совпадал никогда. Пять из последних двадцати семи
сигналов (#1528, #1530, #1533, #1544, #1546) вошли по рынку с причиной «опора
хуже рынка — остаёмся по рынку».

Проверяются механизмы, а не значения порогов: пороги зоны прибиваются
monkeypatch'ем внутри теста. Что именно лежит в списке в проде — решение
владельца; последний тест следит лишь за тем, чтобы запись не была мёртвой.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.config import Settings, settings
from services import entry_zone as ez
from services.orderbook_analyzer import DepthSignal

# Режимы, которые выдаёт система (стратегии и ExposureGuard.engine_of_regime).
_EMITTED = (
    "scalp", "range", "crt",
    "trend_up_candidate", "trend_down_candidate",
    "reversal_long_candidate", "reversal_short_candidate",
    "watch_long_escalated_candidate", "watch_short_escalated_candidate",
)


def _lists(monkeypatch, regimes, order_type="limit"):
    monkeypatch.setattr(settings, "ENTRY_ORDER_TYPE", order_type, raising=False)
    monkeypatch.setattr(settings, "MAKER_ONLY_ENTRY_REGIMES", regimes, raising=False)


def _book_setup(monkeypatch, regimes, *, fresh=True):
    _lists(monkeypatch, regimes)
    monkeypatch.setattr(settings, "ENTRY_ZONE_DEPTH_AWARE", True, raising=False)
    monkeypatch.setattr(settings, "ENTRY_ZONE_MAX_MARKET_SPREAD_PCT", 0.05, raising=False)
    monkeypatch.setattr(settings, "ENTRY_ZONE_MIN_NEAR_DEPTH_SHARE", 0.25, raising=False)
    monkeypatch.setattr(settings, "ENTRY_ZONE_MAX_DRIFT_PCT", 0.60, raising=False)
    real = ez.OrderBookAnalyzer.analyze

    def _analyze(snapshot):
        sig = real(snapshot)
        return DepthSignal(**{**sig.__dict__, "fresh": fresh, "spread_pct": 0.02,
                              "cvd_ratio": 0.0, "cvd_trades": 0})

    monkeypatch.setattr(ez.OrderBookAnalyzer, "analyze", staticmethod(_analyze))


def _healthy_book():
    # Спред узкий, первые уровни плотные, CVD нейтральный — «книга в порядке».
    return {
        "bids": [[99.99, 50], [99.98, 40], [99.97, 30], [99.96, 20], [99.95, 10]],
        "asks": [[100.01, 50], [100.02, 40], [100.03, 30], [100.04, 20], [100.05, 10]],
        "ts": None,
    }


def _thin_book():
    # Первые пять уровней почти пусты, объём лежит глубже: depth_thinness ≈ 0.01,
    # то есть «тонкие первые уровни», как у всех пяти входов по рынку.
    return {
        "bids": [[round(99.99 - 0.01 * i, 2), 1 if i < 5 else 100] for i in range(10)],
        "asks": [[round(100.01 + 0.01 * i, 2), 1 if i < 5 else 100] for i in range(10)],
        "ts": None,
    }


# ── сопоставление режима со списком ──────────────────────────────────────────

@pytest.mark.parametrize("regime", ["trend_up_candidate", "trend_down_candidate",
                                    "trend_up", "trend_down"])
def test_engine_name_in_the_list_matches_every_regime_of_that_engine(monkeypatch, regime):
    _lists(monkeypatch, "scalp,trend")
    assert ez._maker_only(regime) is True


def test_scalp_is_still_matched_by_its_own_name(monkeypatch):
    _lists(monkeypatch, "scalp,trend")
    assert ez._maker_only("scalp") is True


@pytest.mark.parametrize("regime", ["range", "crt", "reversal_long_candidate",
                                    "watch_short_escalated_candidate", "something_new", "", None])
def test_engines_outside_the_list_are_left_alone(monkeypatch, regime):
    _lists(monkeypatch, "scalp,trend")
    assert ez._maker_only(regime) is False


def test_a_full_regime_name_in_the_list_matches_only_that_regime(monkeypatch):
    _lists(monkeypatch, "trend_up_candidate")
    assert ez._maker_only("trend_up_candidate") is True
    assert ez._maker_only("trend_down_candidate") is False


def test_the_list_ignores_case_and_spaces(monkeypatch):
    _lists(monkeypatch, " Scalp , TREND ")
    assert ez._maker_only(" Trend_Down_Candidate ") is True
    assert ez._maker_only("SCALP") is True


def test_nothing_is_maker_only_when_entries_go_by_market(monkeypatch):
    _lists(monkeypatch, "scalp,trend", order_type="market")
    assert ez._maker_only("trend_up_candidate") is False
    assert ez._maker_only("scalp") is False


# ── решение зоны входа ───────────────────────────────────────────────────────

@pytest.mark.parametrize("side,regime,price", [
    ("long", "trend_up_candidate", 99.99),
    ("short", "trend_down_candidate", 100.01),
])
def test_listed_trend_joins_the_best_level_on_a_healthy_book(monkeypatch, side, regime, price):
    _book_setup(monkeypatch, "scalp,trend")
    d = ez.evaluate(side=side, last_price=100.0, snapshot=_healthy_book(), regime=regime)
    assert d.allowed and d.mode == "limit_join" and d.entry_price == price


def test_trend_stays_by_market_while_only_scalp_is_listed(monkeypatch):
    _book_setup(monkeypatch, "scalp")
    d = ez.evaluate(side="long", last_price=100.0, snapshot=_healthy_book(),
                    regime="trend_up_candidate")
    assert d.mode == "market"


def test_listed_trend_without_a_fresh_book_has_no_trade(monkeypatch):
    _book_setup(monkeypatch, "scalp,trend", fresh=False)
    d = ez.evaluate(side="long", last_price=100.0, snapshot=_healthy_book(),
                    regime="trend_up_candidate")
    assert d.allowed is False and d.mode == "reject"


@pytest.mark.parametrize("side,regime,last", [
    ("long", "trend_up_candidate", 99.0),
    ("short", "trend_down_candidate", 101.0),
])
def test_support_worse_than_market_is_refused_for_a_listed_trend(monkeypatch, side, regime, last):
    # Случай пяти входов по рынку: книга тонкая, опора лежит за рынком.
    _book_setup(monkeypatch, "scalp,trend")
    d = ez.evaluate(side=side, last_price=last, snapshot=_thin_book(), regime=regime)
    assert d.allowed is False and d.mode == "reject"
    assert any("только лимитом" in r for r in d.reasons)

    # Тот же вход без trend в списке идёт по рынку — прежнее поведение.
    _lists(monkeypatch, "scalp")
    d = ez.evaluate(side=side, last_price=last, snapshot=_thin_book(), regime=regime)
    assert d.allowed is True and d.mode == "market"
    assert any("опора хуже рынка" in r for r in d.reasons)


# ── запись списка не должна быть мёртвой ─────────────────────────────────────

def _blueprint_list():
    repo_root = Path(__file__).resolve().parents[3]
    with (repo_root / "render.yaml").open(encoding="utf-8") as fh:
        blueprint = yaml.safe_load(fh)
    api = next(s for s in blueprint["services"] if s["name"] == "robot-api")
    env = {row["key"]: row.get("value") for row in api["envVars"] if "key" in row}
    return env.get("MAKER_ONLY_ENTRY_REGIMES")


@pytest.mark.parametrize("source", ["default", "blueprint"])
def test_every_listed_entry_can_match_a_regime_the_system_emits(monkeypatch, source):
    """Мёртвая запись молча ничего не делает: так «trend» и жил до 10.12."""
    raw = Settings().MAKER_ONLY_ENTRY_REGIMES if source == "default" else _blueprint_list()
    if raw is None:
        pytest.skip("ключа нет в blueprint — действует значение по умолчанию")
    for entry in [e.strip() for e in str(raw).split(",") if e.strip()]:
        _lists(monkeypatch, entry)
        assert any(ez._maker_only(r) for r in _EMITTED), (
            f"запись {entry!r} не совпадает ни с одним режимом: настройка молча ничего не делает"
        )
