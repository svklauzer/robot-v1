"""Сетка v2: капитал, площадка, догрузка, фондирование (#grid-v2-hardening-2026-12-17).

Проверены пять заявленных проблем: объём ячейки (шорт-сетка требовала больше
маржи, чем вложено), бюджет мимо конверта и минимумов площадки, лимит 300
свечей за тик (и перецентровка по стенным часам по устаревшей цене), нет
фондирования, нет округления к шагу цены и лоту. Тесты не зашивают пороги
конфигурации: бюджет и лимиты задаются в самих тестах.
"""
from __future__ import annotations

import time

import pytest

from core.config import settings
from services import capital_envelopes as env
from services import grid_v2 as g
from services import grid_v2_engine as ge


def _spec(**kw):
    base = dict(lower=90.0, upper=110.0, grids=4, mode="neutral", spacing="arithmetic",
                investment=100.0, leverage=1.0, maker_fee=0.0, taker_fee=0.0, slippage=0.0)
    base.update(kw)
    return g.GridSpec(**base)


# ── объём ячейки по худшему случаю ──────────────────────────────────────────

def _entry_notional(st: g.GridState, price: float) -> float:
    """Номинал всех ячеек по ценам, по которым каждая наберёт позицию."""
    return sum(st.cells[0].qty * p for p in g.entry_prices(st.spec, price))


@pytest.mark.parametrize("mode", ["neutral", "long", "short"])
def test_all_cells_at_their_entry_prices_use_exactly_the_budget(mode):
    sp = _spec(mode=mode, spacing="geometric", lower=100.0, upper=150.0, grids=10, leverage=3.0)
    st = g.start(sp, 140.0)
    assert _entry_notional(st, 140.0) == pytest.approx(sp.investment * sp.leverage)


def test_short_grid_no_longer_needs_more_margin_than_invested():
    """Прежняя формула: q = I·L / (n · среднее центров). Шорт-сетка у верхнего
    края держит все ячейки по b или по цене старта — номинал выше I·L."""
    sp = _spec(mode="short", spacing="geometric", lower=100.0, upper=150.0, grids=10, leverage=3.0)
    lv = g.levels(sp)
    mid = sum((a + b) / 2 for a, b in zip(lv, lv[1:])) / 10
    old_qty = sp.investment * sp.leverage / (10 * mid)
    old_notional = sum(old_qty * p for p in g.entry_prices(sp, 140.0))
    assert old_notional > sp.investment * sp.leverage * 1.1        # было: перебор > 10%
    st = g.start(sp, 140.0)
    # в худшем случае все ячейки шортовые — до самого верха сетки
    g.run_bar(st, 140.0, 150.0, 140.0, 150.0)
    assert abs(st.position()) == pytest.approx(10 * st.cells[0].qty)
    margin = sum(c.qty * c.entry for c in st.cells if c.holding) / sp.leverage
    assert margin <= sp.investment * (1 + 1e-9)


def test_given_levels_and_qty_are_used_as_is():
    sp = _spec(level_prices=[90.0, 96.0, 100.0, 110.0], cell_qty=0.25)
    st = g.start(sp, 99.0)
    assert [c.a for c in st.cells] == [90.0, 96.0, 100.0]
    assert all(c.qty == 0.25 for c in st.cells)
    assert g.min_step_pct(sp) == pytest.approx((100 / 96 - 1) * 100)
    with pytest.raises(ValueError):
        _spec(level_prices=[90.0, 90.0, 110.0]).validate()
    with pytest.raises(ValueError):
        _spec(cell_qty=0.0).validate()


# ── фондирование ────────────────────────────────────────────────────────────

def test_funding_is_paid_by_longs_and_received_by_shorts_at_positive_rate():
    st = g.start(_spec(mode="long"), 100.0)           # две ячейки выше цены — лонг на старте
    pos = st.position()
    paid = g.settle_funding(st, 100.0, 0.01)
    assert paid == pytest.approx(pos * 100.0 * 0.0001) and st.funding == pytest.approx(paid)
    assert st.realized == pytest.approx(-paid)
    sh = g.start(_spec(mode="short"), 100.0)
    assert g.settle_funding(sh, 100.0, 0.01) < 0                  # шорт получает


