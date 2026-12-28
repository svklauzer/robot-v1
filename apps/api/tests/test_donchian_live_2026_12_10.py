"""(#donchian-live-2026-12-10) Дончиан в live: конверт капитала, исполнение
со стопом на бирже, отдельное правило перехода, остановка.

Биржа — подделка: ордера, позиции и стопы живут в памяти. Числа правил
(риск, конверт, пороги остановки) задаются в тестах явно — тест проверяет
механику, а не калибровку."""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from core.config import settings
from services import capital_envelopes as env
from services import donchian_engine as de
from services import donchian_live as dl

D = de.DAY_MS
T0 = 1_700_000_000_000 // D * D
SYM = "A/USDT"
XSYM = "A/USDT:USDT"


class FakeMarket:
    def __init__(self, daily, price, m5=None):
        self.daily, self.price, self.m5 = daily, price, m5 or {}

    def ohlcv_since(self, symbol, tf, since, limit):
        if tf == "1d":
            return [b for b in self.daily.get(symbol, []) if b[0] >= since]
        return [b for b in self.m5.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


class Res:
    """Ответ place_market в форме OrderResult."""

    def __init__(self, *, ok=True, sent=True, filled=0.0, avg=None, error=None, status="closed",
                 oid="ex1", cid="rbtdchin1", fee=None):
        self.ok, self.sent, self.filled_qty, self.avg_price = ok, sent, filled, avg
        self.error, self.status, self.exchange_order_id, self.client_order_id = error, status, oid, cid
        self.raw = {"fee": {"cost": fee}} if fee is not None else {}


class FakeExec:
    def __init__(self):
        self.free = 1000.0
        self.contract = 0.01
        self.positions: dict = {}      # (xsym, side) → объём в монетах
        self.stops: dict = {}
        self.orders: list = []
        self.closed_orders: list = []
        self.stop_fail = 0
        self.exit_fail = 0
        self.dry_reject = None
        self.fill_price = None
        self.cancel_ok = True
        self.client = SimpleNamespace(price_to_precision=lambda s, p: round(float(p), 6),
                                      fetch_closed_orders=lambda s, limit=20: list(self.closed_orders))

    def is_live(self):
        return False

    def free_usdt(self, market_type=None):
        return self.free

    def quantize_base(self, xsym, qty, market_type):
        n = math.floor(round(qty / self.contract, 9))
        return n * self.contract, {"contracts": n, "contract_size": self.contract}

    def contracts_for(self, xsym, qty, market_type):
        return float(math.floor(round(qty / self.contract, 9)))

    def exchange_position_base(self, xsym, side, market_type, margin_mode=None):
        return self.positions.get((xsym, side), 0.0)

    def place_market(self, xsym, side, qty, *, market_type, reduce_only=False, leverage=None,
                     margin_mode=None, reference_price=None, purpose="", mode=None, equity=None):
        self.orders.append({"symbol": xsym, "side": side, "qty": qty, "reduce_only": reduce_only,
                            "leverage": leverage, "margin_mode": margin_mode, "purpose": purpose,
                            "mode": mode, "equity": equity})
        if mode == "dry_run":
            return Res(sent=False, filled=qty, avg=reference_price, status="dry_run",
                       error=f"would_reject:{self.dry_reject}" if self.dry_reject else None)
        if reduce_only and self.exit_fail > 0:
            self.exit_fail -= 1
            return Res(ok=False, sent=True, filled=0.0, error="exchange_down", status="rejected")
        px = self.fill_price or reference_price
        pos_side = ("long" if side == "sell" else "short") if reduce_only else ("long" if side == "buy" else "short")
        key = (xsym, pos_side)
        self.positions[key] = max(0.0, self.positions.get(key, 0.0) + (-qty if reduce_only else qty))
        return Res(filled=qty, avg=px, fee=round(qty * px * 0.0005, 8))

    def stop_order_params(self, position_side, margin_mode, *, hedged, market_type, purpose="slexch"):
        return ("sell" if position_side == "long" else "buy"), f"rbt{purpose}x", {"marginMode": margin_mode}

    def place_stop_order(self, xsym, position_side, contracts, trigger, *, market_type, margin_mode,
                         purpose="slexch"):
        if self.stop_fail > 0:
            self.stop_fail -= 1
            return {"ok": False, "error": "stop_rejected"}
        self.stop_seq = getattr(self, "stop_seq", 0) + 1
        oid = f"s{self.stop_seq}"
        self.stops[oid] = {"order_id": oid, "symbol": xsym, "trigger": trigger, "contracts": contracts,
                           "purpose": purpose, "side": position_side}
        return {"ok": True, "order_id": oid, "client_order_id": f"rbt{purpose}{oid}"}

    def open_stop_orders(self, xsym, market_type):
        return [s for s in self.stops.values() if s["symbol"] == xsym]

    def cancel_stop_order(self, xsym, order_id, market_type):
        if not self.cancel_ok:
            return False
        self.stops.pop(order_id, None)
        return True


def _bars(n=40, px=100.0):
    bars = [[T0 + i * D, px, px * 1.01, px * 0.99, px, 1.0] for i in range(n)]
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]          # пробой вверх на последнем дне
    return bars


