"""(#donchian-engine-2026-12-07) Бумажный Дончиан: вход по пробою закрытого
дня, стоп по 5m, выход по каналу, без догоняния вчерашнего пробоя, лимит плеча."""
import pytest

from core.config import settings
from services import donchian_engine as de

D = de.DAY_MS
T0 = 1_700_000_000_000 // D * D


class FakeMarket:
    def __init__(self, daily, price, m5=None):
        self.daily, self.price, self.m5 = daily, price, m5 or {}

    def ohlcv_since(self, symbol, tf, since, limit):
        if tf == "1d":
            return [b for b in self.daily[symbol] if b[0] >= since]
        return [b for b in self.m5.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


def _flat(n, px=100.0):
    return [[T0 + i * D, px, px * 1.01, px * 0.99, px, 1.0] for i in range(n)]


@pytest.fixture
def eng(monkeypatch):
    de.DonchianEngine._inst = None
    monkeypatch.setattr(de.DonchianEngine, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianEngine, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianEngine, "_cost_pct", staticmethod(lambda s: 0.1))
    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", "A/USDT", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_START_EQUITY_USDT", 1000.0, raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_RISK_PCT", 2.0, raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_RISK_BY_TF", "", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_STOP_CHECK_SEC", 0.0, raising=False)
    yield
    de.DonchianEngine._inst = None


def test_daily_signal_breakout_and_exit_flags():
    bars = _flat(40)
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]
    s = de.daily_signal(bars, entry_n=20, exit_n=10, atr_n=20)
    assert s["breakout"] == "long" and not s["exit_long"] and s["atr"] > 0
    assert s["next_entry_high"] == 106


def test_breakout_opens_sized_by_risk_then_stop_and_channel_exit(eng):
    daily = _flat(40)
    daily[-1] = [daily[-1][0], 100, 106, 100, 105, 1]
    now = daily[-1][0] + D + 3_600_000                      # через час после закрытия дня
    mkt = FakeMarket({"A/USDT": daily}, {"A/USDT": 105.0})
    e = de.DonchianEngine(mkt)
    out = e.tick(now)
    assert out["opened"] and e.positions["A/USDT"]["side"] == "long"
    p = e.positions["A/USDT"]
    # убыток до стопа = 2 % капитала
    assert p["notional"] * (p["entry"] - p["stop"]) / p["entry"] == pytest.approx(20.0, rel=1e-6)
    # тот же бар повторно не обрабатывается
    assert e.tick(now + 60_000)["opened"] == []
    # стоп внутри дня по 5m: свеча пробила стоп
    mkt.m5["A/USDT"] = [[now + 300_000, 104, 104.5, p["stop"] - 1, 103, 1]]
    out = e.tick(now + 700_000)
    assert out["closed"] and out["closed"][0]["reason"] == "stop"
    assert out["closed"][0]["r"] == pytest.approx(-1.0 - (0.1 / 100) * p["notional"] / 20.0, abs=1e-3)


def test_yesterdays_breakout_is_not_chased_after_downtime(eng):
    daily = _flat(40)
    daily[-1] = [daily[-1][0], 100, 106, 100, 105, 1]
    now = daily[-1][0] + D + 10 * 3_600_000                 # 10 ч после закрытия
    e = de.DonchianEngine(FakeMarket({"A/USDT": daily}, {"A/USDT": 105.0}))
    out = e.tick(now)
    assert not out["opened"] and out["skipped"][0]["reason"] == "late"
    assert e.watch["A/USDT"]["breakout"] == "long"


def test_channel_exit_and_flip_at_next_bar(eng):
    daily = _flat(40)
    daily[-1] = [daily[-1][0], 100, 106, 100, 105, 1]
    mkt = FakeMarket({"A/USDT": daily}, {"A/USDT": 105.0})
    e = de.DonchianEngine(mkt)
    e.tick(daily[-1][0] + D + 3_600_000)
    # следующий день закрылся глубоко вниз: ниже 10- и 20-дневного минимума
    nxt = [daily[-1][0] + D, 105, 105, 90, 91, 1]
    mkt.daily["A/USDT"] = daily + [nxt]
    mkt.price["A/USDT"] = 91.0
    out = e.tick(nxt[0] + D + 3_600_000)
    assert out["closed"][0]["reason"] == "channel_exit"
    assert e.positions["A/USDT"]["side"] == "short"          # разворот тем же открытием
    snap = e.snapshot()
    assert snap["totals"]["closed"] == 1 and snap["positions"][0]["side"] == "short"


def test_max_leverage_skips_entry(eng, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_MAX_LEVERAGE", 0.5, raising=False)
    daily = [[T0 + i * D, 100, 100.1, 99.9, 100, 1] for i in range(40)]   # крошечный ATR → огромный номинал
    daily[-1] = [daily[-1][0], 100, 100.5, 100, 100.4, 1]
    e = de.DonchianEngine(FakeMarket({"A/USDT": daily}, {"A/USDT": 100.4}))
    out = e.tick(daily[-1][0] + D + 3_600_000)
    assert not out["opened"] and e.skipped[-1]["reason"] == "max_leverage"


# ── расширение вселенной (#donchian-universe-2026-12-08) ────────────────────

def test_symbols_are_base_plus_extra_without_duplicates(monkeypatch):
    from core.config import settings
    from services import donchian_engine as de

    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", "BTC/USDT,ETH/USDT", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_EXTRA_SYMBOLS", "ETH/USDT, BNB/USDT ,SUI/USDT", raising=False)
    assert de._symbols() == ["BTC/USDT", "ETH/USDT", "BNB/USDT", "SUI/USDT"]
    assert de._group("ETH/USDT") == "base" and de._group("BNB/USDT") == "ext"


def test_extra_universe_is_disjoint_from_base_by_default():
    from core.config import Settings

    cfg = Settings()
    base = {s.strip() for s in cfg.OKX_SYMBOLS.split(",") if s.strip()}
    extra = [s.strip() for s in cfg.DONCHIAN_EXTRA_SYMBOLS.split(",") if s.strip()]
    assert len(extra) == len(set(extra)) and not (base & set(extra))


def test_groups_are_tagged_and_reported_separately(monkeypatch):
    from core.config import settings
    from services import donchian_engine as de

    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", "BTC/USDT", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_EXTRA_SYMBOLS", "SUI/USDT", raising=False)
    closed = [{"r": 1.0, "group": "base"}, {"r": -0.5, "group": "ext"}, {"r": 2.0}]
    out = de.DonchianEngine._by_group(closed)
    assert out["base"]["closed"] == 2 and out["base"]["sum_r"] == 3.0
    assert out["ext"]["closed"] == 1 and out["ext"]["wins"] == 0