def test_run_settles_funding_on_8h_boundaries_by_candle_time():
    assert g.settlements_between(0, g.FUNDING_PERIOD_MS) == 1
    assert g.settlements_between(g.FUNDING_PERIOD_MS, g.FUNDING_PERIOD_MS + 1) == 0
    assert g.settlements_between(g.FUNDING_PERIOD_MS - 1, 3 * g.FUNDING_PERIOD_MS) == 3
    t0 = 7 * 3_600_000                                            # 07:00 UTC, 5m-свечи
    candles = [[t0 + i * 300_000, 100.0, 100.0, 100.0, 100.0, 1] for i in range(36)]
    st = g.run(_spec(mode="long"), candles, funding_rate_pct=0.01)
    assert st.funding == pytest.approx(st.position() * 100.0 * 0.0001)   # один расчёт — 08:00
    assert g.run(_spec(mode="long"), candles).funding == 0.0


# ── разрыв между свечами ────────────────────────────────────────────────────

def test_gap_through_the_stop_closes_at_the_price_after_the_gap():
    st = g.start(_spec(stop_lower=85.0), 100.0)
    q = st.cells[0].qty
    g.run_bar(st, 100, 100, 99, 99)
    g.run_bar(st, 80, 81, 79, 80)            # открытие 80: стоп 85 перепрыгнут
    assert st.stopped == "stop_lower" and st.stop_price == 80
    # купили на 95 и 90 по пути разрыва, закрыли по 80, а не по 85
    assert st.realized == pytest.approx((80 - 95) * q + (80 - 90) * q)


def test_gap_inside_the_range_fills_the_levels_it_passes():
    st = g.start(_spec(), 100.0)
    g.run_bar(st, 100, 100, 99, 99)
    g.run_bar(st, 93, 93.5, 92.5, 93)        # разрыв 99 → 93 проходит уровень 95
    assert st.position() == pytest.approx(st.cells[0].qty)


# ── подбор под бюджет и площадку ────────────────────────────────────────────

def _venue(**kw):
    base = {"symbol": "X/USDT:USDT", "limits_available": True, "min_cost": None, "min_amount": None,
            "price_to_precision": None, "amount_to_precision": None}
    base.update(kw)
    return base


def _fields(**kw):
    base = dict(lower=90.0, upper=110.0, grids=8, mode="neutral", spacing="geometric", leverage=1.0,
                maker_fee=0.0002, taker_fee=0.0005)
    base.update(kw)
    return base