@pytest.fixture
def ex(monkeypatch):
    fake = FakeExec()
    monkeypatch.setattr(dl, "_executor", lambda: fake)
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: False)
    return fake


@pytest.fixture
def cfg(monkeypatch):
    de.DonchianEngine._inst = None
    de._BOOKS.clear()
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.1))
    values = {
        "DONCHIAN_SYMBOLS": SYM, "DONCHIAN_EXTRA_SYMBOLS": "B/USDT", "DONCHIAN_TIMEFRAMES": "1d",
        "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_RISK_BY_TF": "", "DONCHIAN_LIVE_MAX_RISK_PCT": 1.0,
        "DONCHIAN_STOP_CHECK_SEC": 0.0, "DONCHIAN_MAX_LEVERAGE": 10.0, "LIVE_MAX_LEVERAGE": 10.0,
        "DONCHIAN_ENVELOPE_PCT": 25.0, "DONCHIAN_EXECUTION_MODE": "live", "DONCHIAN_LIVE_ENABLED": True,
        "DONCHIAN_LIVE_TIMEFRAMES": "1d", "DONCHIAN_MARGIN_MODE": "isolated", "DONCHIAN_LIQ_BUFFER_STOPS": 1.5,
        "DONCHIAN_LIQ_MMR_PCT": 2.0, "DONCHIAN_LIVE_MIN_DRY_RUN_ENTRIES": 3,
        "DONCHIAN_LIVE_MAX_ORDER_FAILURES": 3, "DONCHIAN_LIVE_GAP_MIN_TRADES": 10,
        "DONCHIAN_LIVE_MAX_EXECUTION_GAP_R": 0.10, "DONCHIAN_LIVE_MAX_DRAWDOWN_PCT": 55.0,
        "DONCHIAN_FILTERS": "", "ENABLE_FUTURES": True, "ACTIVE_EXCHANGE": "okx",
    }
    for k, v in values.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield values
    de.DonchianEngine._inst = None
    de._BOOKS.clear()


def _sides(book, long="accept", short="accept", group="base"):
    """Вердикты сторон правила 07.12 у опорной клетки подбора
    (#donchian-sides-money-2026-12-17): без них сторона на правиле 07.12 выше
    бумаги не идёт."""
    book.wfo = dict(book.wfo or {})
    book.wfo[group] = {"grid": de.WFO_GRID_ID,
                       "refs": {"rule_0712": {"cell": "n20.channel.ema0.adx0.chop0",
                                              "long": {"verdict": {"verdict": long}},
                                              "short": {"verdict": {"verdict": short}}}}}
    return book


def _ready(book, evidence=3):
    """Ячейка base прошла проверку на SYM (обе стороны и каждая отдельно),
    dry_run дал чистые входы."""
    book.validation = {"base": {"none": {"verdict": "accept", "rule": de.rule_params(), "symbols": [SYM]}}}
    _sides(book)
    book.live_state["dry_run"] = [{"kind": "entry", "would_reject": None, "sizing_source": "exchange"}
                                  for _ in range(evidence)]
    return book


