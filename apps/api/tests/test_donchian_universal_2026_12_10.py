"""(#donchian-universal-2026-12-10) Дончиан на любом таймфрейме: одно правило
в барах, фильтры таблицы — варианты, вердикт проверки — по ячейкам."""
from __future__ import annotations

import random

import pytest

from core.config import settings
from services import donchian_engine as de
from services import donchian_live as dl
from services import donchian_tf_test as tt
from services import htf_trend_test as H

H4 = de.TF_MS["4h"]
M15 = de.TF_MS["15m"]
T0 = 1_700_000_000_000 // de.DAY_MS * de.DAY_MS


class Market:
    def __init__(self, bars: dict, price: dict, stop_bars=None):
        self.bars, self.price, self.stop_bars = bars, price, stop_bars or {}
        self.calls: list = []

    def ohlcv_since(self, symbol, tf, since, limit):
        self.calls.append((symbol, tf))
        src = self.bars if tf in self.bars.get("_tfs", ()) else self.stop_bars
        return [b for b in src.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


def _series(n, step_ms, px=100.0, start=T0):
    bars = [[start + i * step_ms, px, px * 1.01, px * 0.99, px, 1.0] for i in range(n)]
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]
    return bars


@pytest.fixture
def cfg(monkeypatch):
    de.DonchianEngine._inst = None
    de._BOOKS.clear()
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.1))
    for k, v in {"DONCHIAN_SYMBOLS": "A/USDT", "DONCHIAN_EXTRA_SYMBOLS": "", "DONCHIAN_TIMEFRAMES": "1d,4h",
                 "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_RISK_BY_TF": "", "DONCHIAN_FILTERS": "",
                 "DONCHIAN_STOP_CHECK_SEC": 0.0, "DONCHIAN_EXECUTION_MODE": "paper",
                 "DONCHIAN_MAX_LATE_ENTRY_HOURS": 6.0}.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield
    de.DonchianEngine._inst = None
    de._BOOKS.clear()


def test_same_rule_in_bars_of_any_timeframe_and_late_entry_scales_with_the_bar(cfg):
    bars = _series(40, H4)
    bars_map = {"_tfs": ("4h",), "A/USDT": bars}
    book = de.DonchianBook("4h", Market(bars_map, {"A/USDT": 105.0}))
    close = bars[-1][0] + H4
    out = book.tick(close + 30 * 60_000)                 # полчаса после закрытия 4h-бара
    assert out["opened"] and book.positions["A/USDT"]["side"] == "long"
    p = book.positions["A/USDT"]
    assert p["tf"] == "4h" and p["mode"] == "paper"
    assert p["notional"] * (p["entry"] - p["stop"]) / p["entry"] == pytest.approx(10.0)   # 1% от 1000

    late = de.DonchianBook("4h", Market(bars_map, {"A/USDT": 105.0}))
    out = late.tick(close + 2 * 3_600_000)               # 2 ч: больше четверти 4h-бара
    assert not out["opened"] and out["skipped"][0]["reason"] == "late"


def test_bars_are_not_requested_before_the_next_bar_can_close(cfg):
    bars = _series(40, H4)
    mkt = Market({"_tfs": ("4h",), "A/USDT": bars}, {"A/USDT": 100.0})
    book = de.DonchianBook("4h", mkt)
    close = bars[-1][0] + H4
    book.auto = False
    book.tick(close + 60_000)
    n = sum(1 for c in mkt.calls if c[1] == "4h")
    book.tick(close + H4 - 60_000)                        # следующий бар ещё идёт
    assert sum(1 for c in mkt.calls if c[1] == "4h") == n
    book.tick(close + H4 + 60_000)                        # закрылся — спрашиваем
    assert sum(1 for c in mkt.calls if c[1] == "4h") == n + 1


