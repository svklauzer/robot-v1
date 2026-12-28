"""Страница конфигурации: видно всё, кроме секретов (#config-visibility-2026-08-21).

Главный риск такой страницы — превратиться в способ прочитать ключи биржи через
браузер. Поэтому маскировка проверяется отдельно и по паттерну имени, а не по
перечню: новый ключ с секретом появится раньше, чем кто-то вспомнит дополнить
список.
"""
from __future__ import annotations

import os

from services import config_inspector as ci


def _all_rows(payload: dict) -> list[dict]:
    return [row for group in payload["groups"] for row in group["items"]]


def test_secrets_are_never_exposed():
    payload = ci.effective_config()
    for row in _all_rows(payload):
        if row["secret"]:
            assert row["value"] in ("задан", "не задан"), (
                f"{row['name']}: значение секрета не должно отдаваться наружу"
            )
            assert row["default"] is None


def test_known_secret_names_are_classified_as_secret():
    for name in ("JWT_SECRET", "HTX_API_KEY", "HTX_API_SECRET",
                 "TELEGRAM_BOT_TOKEN", "OWNER_PASSWORD", "DATABASE_URL"):
        assert ci.is_sensitive(name) is True, f"{name} обязан быть замаскирован"


def test_plain_settings_are_not_masked():
    for name in ("DONCHIAN_RISK_PCT", "LIVE_MAX_LEVERAGE", "DONCHIAN_SIGNALS_ENABLED"):
        assert ci.is_sensitive(name) is False


def test_source_reflects_environment(monkeypatch):
    """Источник определяется наличием ключа в env, а не совпадением значений."""
    monkeypatch.setenv("DONCHIAN_STOP_ATR", "3.0")
    payload = ci.effective_config()
    row = next(r for r in _all_rows(payload) if r["name"] == "DONCHIAN_STOP_ATR")
    assert row["source"] == "env"

    monkeypatch.delenv("DONCHIAN_STOP_ATR", raising=False)
    payload = ci.effective_config()
    row = next(r for r in _all_rows(payload) if r["name"] == "DONCHIAN_STOP_ATR")
    assert row["source"] == "default"


def test_safety_pins_are_never_offered_for_removal():
    """Совпадение с дефолтом не делает выключатель лишним (#pinning-2026-08-21).

    Первая версия метрики предлагала к удалению ENABLE_LIVE_ORDERS, ROBOT_MODE и
    лимиты убытка. Удалить их — значит вернуть власть над реальными деньгами
    дефолту в config.py.
    """
    for name in ("ENABLE_LIVE_ORDERS", "ROBOT_MODE", "MAX_DAILY_LOSS_PCT",
                 "DONCHIAN_LIVE_ENABLED", "DONCHIAN_EXECUTION_MODE", "DONCHIAN_SIGNALS_ENABLED",
                 "DONCHIAN_ENVELOPE_PCT", "LIVE_EXECUTION_MODE"):
        assert ci.is_pinned_on_purpose(name), f"{name} — предохранитель, удалять нельзя"


def test_calibrated_trading_params_stay_pinned():
    """Активно калибруемые пороги — тоже не шум.

    Каналы, риск и таймфреймы книг меняются решениями владельца по замерам.
    Убрать их из блупринта — значит спрятать поведение системы в дефолты кода,
    где его никто не читает, и потерять защиту от случайной правки дефолта.
    """
    for name in ("DONCHIAN_ENTRY_N", "DONCHIAN_EXIT_N", "DONCHIAN_STOP_ATR",
                 "DONCHIAN_RISK_BY_TF", "DONCHIAN_TIMEFRAMES", "DONCHIAN_WFO_APPLY",
                 "DONCHIAN_LIVE_TIMEFRAMES", "ACTIVE_EXCHANGE", "OKX_SYMBOLS"):
        assert ci.is_pinned_on_purpose(name), f"{name} — параметр поведения, закрепляем"


def test_removable_and_protected_partition_pinned():
    payload = ci.effective_config()
    pinned = set(payload["pinned_env_keys"])
    assert set(payload["removable_env_keys"]) | set(payload["protected_env_keys"]) == pinned
    assert not (set(payload["removable_env_keys"]) & set(payload["protected_env_keys"]))


def test_totals_add_up():
    payload = ci.effective_config()
    assert payload["from_env"] + payload["from_default"] == payload["total"]
    assert len(_all_rows(payload)) == payload["total"]