def _open_live(ex, cfg):
    bars = _bars()
    mkt = FakeMarket({SYM: bars}, {SYM: 105.0})
    book = _ready(de.DonchianEngine(mkt))
    now = bars[-1][0] + D + 3_600_000
    out = book.tick(now)
    return book, mkt, now, out


# ── режим и правило перехода ────────────────────────────────────────────────

def test_paper_by_default_and_money_only_for_validated_cells(cfg, ex, monkeypatch):
    book = de.DonchianEngine(FakeMarket({}, {}))
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "paper")
    assert dl.entry_mode(book, SYM) == "paper"
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run")
    assert dl.entry_mode(book, SYM) == "paper", "без вердикта accept ячейка не идёт выше бумаги"
    _ready(book)
    assert dl.entry_mode(book, SYM) == "dry_run"
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "live")
    assert dl.entry_mode(book, SYM) == "live"
    assert dl.entry_mode(book, "B/USDT") == "paper", "ext без accept — только бумага"
    monkeypatch.setattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "4h")
    assert dl.entry_mode(book, SYM) == "paper"


def test_symbol_that_was_not_in_the_measurement_stays_on_paper(cfg, ex, monkeypatch):
    """(#tf-test-young-coins-2026-12-10) Вердикт группы измерен на конкретных
    символах. Монета без истории в замере — перевес на ней не мерили."""
    monkeypatch.setattr(settings, "DONCHIAN_SYMBOLS", f"{SYM},NEW/USDT")
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    assert dl.entry_mode(book, SYM) == "live"
    assert dl.entry_mode(book, "NEW/USDT") == "paper"


def test_verdict_without_the_symbol_list_does_not_open_money(cfg, ex):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    book.validation["base"]["none"].pop("symbols")
    assert dl.validated_groups(book) == [] and dl.entry_mode(book, SYM) == "paper"
    assert any("refresh=true" in b for b in dl.live_blockers(book))


def test_verdict_for_other_rule_parameters_does_not_count(cfg, ex, monkeypatch):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    monkeypatch.setattr(settings, "DONCHIAN_ENTRY_N", 55, raising=False)
    assert dl.validated_groups(book) == []
    assert dl.entry_mode(book, SYM) == "paper"


@pytest.mark.parametrize("change, expect", [
    ({"DONCHIAN_LIVE_ENABLED": False}, "DONCHIAN_LIVE_ENABLED"),
    ({"DONCHIAN_RISK_PCT": 2.0}, "риск 2%"),
    ({"DONCHIAN_MAX_LEVERAGE": 20.0}, "DONCHIAN_MAX_LEVERAGE"),
    ({"DONCHIAN_ENVELOPE_PCT": 0.0}, "конверт"),
    ({"ENABLE_FUTURES": False}, "ENABLE_FUTURES"),
    ({"ACTIVE_EXCHANGE": "htx"}, "OKX"),
])
def test_each_rule_of_the_transition_blocks_live(cfg, ex, monkeypatch, change, expect):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    assert dl.live_blockers(book) == []
    for k, v in change.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    blockers = dl.live_blockers(book)
    assert any(expect in b for b in blockers), blockers
    assert dl.entry_mode(book, SYM) == "dry_run"


def test_capital_envelopes_block_donchian_live_when_its_share_does_not_fit(cfg, ex, monkeypatch):
    """(#money-envelopes-2026-12-28) Доля Дончиана не помещается в 100% рядом с
    контурами, которые уже держат деньги: блокер live, новые входы — dry_run."""
    from services import capital_envelopes as env

    monkeypatch.setattr(dl, "_MONEY_CACHE", {})
    monkeypatch.setattr(env, "money_block", lambda contour, db=None: None)
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    assert dl.live_blockers(book) == []
    monkeypatch.setattr(dl, "_MONEY_CACHE", {})
    monkeypatch.setattr(env, "money_block", lambda contour, db=None: (
        "Дончиан: доля 100% не помещается в 100% капитала" if contour == env.DONCHIAN else None))
    assert any("не помещается" in b for b in dl.live_blockers(book))
    assert dl.entry_mode(book, SYM) == "dry_run"