def test_intraday_books_check_stops_on_one_minute_candles(cfg):
    assert de.stop_tf("5m") == "1m" and de.stop_tf("15m") == "1m"
    assert de.stop_tf("1h") == "5m" and de.stop_tf("1d") == "5m" and de.stop_tf("1w") == "5m"
    bars = _series(40, M15)
    close = bars[-1][0] + M15
    mkt = Market({"_tfs": ("15m",), "A/USDT": bars}, {"A/USDT": 105.0})
    book = de.DonchianBook("15m", mkt)
    book.tick(close + 30_000)
    p = book.positions["A/USDT"]
    mkt.stop_bars["A/USDT"] = [[close + 60_000, 104, 104.2, p["stop"] - 0.5, 103, 1]]
    out = book.tick(close + 150_000)
    assert ("A/USDT", "1m") in mkt.calls
    assert out["closed"] and out["closed"][0]["reason"] == "stop"


def test_variants_from_the_table(cfg, monkeypatch):
    # EMA200: лонг только выше, шорт только ниже
    up = [[T0 + i * H4, p, p * 1.001, p * 0.999, p, 1] for i, p in ((i, 100 + i * 0.1) for i in range(260))]
    ind = de.variant_indicators(up, "ema200")
    assert de.variant_pass("ema200", ind, up, 259, "long", H4) is True
    assert de.variant_pass("ema200", ind, up, 259, "short", H4) is False
    assert de.variant_pass("ema200", ind, up, 150, "long", H4) is False, "нет индикатора — нет входа"
    # ADX ≥ 20 в ровном тренде
    ind = de.variant_indicators(up, "adx20")
    assert de.variant_pass("adx20", ind, up, 259, "long", H4) is True
    # часы ликвидности: вход по закрытию бара в 12–21 UTC
    day = T0
    at_14 = [[day + 13 * 3_600_000 + 45 * 60_000, 1, 1, 1, 1, 1]]     # бар 13:45 закрывается в 14:00
    at_03 = [[day + 2 * 3_600_000 + 45 * 60_000, 1, 1, 1, 1, 1]]
    assert de.variant_pass("liquid_hours", {}, at_14, 0, "long", M15) is True
    assert de.variant_pass("liquid_hours", {}, at_03, 0, "long", M15) is False
    # вариант, которого таблица для таймфрейма не советует, игнорируется
    monkeypatch.setattr(settings, "DONCHIAN_FILTERS", "5m:ema200, 4h:ema200, 15m:liquid_hours")
    assert de.variant_for("5m") == "none" and de.variant_for("4h") == "ema200"
    assert de.variant_for("15m") == "liquid_hours" and de.variant_for("1d") == "none"


