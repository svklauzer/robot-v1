"""Предохранители перед выходом в live (#live-prep-2026-07-25)."""
from datetime import datetime, timedelta, timezone

from core.config import Settings, settings
from services.live_safety import LiveSafetyService


# ── Блокеры готовности после удаления каскада (#config-cleanup-2026-12-28) ──
# Рампа риска, кэп нотионала по сайзингу каскада, ось грейда и учёт маржи
# параллельных контуров ушли вместе с каскадом, сеткой и арбитражем. Остались
# инфраструктура, согласованность глобальных рубильников live и опечатки режимов.

def _live_settings(**over):
    base = dict(APP_ENV="development", ENABLE_LIVE_ORDERS=True, TRADING_MODE="live_limited",
                ROBOT_MODE="live", TELEGRAM_BOT_TOKEN="token")
    base.update(over)
    return Settings(**base)


def test_consistent_global_live_switches_raise_no_blockers():
    assert _live_settings().production_blockers() == []


def test_global_live_switch_with_paper_robot_mode_is_blocked():
    blockers = _live_settings(ROBOT_MODE="paper").production_blockers()
    assert any("ROBOT_MODE=paper" in b for b in blockers), blockers


def test_a_typo_in_the_donchian_mode_is_a_blocker_not_a_silent_fallback():
    blockers = _live_settings(DONCHIAN_EXECUTION_MODE="lvie").production_blockers()
    assert any("DONCHIAN_EXECUTION_MODE" in b for b in blockers), blockers


# ── Дневной лимит числа сделок ────────────────────────────────────────────────

class _FakeSignal:
    pass


class _CountQuery:
    def __init__(self, n):
        self._n = n

    def filter(self, *a, **k):
        return self

    def count(self):
        return self._n

    def all(self):
        # (#breaker-sees-only-closed-2026-09-20) Предохранитель спрашивает ещё
        # и открытые позиции — здесь их нет, и тест проверяет счётчик сделок.
        return []


class _CountDB:
    def __init__(self, n):
        self._n = n

    def query(self, *a, **k):
        return _CountQuery(self._n)


class _Bot:
    def __init__(self):
        self.id = 1
        self.status = "running"
        self.config_json = {}


def _snapshot_with_trades(n, limit):
    old = settings.MAX_TRADES_PER_DAY
    try:
        settings.MAX_TRADES_PER_DAY = limit
        svc = LiveSafetyService()
        svc.daily_net_pnl_usdt = lambda db, hours=24: 0.0   # изолируем счётчик
        return svc.snapshot(db=_CountDB(n), bot=_Bot(), equity_usdt=950.0)
    finally:
        settings.MAX_TRADES_PER_DAY = old


def test_trade_count_breaker_blocks_at_limit():
    state = _snapshot_with_trades(12, 12)

    assert state["trade_count_blocked"] is True
    assert state["blocked"] is True
    assert any("trade-count" in b for b in state["blockers"])


def test_trade_count_breaker_silent_below_limit():
    state = _snapshot_with_trades(5, 12)

    assert state["trade_count_blocked"] is False
    assert state["blocked"] is False


def test_trade_count_breaker_disabled_by_zero():
    state = _snapshot_with_trades(999, 0)

    assert state["trade_count_blocked"] is False
    assert state["max_trades_per_day"] == 0