def test_dry_run_evidence_kill_switch_and_halt_block_live(cfg, ex, monkeypatch):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})), evidence=2)
    assert any("dry_run: чистых входов 2/3" in b for b in dl.live_blockers(book))
    _ready(book)
    book.live_state["dry_run"].append({"kind": "entry", "would_reject": "below_min_contract",
                                       "sizing_source": "exchange"})
    assert any("последний отклонён" in b for b in dl.live_blockers(book))
    _ready(book)
    book.live_state["dry_run"][0]["sizing_source"] = "book"
    assert any("2/3" in b for b in dl.live_blockers(book)), "размер не с биржи — не доказательство"
    _ready(book)
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: True)
    assert any("kill switch" in b for b in dl.live_blockers(book))
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: None)
    assert any("не прочитан" in b for b in dl.live_blockers(book))
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: False)
    dl.halt(book, "order_failures", "тест")
    assert any("остановлено" in b for b in dl.live_blockers(book))


def test_stop_safe_leverage_keeps_liquidation_beyond_the_stop(cfg):
    k, mmr = settings.DONCHIAN_LIQ_BUFFER_STOPS, settings.DONCHIAN_LIQ_MMR_PCT / 100
    for stop_pct in (1.0, 3.0, 6.0, 10.0, 15.0, 25.0):
        lev = dl.stop_safe_leverage(stop_pct)
        assert 1 <= lev <= 10
        assert 1.0 / lev >= k * stop_pct / 100 + mmr - 1e-12, (stop_pct, lev)
    # 10× при стопе 10%: ликвидация (~9.5%) раньше стопа — такое плечо запрещено
    assert dl.stop_safe_leverage(10.0) < 10
    assert dl.stop_safe_leverage(1.0) == 10


# ── исполнение ──────────────────────────────────────────────────────────────

def test_live_entry_sizes_from_envelope_and_puts_the_book_stop_on_the_exchange(cfg, ex):
    book, _mkt, _now, out = _open_live(ex, cfg)
    p = book.positions[SYM]
    assert out["opened"] and p["mode"] == "live"
    # капитал робота 1000 (свободные USDT) → конверт 25% → одна live-книга
    book_capital = 1000.0 * 0.25
    stop_frac = p["stop_dist"] / p["ref_entry"]
    planned_qty = book_capital * 0.01 / stop_frac / p["ref_entry"]
    assert p["qty"] <= planned_qty + 1e-9 and p["qty"] > planned_qty - ex.contract - 1e-9
    entry_order = [o for o in ex.orders if o["purpose"] == dl.PURPOSE_ENTRY][0]
    assert entry_order["mode"] == "live" and entry_order["margin_mode"] == "isolated"
    assert entry_order["leverage"] == dl.stop_safe_leverage(p["stop_pct"]) == p["lev"]
    assert entry_order["equity"] == pytest.approx(1000.0)
    stop = ex.stops[p["stop_order_id"]]
    assert stop["purpose"] == dl.PURPOSE_STOP
    assert stop["trigger"] == pytest.approx(p["stop"], rel=1e-6)    # стоп книги, без буфера
    assert stop["contracts"] == pytest.approx(p["qty"] / ex.contract)
    assert p["margin"] == pytest.approx(p["notional"] / p["lev"])
    assert any(a["title"].endswith("вход") for a in out["alerts"])


def test_stop_order_failure_after_retry_closes_the_position_and_halts(cfg, ex):
    ex.stop_fail = 2
    book, _mkt, _now, out = _open_live(ex, cfg)
    assert SYM not in book.positions
    assert book.live_state["halt"]["reason"] == "stop_order_failed"
    rec = book.history[-1]
    assert rec["reason"] == "stop_order_failed" and rec["mode"] == "live"
    assert ex.positions[(XSYM, "long")] == pytest.approx(0.0)
    assert any(o["reduce_only"] for o in ex.orders)


