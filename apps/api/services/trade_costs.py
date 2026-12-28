"""Издержки сделки в процентах номинала (#bury-cascade-2026-12-28).

Та же формула, что была в tp_reachability.round_trip_cost_pct и
ExitPolicyService._fee_rate (модули удалены вместе с каскадом): тейкер на обе
ноги + буфер проскальзывания. Комиссия — из метаданных биржи исполнения, без
них — FUTURES_TAKER_FEE (своп) или SPOT_TAKER_FEE.
"""
from __future__ import annotations

from core.config import settings


def taker_fee(symbol: str | None, market_type: str | None = None) -> tuple[float, str]:
    market_type_value = market_type or getattr(settings, "execution_market_type", settings.MARKET_TYPE)
    if symbol:
        try:
            from services.exchange_factory import get_exchange_client

            rates = get_exchange_client().trading_fee_rates(symbol, market_type_value)
            taker = rates.get("taker")
            if taker is not None:
                return float(taker), str(rates.get("source", "exchange_or_metadata"))
        except Exception:  # noqa: BLE001 — метаданных нет → комиссия из настроек
            pass
    if market_type_value in ["swap", "futures", "perp"]:
        return float(settings.FUTURES_TAKER_FEE), "fallback_futures_settings"
    return float(settings.SPOT_TAKER_FEE), "fallback_spot_settings"


def round_trip_cost_pct(symbol: str | None) -> float:
    """Круг издержек в % номинала: тейкер на обе ноги + буфер проскальзывания."""
    try:
        fee, _ = taker_fee(symbol)
    except Exception:  # noqa: BLE001
        fee = float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))
    return (float(fee) * 2 + float(getattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0))) * 100.0