def test_book_with_a_filter_skips_breakouts_the_filter_rejects(cfg, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_FILTERS", "15m:liquid_hours")
    night = _series(40, M15, start=T0 - 30 * M15)          # последний бар закрывается ночью
    close = night[-1][0] + M15
    assert not (12 <= (close // 3_600_000) % 24 < 21)
    book = de.DonchianBook("15m", Market({"_tfs": ("15m",), "A/USDT": night}, {"A/USDT": 105.0}))
    out = book.tick(close + 30_000)
    assert not out["opened"] and out["skipped"][0]["reason"] == "filter_liquid_hours"


def test_inactive_book_with_positions_is_managed_without_new_entries(cfg, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_TIMEFRAMES", "1d")
    de.get_book("1h").positions["A/USDT"] = {"symbol": "A/USDT", "side": "long", "entry": 1.0, "stop": 0.9,
                                             "notional": 10.0, "qty": 10.0, "risk_usd": 1.0}
    plan = {b.tf: allow for b, allow in de.books_to_tick()}
    assert plan == {"1d": True, "1h": False}


def test_weekly_candles_are_supported_by_the_candle_store():
    from services import candle_store

    assert candle_store._TF_MS["1w"] == de.TF_MS["1w"]


def _walk(n, seed, step=de.DAY_MS):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n):
        o = px
        c = max(1.0, o * (1 + rnd.gauss(0.0005, 0.03)))
        h, l = max(o, c) * (1 + abs(rnd.gauss(0, 0.01))), min(o, c) * (1 - abs(rnd.gauss(0, 0.01)))
        out.append([T0 + i * step, o, h, l, c, 1.0])
        px = c
    return out


def test_daily_bare_rule_reproduces_the_07_12_measurement_trade_for_trade():
    cs = _walk(500, 7)
    for params in tt.PARAMS:
        mine = tt.symbol_trades("X/USDT", cs, params, tf="1d", variant="none", cost=0.1)
        ref = [t for t in H.symbol_trades("donchian", "X/USDT", cs, params, cost=0.1) if t["exit"] == "channel"]
        key = lambda t: (t["kind"], t["side"], t["ts"], round(t["r"], 10))  # noqa: E731
        assert sorted(map(key, mine)) == sorted(map(key, ref)), params


def test_holding_time_and_funding_are_counted_in_bars_of_the_timeframe():
    cs = _walk(600, 3, step=de.TF_MS["5m"])
    idx = {int(c[0]): i for i, c in enumerate(cs)}
    trades = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], tf="5m", variant="none", cost=0.1)
    assert trades
    for t in trades:
        bars_held = t["exit_j"] - idx[t["ts"]] + 1
        assert t["held_days"] == pytest.approx(bars_held * de.TF_MS["5m"] / de.DAY_MS)


def test_test_run_writes_verdicts_per_group_and_variant_into_the_book(cfg, monkeypatch):
    from services import tp_reachability

    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", "A/USDT,B/USDT", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_EXTRA_SYMBOLS", "C/USDT", raising=False)
    monkeypatch.setattr(tt, "_load", lambda sym, tf, days: _walk(400, sum(map(ord, sym)), step=de.TF_MS[tf]))
    monkeypatch.setattr(tp_reachability, "round_trip_cost_pct", lambda s: 0.1)
    tt._RESULTS.clear()
    tt._STATE.clear()
    tt._STATE.update({"status": "running", "tf": "4h"})
    tt._worker("4h")
    res = tt._RESULTS["4h"]
    assert set(res["verdicts"]) == {"base", "ext"}
    assert set(res["verdicts"]["base"]) == {c[0] for c in tt.cells_for("4h")}
    assert {"none", "ema200", "adx20", "none+tp2r", "none+intrabar"} <= set(res["verdicts"]["base"])
    assert {(r["group"], r["cell"]) for r in res["table"]} == {
        (g, c[0]) for g in ("base", "ext") for c in tt.cells_for("4h")}
    book = de.get_book("4h")
    v = book.validation["base"]["none"]
    assert v["verdict"] in ("accept", "reject", "insufficient") and v["rule"] == de.rule_params()
    assert v["symbols"] == ["A/USDT", "B/USDT"] and res["verdicts"]["ext"]["none"]["symbols"] == ["C/USDT"]
    # 2 символа в группе — меньше порога: вердикт «недостаточно», денег нет
    assert v["verdict"] == "insufficient" and dl.validated_groups(book) == []
    assert tt.start_or_get("4h")["status"] == "done"


def test_young_coin_history_is_found_by_shrinking_the_window(monkeypatch):
    """(#tf-test-young-coins-2026-12-10) Биржа отдаёт пустую первую страницу,
    если окно начинается до листинга. Окно сжимается до истории — как в
    прежних замерах, до 120 дней; прежде D1 останавливался на 900 днях, и
    HYPE, PI, ZEC, CHIP, ENA выпадали с «0 баров»."""
    from services import candle_store

    asked: list = []

    def fake_get(sym, *, tf, days, max_pages, **_kw):
        asked.append(days)
        return _walk(int(days), 11) if days <= 400 else []

    monkeypatch.setattr(candle_store, "get", fake_get)
    monkeypatch.setattr(candle_store, "forget", lambda *a, **k: None)
    cs = tt._load("YOUNG/USDT", "1d", 3000.0)
    assert cs and asked[-1] <= 400 and min(asked) >= 120


def test_endpoint_rejects_unknown_timeframes():
    assert tt.start_or_get("2h")["status"] == "error"