def test_exchange_stop_fill_is_booked_by_reconciliation(cfg, ex):
    book, mkt, now, _ = _open_live(ex, cfg)
    p = dict(book.positions[SYM])
    # биржа исполнила стоп: позиции нет, в закрытых ордерах — исполнение алгоордера
    ex.positions[(XSYM, "long")] = 0.0
    fill = p["stop"] - 0.05
    ex.closed_orders = [{"id": "m9", "average": fill, "info": {"algoId": p["stop_order_id"]}}]
    ex.stops.pop(p["stop_order_id"])
    out = book.tick(now + 600_000)
    rec = out["closed"][0]
    assert rec["reason"] == "stop" and rec["exit"] == pytest.approx(fill)
    assert rec["exit_source"] == "exchange_stop_fill"
    assert rec["r_model"] is not None and rec["r"] < rec["r_model"], "проскальзывание стопа — разрыв против live"
    assert book.live_state["gaps"] and SYM not in book.positions
    assert book.live_state["ledgers"]["live"]["closed"] == 1


def test_channel_exit_sells_reduce_only_and_removes_the_exchange_stop(cfg, ex):
    book, mkt, now, _ = _open_live(ex, cfg)
    stop_id = book.positions[SYM]["stop_order_id"]
    nxt = [mkt.daily[SYM][-1][0] + D, 105, 105, 90, 91, 1]     # закрытие под 10-дневным минимумом
    mkt.daily[SYM] = mkt.daily[SYM] + [nxt]
    mkt.price[SYM] = 91.0
    out = book.tick(nxt[0] + D + 3_600_000)
    assert out["closed"][0]["reason"] == "channel_exit"
    exit_order = [o for o in ex.orders if o["purpose"] == dl.PURPOSE_EXIT][0]
    assert exit_order["reduce_only"] is True and exit_order["mode"] == "live"
    assert stop_id not in ex.stops


def test_failed_exit_keeps_the_position_retries_and_halts_after_repeats(cfg, ex):
    book, mkt, now, _ = _open_live(ex, cfg)
    ex.exit_fail = 5
    nxt = [mkt.daily[SYM][-1][0] + D, 105, 105, 90, 91, 1]
    mkt.daily[SYM] = mkt.daily[SYM] + [nxt]
    mkt.price[SYM] = 91.0
    t = nxt[0] + D + 3_600_000
    out = book.tick(t)
    assert not out["closed"] and book.positions[SYM]["pending_exit"]["reason"] == "channel_exit"
    book.tick(t + 60_000)
    book.tick(t + 120_000)
    assert book.live_state["halt"]["reason"] == "order_failures"
    ex.exit_fail = 0
    out = book.tick(t + 180_000)
    assert out["closed"] and out["closed"][0]["reason"] == "channel_exit"


def test_entry_that_cannot_go_live_stays_on_paper(cfg, ex):
    ex.positions[(XSYM, "short")] = 3.0          # ручная позиция владельца в том же режиме маржи
    book, _mkt, _now, out = _open_live(ex, cfg)
    assert book.positions[SYM]["mode"] == "paper"
    assert any(s["reason"] == "exchange_position_exists" for s in book.skipped)
    assert not [o for o in ex.orders if o["mode"] == "live"]


def test_envelope_full_falls_back_to_paper(cfg, ex, monkeypatch):
    bars = _bars()
    book = _ready(de.DonchianEngine(FakeMarket({SYM: bars}, {SYM: 105.0})))
    other = de.get_book("4h")
    # маржа 400 при капитале робота 1000 + 400: конверт 25% = 350 — уже полон
    other.positions["Z/USDT"] = {"symbol": "Z/USDT", "side": "long", "entry": 1.0, "stop": 0.9,
                                "notional": 4000.0, "qty": 4000.0, "lev": 10, "mode": "live", "risk_usd": 1.0}
    book.tick(bars[-1][0] + D + 3_600_000)
    assert book.positions[SYM]["mode"] == "paper"
    assert any(s["reason"] == "envelope_full" for s in book.skipped)