def test_fit_rounds_levels_to_tick_and_qty_down_to_lot():
    tick = lambda x: round(x)                                   # noqa: E731 — шаг цены 1
    lot = lambda q: (q * 1000 // 1) / 1000                     # noqa: E731 — лот 0.001
    spec, plan = ge.fit(_fields(), 100.3, budget=100.0,
                        venue=_venue(price_to_precision=tick, amount_to_precision=lot))
    assert plan["blocked"] is None and spec is not None
    assert all(x == round(x) for x in spec.level_prices)
    assert spec.cell_qty == pytest.approx(round(spec.cell_qty, 3))
    raw = g.worst_qty(g.GridSpec(**{**_fields(), "investment": 100.0, "level_prices": spec.level_prices}), 100.3)
    assert spec.cell_qty <= raw + 1e-12
    st = g.start(spec, 100.3)
    assert sum(spec.cell_qty * p for p in g.entry_prices(spec, 100.3)) <= 100.0 + 1e-9
    assert st.cells[0].qty == spec.cell_qty


def test_fit_reduces_grids_until_a_cell_passes_the_venue_minimum():
    spec, plan = ge.fit(_fields(grids=8), 100.0, budget=40.0, venue=_venue(min_cost=9.0))
    assert plan["blocked"] is None and plan["grids_requested"] == 8
    assert spec.grids < 8 and spec.cell_qty * spec.lower >= 9.0
    # при бо́льшем числе сеток ячейка не прошла бы минимум
    more, _ = ge.fit(_fields(grids=spec.grids + 1), 100.0, budget=40.0, venue=_venue(min_cost=1e9))
    assert more is None


def test_fit_blocks_with_a_reason_when_two_cells_do_not_fit():
    spec, plan = ge.fit(_fields(), 100.0, budget=5.0, venue=_venue(min_cost=10.0))
    assert spec is None and plan["blocked"].startswith("below_venue_min_cost")
    spec, plan = ge.fit(_fields(), 100.0, budget=5.0, venue=_venue(amount_to_precision=lambda q: 0.0))
    assert spec is None and plan["blocked"] == "below_venue_lot"
    spec, plan = ge.fit(_fields(), 100.0, budget=0.0, venue=_venue())
    assert spec is None and plan["blocked"] == "envelope_empty"


def test_unknown_limits_fall_back_to_the_level_floor(monkeypatch):
    monkeypatch.setattr(settings, "GRID_MIN_LEVEL_USDT", 5.0, raising=False)
    spec, plan = ge.fit(_fields(), 100.0, budget=6.0, venue=_venue(limits_available=False))
    assert spec is None and plan["blocked"].endswith("limits_unknown")
    spec, plan = ge.fit(_fields(), 100.0, budget=60.0, venue=_venue(limits_available=False))
    assert spec is not None and spec.cell_qty * spec.lower >= 5.0


def test_fit_refuses_a_step_that_rounding_made_cheaper_than_two_fees():
    tick = lambda x: round(x)                                   # noqa: E731
    fields = _fields(lower=99.0, upper=101.0, grids=2, maker_fee=0.006)
    spec, plan = ge.fit(fields, 100.2, budget=100.0, venue=_venue(price_to_precision=tick))
    assert spec is None and plan["blocked"].startswith("step_below_fees")


# ── бюджет из конверта ──────────────────────────────────────────────────────

class _Mkt:
    def __init__(self, price, candles=None, client=None):
        self.price, self.candles, self.client = price, candles or [], client
        self.calls = []

    def snapshot(self, symbol):
        return {"last": self.price}

    def ohlcv_since(self, symbol, tf, since, limit):
        self.calls.append(since)
        return [c for c in self.candles if c[0] >= since][:limit]


@pytest.fixture
def engine(monkeypatch):
    ge.GridV2Engine._inst = None
    monkeypatch.setattr(ge.GridV2Engine, "_load", lambda self: None)
    saves = []
    monkeypatch.setattr(ge.GridV2Engine, "_save", lambda self: saves.append(1))
    e = ge.GridV2Engine(market=_Mkt(100.0))
    e._saves = saves
    yield e
    ge.GridV2Engine._inst = None


def test_budget_is_the_grid_envelope_share_per_symbol(engine, monkeypatch):
    import services.arb_capital as cap

    monkeypatch.setattr(cap, "available_equity", lambda: 1000.0)
    monkeypatch.setattr(env, "configured_shares", lambda: {env.GRID: 6.0})
    monkeypatch.setattr(env, "used_usdt", lambda contour, db=None, bot_id=None: 0.0)
    monkeypatch.setattr(settings, "GRID_V2_SYMBOLS", "A/USDT,B/USDT,C/USDT", raising=False)
    monkeypatch.setattr(settings, "GRID_V2_INVESTMENT_USDT", 50.0, raising=False)
    money = engine.budget()
    assert money["envelope_usdt"] == pytest.approx(60.0)
    assert money["budget_usdt"] == pytest.approx(20.0)          # 60 / 3 символа
    assert engine.budget(10.0)["budget_usdt"] == pytest.approx(10.0)   # запрошено меньше — меньше
    # конверт занят — остаётся свободный остаток
    monkeypatch.setattr(env, "used_usdt", lambda contour, db=None, bot_id=None: 52.0)
    assert engine.budget()["budget_usdt"] == pytest.approx(8.0)


def test_running_v2_bots_occupy_the_grid_envelope(engine, monkeypatch):
    monkeypatch.setattr(settings, "GRID_ENABLED", False, raising=False)
    engine.bots = {"b1": {"status": "running", "spec": {"investment": 12.5}}}
    assert ge.current() is engine
    assert env._grid_v2_busy() is True and env._grid_v2_used() == pytest.approx(12.5)
    engine.bots = {}
    engine.auto = True
    assert env._grid_v2_busy() is True                     # авто откроет ботов сам
    engine.auto = False
    assert env._grid_v2_busy() is False and env._grid_v2_used() == 0.0


def test_create_records_the_block_and_auto_pauses_the_symbol(engine, monkeypatch):
    monkeypatch.setattr(ge.GridV2Engine, "budget", lambda self, requested=None: {"budget_usdt": 1.0})
    monkeypatch.setattr(ge.GridV2Engine, "_auto_fields",
                        lambda self, symbol, price, mode, leverage: _fields())
    monkeypatch.setattr(settings, "GRID_V2_SYMBOLS", "X/USDT", raising=False)
    engine.auto = True
    out = engine.tick()
    assert out["opened"] == [] and out["blocked"][0]["symbol"] == "X/USDT"
    assert engine.cooldown["X/USDT"] > time.time() + 3600 * 0.5
    assert engine.snapshot()["sizing"]["X/USDT"]["blocked"]
    with pytest.raises(ValueError):
        engine.create("X/USDT", spec=_fields())


# ── тик: догрузка, перецентровка, запись ────────────────────────────────────

def _bot(engine, monkeypatch, *, auto=False, minutes_back=0):
    monkeypatch.setattr(ge.GridV2Engine, "budget", lambda self, requested=None: {"budget_usdt": 100.0})
    spec = dict(lower=90.0, upper=110.0, grids=4, mode="neutral", spacing="arithmetic", investment=100.0,
                leverage=1.0, stop_lower=80.0, stop_upper=120.0, maker_fee=0.0, taker_fee=0.0, slippage=0.0)
    bot = engine.create("X/USDT", spec=spec, auto=auto)
    start = (int(time.time() * 1000) - minutes_back * 60_000) // 60_000 * 60_000
    bot["last_ts"], bot["created_ms"] = start, start
    return bot, start


def test_tick_catches_up_more_than_one_page_after_downtime(engine, monkeypatch):
    bot, t0 = _bot(engine, monkeypatch, minutes_back=1000)
    monkeypatch.setattr(ge.GridV2Engine, "_funding_rate", lambda self, symbol: 0.0)
    engine.market.candles = [[t0 + i * 60_000, 100.0, 100.2, 99.8, 100.0, 1] for i in range(1000)]
    out = engine.tick()
    assert out["advanced"] >= 999 and len(engine.market.calls) >= 4      # 300 за страницу
    assert engine.bots[bot["id"]]["last_ts"] >= t0 + 999 * 60_000


def test_auto_bot_recenters_on_the_candle_where_its_horizon_ends(engine, monkeypatch):
    monkeypatch.setattr(settings, "GRID_V2_RESTART_HOURS", 1.0, raising=False)
    monkeypatch.setattr(ge.GridV2Engine, "_funding_rate", lambda self, symbol: 0.0)
    bot, t0 = _bot(engine, monkeypatch, auto=True, minutes_back=300)
    # цена после горизонта уходит далеко; закрытие обязано быть по свече горизонта
    engine.market.candles = ([[t0 + i * 60_000, 100.0, 100.0, 100.0, 100.0, 1] for i in range(60)]
                             + [[t0 + i * 60_000, 104.0, 104.0, 104.0, 104.0, 1] for i in range(60, 300)])
    out = engine.tick()
    assert out["stopped"] == [{"id": bot["id"], "reason": "horizon"}]
    closed = engine.history[-1]
    assert closed["summary"]["stop_price"] == pytest.approx(100.0)


def test_funding_is_charged_on_settlements_inside_the_tick(engine, monkeypatch):
    monkeypatch.setattr(ge.GridV2Engine, "_funding_rate", lambda self, symbol: 0.05)
    bot, t0 = _bot(engine, monkeypatch, minutes_back=0)
    period = g.FUNDING_PERIOD_MS
    t_set = (t0 // period + 1) * period                       # ближайший расчёт
    bot["last_ts"] = bot["created_ms"] = t_set - 3 * 60_000
    engine.market.candles = [[t_set - 3 * 60_000, 100.0, 100.0, 94.0, 94.0, 1]] + [
        [t_set + (i - 2) * 60_000, 94.0, 94.0, 94.0, 94.0, 1] for i in range(5)]
    monkeypatch.setattr(ge.time, "time", lambda: (t_set + 10 * 60_000) / 1000)
    engine.tick()
    st = ge.state_from_dict(engine.bots[bot["id"]]["state"])
    assert st.position() > 0 and st.funding == pytest.approx(st.position() * 94.0 * 0.0005)


def test_state_is_saved_only_when_something_changed(engine, monkeypatch):
    monkeypatch.setattr(ge.GridV2Engine, "_funding_rate", lambda self, symbol: 0.0)
    bot, t0 = _bot(engine, monkeypatch, minutes_back=0)
    engine._saves.clear()
    engine.market.candles = []
    out = engine.tick()
    assert out["advanced"] == 0 and out["saved"] is False and engine._saves == []


def test_failed_catch_up_moves_neither_cursor_nor_state(engine, monkeypatch):
    bot, t0 = _bot(engine, monkeypatch, minutes_back=10)
    before = (bot["last_ts"], dict(bot["state"]))

    def boom(self, symbol):
        raise RuntimeError("journal down")
    monkeypatch.setattr(ge.GridV2Engine, "_funding_rate", boom)
    monkeypatch.setattr(g, "settlements_between", lambda prev, ts, period_ms=0: 1)
    engine.market.candles = [[t0 + i * 60_000, 100.0, 100.0, 94.0, 94.0, 1] for i in range(5)]
    out = engine.tick()
    assert out["errors"] and (bot["last_ts"], bot["state"]) == before


def test_old_bots_without_new_spec_fields_still_load_and_render(engine):
    st = g.start(_spec(), 100.0)
    d = ge.state_to_dict(st)
    d["spec"].pop("level_prices")
    d["spec"].pop("cell_qty")
    d.pop("funding")
    back = ge.state_from_dict(d)
    assert back.funding == 0.0 and back.spec.level_prices is None
    old_spec = {k: v for k, v in g.spec_dict(st.spec).items() if k not in ("level_prices", "cell_qty", "min_step_pct")}
    engine.bots = {"old": {"id": "old", "symbol": "X/USDT", "auto": False, "status": "running",
                           "created_at": "", "spec": old_spec, "state": d, "summary": st.summary(100.0)}}
    snap = engine.snapshot()
    assert snap["bots"][0]["levels"] == pytest.approx([90, 95, 100, 105, 110])


def test_venue_uses_swap_limits_and_only_a_base_unit_minimum(engine):
    class _Client:
        def __init__(self, unit):
            self.unit, self.seen = unit, []

        def market_limits(self, symbol):
            self.seen.append(symbol)
            return {"amount_unit": self.unit, "min_amount": 0.01, "min_cost": None}

        def price_to_precision(self, symbol, price):
            return round(price, 1)

        def amount_to_precision(self, symbol, amount):
            return amount // 0.001 * 0.001

    okx = _Client("base")
    engine.market = _Mkt(100.0, client=okx)
    v = engine._venue("BTC/USDT")
    assert okx.seen == ["BTC/USDT:USDT"] and v["min_amount"] == 0.01 and v["limits_available"]
    assert v["price_to_precision"](100.04) == 100.0 and v["amount_to_precision"](0.0029) == pytest.approx(0.002)
    htx = _Client(None)                     # минимум в контрактах — с объёмом в монетах не сравнивается
    engine.market = _Mkt(100.0, client=htx)
    assert engine._venue("BTC/USDT")["min_amount"] is None
    engine.market = _Mkt(100.0)             # клиента нет — лимиты неизвестны
    assert engine._venue("BTC/USDT")["limits_available"] is False