def test_dry_run_builds_the_live_order_and_records_evidence(cfg, ex, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run")
    book, mkt, now, out = _open_live(ex, cfg)
    p = book.positions[SYM]
    assert p["mode"] == "dry_run" and not ex.stops and not ex.positions
    ev = book.live_state["dry_run"][-1]
    assert ev["kind"] == "entry" and ev["would_reject"] is None and ev["sizing_source"] == "exchange"
    assert [o["mode"] for o in ex.orders] == ["dry_run"]
    # выход dry_run — в свой счёт, бумажный капитал не трогается
    nxt = [mkt.daily[SYM][-1][0] + D, 105, 105, 90, 91, 1]
    mkt.daily[SYM] = mkt.daily[SYM] + [nxt]
    mkt.price[SYM] = 91.0
    book.tick(nxt[0] + D + 3_600_000)
    assert book.live_state["ledgers"]["dry_run"]["closed"] == 1
    assert book.realized == 0.0


def test_dry_run_rejection_is_evidence_and_the_trade_stays_on_paper(cfg, ex, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run")
    ex.dry_reject = "amount_below_min_contract"
    book, _mkt, _now, _ = _open_live(ex, cfg)
    assert book.positions[SYM]["mode"] == "paper"
    assert book.live_state["dry_run"][-1]["would_reject"] == "amount_below_min_contract"


def test_unreadable_balance_means_no_live_sizing(cfg, ex):
    ex.free = None
    book, _mkt, _now, _ = _open_live(ex, cfg)
    assert book.positions[SYM]["mode"] == "paper"
    assert any(s["reason"] == "capital_unavailable" and s["mode"] == "live" for s in book.skipped)


# ── остановка ───────────────────────────────────────────────────────────────

def test_execution_gap_and_drawdown_halt_new_live_entries(cfg, ex):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    book.live_state["gaps"] = [-0.2] * 10
    dl.after_tick(book, {})
    assert book.live_state["halt"]["reason"] == "execution_gap"
    assert dl.entry_mode(book, SYM) == "dry_run"
    dl.clear_halt(book)
    assert book.live_state["gaps"] == [] and dl.entry_mode(book, SYM) == "live"

    book.live_state["start_capital"] = 100.0
    book.live_state["peak"] = 100.0
    book.live_state["ledgers"]["live"]["realized"] = -60.0
    dl.after_tick(book, {})
    assert book.live_state["halt"]["reason"] == "drawdown"
    dl.clear_halt(book)
    dl.after_tick(book, {})
    assert book.live_state["halt"] is None, "после снятия просадка считается от текущей точки"


def test_mode_change_is_reported_to_the_owner(cfg, ex, monkeypatch):
    book = _ready(de.DonchianEngine(FakeMarket({}, {})))
    dl.after_tick(book, {})
    assert book.live_state["last_mode"] == "live" and not book._alerts
    monkeypatch.setattr(settings, "DONCHIAN_LIVE_ENABLED", False)
    dl.after_tick(book, {})
    assert book.live_state["last_mode"] == "dry_run"
    assert book._alerts and "live → dry_run" in book._alerts[-1]["body"]


# ── капитал ─────────────────────────────────────────────────────────────────

def test_envelope_share_is_reserved_only_for_live(cfg, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_FUNDING_ARB", False, raising=False)
    monkeypatch.setattr(settings, "GRID_ENABLED", False, raising=False)
    monkeypatch.setattr(env, "_arb_holds", lambda db: False)
    monkeypatch.setattr(env, "_grid_holds", lambda: False)
    monkeypatch.setattr(env, "_donchian_holds", lambda: False)
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "dry_run")
    shares = env.effective_shares(db=None)
    assert shares[env.DONCHIAN] == 0.0
    assert shares[env.DIRECTIONAL] == pytest.approx(sum(env.configured_shares().values()))
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "live")
    shares = env.effective_shares(db=None)
    assert shares[env.DONCHIAN] == pytest.approx(settings.DONCHIAN_ENVELOPE_PCT)
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "paper")
    monkeypatch.setattr(env, "_donchian_holds", lambda: True)
    shares = env.effective_shares(db=None)
    assert shares[env.DONCHIAN] == pytest.approx(settings.DONCHIAN_ENVELOPE_PCT)
    assert "live-позиции открыты" in shares["_detail"][env.DONCHIAN]


def test_used_margin_counts_only_live_isolated_positions(cfg):
    book = de.DonchianEngine(FakeMarket({}, {}))
    for tf in de.TIMEFRAMES:
        de.get_book(tf)
    book.positions = {
        "X/USDT": {"symbol": "X/USDT", "side": "long", "entry": 1.0, "notional": 300.0, "lev": 5, "mode": "live"},
        "Y/USDT": {"symbol": "Y/USDT", "side": "long", "entry": 1.0, "notional": 900.0, "lev": 10, "mode": "dry_run"},
        "W/USDT": {"symbol": "W/USDT", "side": "short", "entry": 1.0, "notional": 500.0, "mode": "paper"},
    }
    assert env.used_usdt(env.DONCHIAN) == pytest.approx(60.0)
    assert dl.holds_live_positions() is True


def test_robot_capital_counts_own_isolated_margin_and_result(cfg, ex):
    book = de.DonchianEngine(FakeMarket({}, {}))
    book.positions = {"X/USDT": {"symbol": "X/USDT", "side": "long", "entry": 10.0, "qty": 20.0,
                                 "notional": 200.0, "lev": 4, "mode": "live"}}
    total, info = dl.robot_capital({"X/USDT": 11.0})
    assert info["free_usdt"] == 1000.0 and info["donchian_margin"] == 50.0 and info["donchian_upnl"] == 20.0
    assert total == pytest.approx(1070.0)
    env_usdt, _ = dl.envelope_capital({"X/USDT": 11.0})
    assert env_usdt == pytest.approx(1070.0 * 0.25)


# ── исполнитель и сверка ────────────────────────────────────────────────────

def test_executor_mode_override_is_explicit_and_typo_safe(monkeypatch):
    from services.live_executor import LiveExecutor

    ex = LiveExecutor.__new__(LiveExecutor)
    monkeypatch.setattr(settings, "LIVE_EXECUTION_MODE", "dry_run", raising=False)
    monkeypatch.setattr(settings, "ENABLE_LIVE_ORDERS", False, raising=False)
    assert ex._resolve_mode(None) == "dry_run"
    assert ex._resolve_mode("live") == "live"
    assert ex._resolve_mode("lvie") == "dry_run"
    ex.client = SimpleNamespace(make_client_order_id=lambda purpose: f"rbt{purpose}0001")
    _side, cid, _params = ex.stop_order_params("long", "isolated", hedged=None, market_type="swap",
                                               purpose=dl.PURPOSE_STOP)
    assert cid.startswith("rbtdchsl")


def test_reconciliation_treats_donchian_positions_and_stops_as_the_robots(monkeypatch):
    from services import exchange_reconciliation as recon
    from services.exchange_reconciliation import ExchangeReconciliationService
    from services.live_executor import LiveExecutor

    btc = "BTC/USDT:USDT"

    class _Exchange:
        def contract_size(self, _s):
            return 0.01

        def fetch_positions(self):
            return [{"symbol": btc, "side": "long", "contracts": 5, "contractSize": 0.01, "marginMode": "isolated"}]

        def fetch_open_orders(self, symbol=None):
            return []

        def fetch_open_stop_orders(self, symbol):
            if symbol == btc:
                return [{"id": "s1", "clientOrderId": "rbtdchsl0001", "side": "sell",
                         "stopLossPrice": 60000, "amount": 5}]
            return []

    class _DB:
        def query(self, *_a, **_k):
            return self

        def filter(self, *_a, **_k):
            return self

        def all(self):
            return []

    monkeypatch.setattr(settings, "ACTIVE_EXCHANGE", "okx")
    monkeypatch.setattr(settings, "OKX_SYMBOLS", "BTC/USDT")
    monkeypatch.setattr(settings, "TREND_MARGIN_MODE", "isolated")
    monkeypatch.setattr(LiveExecutor, "effective_mode", classmethod(lambda cls: "live"))
    monkeypatch.setattr(dl, "exchange_footprint", lambda: [
        {"symbol": btc, "side": "long", "margin_mode": "isolated", "qty": 0.05, "stop_id": "s1",
         "tag": "donchian:1d:BTC/USDT"}])
    executor = LiveExecutor.__new__(LiveExecutor)
    executor.client = _Exchange()
    recon._LAST = None
    result = ExchangeReconciliationService(executor=executor).reconcile(_DB(), bot_id=1)
    assert result["mismatches"] == [], result["mismatches"]
    assert not [w for w in result["warnings"] if w["type"] in ("untracked_position_in_robot_margin_mode",
                                                               "stray_robot_stop", "exchange_above_book")]
