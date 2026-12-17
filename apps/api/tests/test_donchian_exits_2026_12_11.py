"""(#donchian-exits-2026-12-11) Фиксация прибыли и вход без подтверждения
закрытием: ячейки проверки и выходы книги (бумага и dry_run).

Числа выходов (цель 2R, половина на 1R, трейлинг 3 ATR) заданы до замера и
одни на все таймфреймы; тесты проверяют механику, а не их «выгодность»."""
from __future__ import annotations

import random

import pytest

from core.config import settings
from services import donchian_engine as de
from services import donchian_live as dl
from services import donchian_tf_test as tt
from services import htf_trend_test as H

H4 = de.TF_MS["4h"]
T0 = 1_700_000_000_000 // de.DAY_MS * de.DAY_MS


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


def _never(j, side):
    return False


# ── бэктест: механика выходов ───────────────────────────────────────────────

def test_cell_names_keep_the_old_verdicts_and_add_the_new_ones():
    assert de.cell_key("none") == "none" and de.cell_key("ema200") == "ema200"
    assert de.cell_key("none", "close", "tp2r") == "none+tp2r"
    assert de.cell_key("none", "intrabar", "channel") == "none+intrabar"
    assert de.cell_key("none", "intrabar", "half1r_be") == "none+intrabar+half1r_be"
    names = [c[0] for c in tt.cells_for("1h")]
    assert names[:3] == ["none", "ema200", "adx20"]
    assert len(names) == 3 + 2 * len(de.EXITS) - 1 and len(set(names)) == len(names)
    assert [c[0] for c in tt.cells_for("1d")][0] == "none"


def test_chandelier_without_reversal_is_the_trailing_exit_of_the_07_12_measurement():
    cs = _walk(500, 5)
    from services.vol_trend_test import atr

    a = atr(cs, tt.ATR_N)
    chan = H._channel_exit_fn("donchian", cs, 10)
    for i0, side in H.donchian_signals(cs, 20)[:40]:
        if not a[i0 - 1]:
            continue
        entry = float(cs[i0][1])
        ref = H.simulate(cs, i0, side, risk_pct=H.STOP_ATR * a[i0 - 1] / entry * 100, atr_abs=a[i0 - 1],
                         exit_kind="trail", channel_exit=chan, cost_pct=0.1, bar_days=1.0)
        mine = tt.simulate_x(cs, i0, side, entry=entry, stop_dist=H.STOP_ATR * a[i0 - 1], atr_abs=a[i0 - 1],
                             exit_kind="chandelier3", chan=_never, cost_pct=0.1, bar_days=1.0)
        assert (ref is None) == (mine is None)
        if ref:
            assert mine["exit_j"] == ref["exit_j"] and mine["r"] == pytest.approx(ref["r"], abs=1e-9)


def _bars(rows):
    return [[T0 + i * de.DAY_MS, *r, 1.0] for i, r in enumerate(rows)]


def test_take_profit_is_taken_whole_and_stop_wins_a_shared_bar(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)        # механика выхода без funding
    # вход 100, стоп 2 → цель 104; бар 1 касается цели
    cs = _bars([(100, 100.5, 99.5, 100), (101, 104.5, 100.5, 104), (104, 106, 103, 105)])
    r = tt.simulate_x(cs, 0, "long", entry=100.0, stop_dist=2.0, atr_abs=1.0, exit_kind="tp2r",
                      chan=_never, cost_pct=0.0, bar_days=1.0)
    assert r["exit_j"] == 1 and r["r"] == pytest.approx(2.0)
    # гэп выше цели — по открытию
    cs = _bars([(100, 100.5, 99.5, 100), (105, 106, 104.5, 105)])
    r = tt.simulate_x(cs, 0, "long", entry=100.0, stop_dist=2.0, atr_abs=1.0, exit_kind="tp2r",
                      chan=_never, cost_pct=0.0, bar_days=1.0)
    assert r["r"] == pytest.approx(2.5)
    # в одном баре и стоп, и цель — первым считается стоп
    cs = _bars([(100, 104.5, 97.0, 101)])
    r = tt.simulate_x(cs, 0, "long", entry=100.0, stop_dist=2.0, atr_abs=1.0, exit_kind="tp2r",
                      chan=_never, cost_pct=0.0, bar_days=1.0)
    assert r["r"] == pytest.approx(-1.0)


def test_half_at_one_r_then_breakeven_for_the_rest(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    cs = _bars([(100, 102.5, 99.5, 102), (102, 102.2, 99.0, 99.5), (99.5, 100, 98, 99)])
    r = tt.simulate_x(cs, 0, "long", entry=100.0, stop_dist=2.0, atr_abs=1.0, exit_kind="half1r_be",
                      chan=_never, cost_pct=0.0, bar_days=1.0)
    # половина +1R, остаток — безубыток со следующего бара (в баре 1 low 99 ≤ 100)
    assert r["exit_j"] == 1 and r["r"] == pytest.approx(0.5)
    # шорт зеркально: половина на 98, остаток ушёл по каналу на открытии
    cs = _bars([(100, 100.5, 97.5, 98), (98, 98.5, 96, 96.5), (96.5, 97, 95, 95.5)])
    exit_next = lambda j, side: j == 1  # noqa: E731
    r = tt.simulate_x(cs, 0, "short", entry=100.0, stop_dist=2.0, atr_abs=1.0, exit_kind="half1r_be",
                      chan=exit_next, cost_pct=0.0, bar_days=1.0)
    assert r["exit_j"] == 2 and r["r"] == pytest.approx(0.5 * 1.0 + 0.5 * (100 - 96.5) / 2.0)


def test_chandelier_reverses_on_the_opposite_breakout_like_the_book(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    # узкий диапазон: трейлинг 3 ATR далеко, цена уходит под 20-барный минимум
    rows = [(100, 101, 99, 100)] * 20 + [(100, 101.5, 99.5, 101.2), (101.2, 101.3, 98.6, 98.7),
                                         (98.7, 99.0, 98.4, 98.8), (98.8, 99.0, 98.5, 98.9)]
    cs = _bars(rows)
    sigs = H.donchian_signals(cs, 20)
    assert sigs == [(21, "long"), (22, "short")]
    trades = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], tf="1d", variant="none", cost=0.0,
                              exit_kind="chandelier3", with_control=False)
    long_ = [t for t in trades if t["side"] == "long"][0]
    assert long_["exit_j"] == 22, "закрытие ниже 20-барного минимума на баре 21 → выход по открытию 22"
    assert long_["r"] == pytest.approx((98.7 - 101.2) / (H.STOP_ATR * 2.0), rel=0.2)   # ATR ≈ 2


def test_intrabar_entry_bar_counts_a_doubtful_stop_as_hit(monkeypatch):
    monkeypatch.setattr(H, "FUNDING_PER_DAY_PCT", 0.0)
    # вход внутри бара на 101 (стоп 99), минимум того же бара 98.5 — мог быть до входа
    cs = _bars([(100, 101.5, 98.5, 101), (101, 103, 100.5, 102.5)])
    r = tt.simulate_x(cs, 0, "long", entry=101.0, stop_dist=2.0, atr_abs=1.0, exit_kind="channel",
                      chan=_never, cost_pct=0.0, bar_days=1.0)
    assert r["exit_j"] == 0 and r["r"] == pytest.approx(-1.0)


def test_intrabar_entry_fills_at_the_channel_and_skips_two_sided_bars():
    rows = [(100, 101, 99, 100)] * 20 + [(100, 102, 99.5, 101.5), (101.5, 103, 98, 100)]
    cs = _bars(rows)
    sig = tt.intrabar_signals(cs, 20)
    assert sig[0] == (20, "long", 101.0)                    # уровень канала, а не закрытие
    gap = _bars([(100, 101, 99, 100)] * 20 + [(102, 103, 101.5, 102.5), (102.5, 103, 102, 102.8)])
    assert tt.intrabar_signals(gap, 20)[0] == (20, "long", 102.0)     # открылись за каналом
    both = _bars([(100, 101, 99, 100)] * 20 + [(100, 102, 98, 100), (100, 100.5, 99.5, 100)])
    assert tt.intrabar_signals(both, 20) == []


def test_profit_exits_and_intrabar_run_through_the_cell_pipeline():
    cs = _walk(400, 9)
    for key, variant, entry, exit_kind in tt.cells_for("1d"):
        trades = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], tf="1d", variant=variant, cost=0.1,
                                  entry=entry, exit_kind=exit_kind)
        kinds = {t["kind"] for t in trades}
        assert trades and kinds == {"rule", "control"}, key


def test_compact_output_is_the_table_only():
    res = {"status": "done", "tf": "1h", "table": [{"cell": "none"}], "verdicts": {"base": {}}, "errors": {}}
    assert set(tt._compact(res)) == {"status", "tf", "table", "errors"}
    stored = {"status": "done", "tf": "4h", "stored": True,
              "validation": {"base": {"none": {"verdict": "reject", "checks": {"rule_halves": [0.1, 0.2]}}}}}
    assert tt._compact(stored)["table"][0]["cell"] == "none"


# ── книга: выходы на бумаге ─────────────────────────────────────────────────

class Market:
    def __init__(self, bars, price, stop_bars=None):
        self.bars, self.price, self.stop_bars = bars, price, stop_bars or {}

    def ohlcv_since(self, symbol, tf, since, limit):
        src = self.bars if tf == "4h" else self.stop_bars
        return [b for b in src.get(symbol, []) if b[0] >= since]

    def snapshot(self, symbol):
        return {"last": self.price[symbol]}


@pytest.fixture
def cfg(monkeypatch):
    de.DonchianEngine._inst = None
    de._BOOKS.clear()
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.0))
    for k, v in {"DONCHIAN_SYMBOLS": "A/USDT", "DONCHIAN_EXTRA_SYMBOLS": "", "DONCHIAN_TIMEFRAMES": "4h",
                 "DONCHIAN_START_EQUITY_USDT": 1000.0, "DONCHIAN_RISK_PCT": 1.0, "DONCHIAN_RISK_BY_TF": "", "DONCHIAN_FILTERS": "",
                 "DONCHIAN_STOP_CHECK_SEC": 0.0, "DONCHIAN_EXECUTION_MODE": "paper",
                 "DONCHIAN_MAX_LATE_ENTRY_HOURS": 6.0, "DONCHIAN_EXITS": ""}.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    yield monkeypatch
    de.DonchianEngine._inst = None
    de._BOOKS.clear()


def _book(exit_kind, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_EXITS", f"4h:{exit_kind}", raising=False)
    bars = [[T0 + i * H4, 100, 101, 99, 100, 1.0] for i in range(40)]
    bars[-1] = [bars[-1][0], 100, 106, 100, 105, 1]
    close = bars[-1][0] + H4
    mkt = Market({"A/USDT": bars}, {"A/USDT": 105.0})
    book = de.DonchianBook("4h", mkt)
    book.tick(close + 60_000)
    return book, mkt, close, book.positions["A/USDT"]


def test_take_profit_closes_the_whole_position_at_two_r(cfg):
    book, mkt, close, p = _book("tp2r", cfg)
    assert p["exit_kind"] == "tp2r" and p["tp"] == pytest.approx(p["entry"] + 2 * p["stop_dist"])
    mkt.stop_bars["A/USDT"] = [[close + 300_000, 105, p["tp"] + 0.5, 104.5, p["tp"], 1]]
    out = book.tick(close + 700_000)
    rec = out["closed"][0]
    assert rec["reason"] == "take_profit" and rec["r"] == pytest.approx(2.0, abs=1e-6)
    assert rec["exit_kind"] == "tp2r"


def test_half_is_fixed_at_one_r_and_the_rest_sits_at_breakeven(cfg):
    book, mkt, close, p = _book("half1r_be", cfg)
    risk = p["risk_usd"]
    mkt.stop_bars["A/USDT"] = [[close + 300_000, 105, p["p1"] + 0.2, 104.8, p["p1"], 1]]
    book.tick(close + 700_000)
    p = book.positions["A/USDT"]
    assert p["partial"] and p["stop"] == pytest.approx(p["entry"]) and p["risk_usd"] == risk
    assert book.realized == pytest.approx(0.5 * risk, rel=1e-6), "половина +1R уже в счёте"
    mkt.stop_bars["A/USDT"].append([close + 900_000, p["entry"] + 0.1, p["entry"] + 0.2, p["entry"] - 0.3,
                                    p["entry"], 1])
    out = book.tick(close + 1_500_000)
    rec = out["closed"][0]
    assert rec["reason"] == "stop_be" and rec["r"] == pytest.approx(0.5, abs=1e-6)
    assert rec["partial"]["share"] == 0.5


def test_chandelier_trails_ignores_the_channel_and_reverses_on_the_opposite_breakout(cfg):
    book, mkt, close, p = _book("chandelier3", cfg)
    first_stop = p["stop"]
    mkt.stop_bars["A/USDT"] = [[close + 300_000, 105, 112, 104.9, 111, 1]]
    book.tick(close + 700_000)
    p = book.positions["A/USDT"]
    assert p["stop"] > first_stop and p["stop"] == pytest.approx(112 - p["trail_dist"])
    # закрытие ниже 10-барного минимума — у канала это выход, у трейлинга нет
    nxt = [mkt.bars["A/USDT"][-1][0] + H4, 104, 104.5, 98.5, 99.5, 1]
    mkt.bars["A/USDT"] = mkt.bars["A/USDT"] + [nxt]
    mkt.price["A/USDT"] = 99.5
    mkt.stop_bars["A/USDT"] = []
    book.positions["A/USDT"]["stop"] = 90.0          # трейлинг ниже — позиция жива
    out = book.tick(nxt[0] + H4 + 60_000)
    assert not out["closed"] and "A/USDT" in book.positions
    # пробой вниз 20-барного канала — разворот
    nxt2 = [nxt[0] + H4, 99, 99.2, 90, 91, 1]
    mkt.bars["A/USDT"] = mkt.bars["A/USDT"] + [nxt2]
    mkt.price["A/USDT"] = 91.0
    out = book.tick(nxt2[0] + H4 + 60_000)
    assert out["closed"][0]["reason"] == "reverse"
    assert book.positions["A/USDT"]["side"] == "short"


def test_open_positions_keep_the_exit_they_were_opened_with(cfg):
    book, mkt, close, p = _book("tp2r", cfg)
    cfg.setattr(settings, "DONCHIAN_EXITS", "", raising=False)
    assert book.exit_kind == "channel" and book.positions["A/USDT"]["exit_kind"] == "tp2r"


# ── деньги: ячейка выхода и live ────────────────────────────────────────────

def test_money_needs_the_verdict_of_the_exit_the_book_trades(cfg, monkeypatch):
    monkeypatch.setattr(dl, "_kill_switch_on", lambda: False)
    book = de.DonchianBook("4h", Market({}, {}))
    book.validation = {"base": {"none": {"verdict": "accept", "rule": de.rule_params(), "symbols": ["A/USDT"]}}}
    # (#donchian-sides-money-2026-12-17) правило 07.12 — ещё и вердикт каждой стороны
    book.wfo = {"base": {"grid": de.WFO_GRID_ID, "refs": {"rule_0712": {
        "cell": "n20.channel.ema0.adx0.chop0", "long": {"verdict": {"verdict": "accept"}},
        "short": {"verdict": {"verdict": "accept"}}}}}}
    assert dl.validated_groups(book) == ["base"]
    monkeypatch.setattr(settings, "DONCHIAN_EXITS", "4h:tp2r", raising=False)
    assert dl.validated_groups(book) == [], "accept правила с каналом не открывает выход tp2r"
    book.validation["base"]["none+tp2r"] = {"verdict": "accept", "rule": de.rule_params(), "symbols": ["A/USDT"]}
    assert dl.validated_groups(book) == [], "вердикт без чисел выхода не про эту ячейку"
    book.validation["base"]["none+tp2r"]["rule"] = de.cell_rule("none+tp2r")
    assert dl.validated_groups(book) == [], "у ячейки tp2r нет замера по сторонам — выше бумаги не идёт"
    assert de.cell_rule("none+tp2r")["tp_r"] == de.TP_R and de.cell_rule("none+intrabar") == de.rule_params()
    assert any("tp2r в live пока не поддержан" in b for b in dl.live_blockers(book))


# ── M5: издержки в R (#donchian-exits-2026-12-11, запрос владельца про 5m) ──

def test_costcap_passes_only_when_costs_are_a_small_share_of_r():
    bars = [[T0 + i * de.BAR_5M, 100, 100.5, 99.5, 100, 1.0] for i in range(60)]
    ind = de.variant_indicators(bars, "costcap")
    a = ind["atr"][-1]
    risk_pct = 2.0 * a / 100 * 100
    i = len(bars) - 1
    assert de.variant_pass("costcap", ind, bars, i, "long", de.BAR_5M, cost_pct=risk_pct * 0.19)
    assert not de.variant_pass("costcap", ind, bars, i, "long", de.BAR_5M, cost_pct=risk_pct * 0.21)
    assert not de.variant_pass("costcap", ind, bars, i, "long", de.BAR_5M, cost_pct=None)
    assert "costcap" in de.VARIANTS_BY_TF["5m"] and "costcap" not in de.VARIANTS_BY_TF["1h"]


def test_costcap_cell_drops_the_expensive_breakouts():
    cs = _walk(3000, 4, step=de.BAR_5M)
    kw = dict(tf="5m", cost=0.13, with_control=False)
    base = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], variant="none", **kw)
    cheap = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], variant="costcap", **kw)
    assert len(cheap) <= len(base)
    nothing = tt.symbol_trades("X/USDT", cs, tt.PARAMS[0], tf="5m", cost=50.0, with_control=False,
                               variant="costcap")
    assert nothing == []


def test_compact_accumulator_gives_the_same_cell_result():
    cs = _walk(600, 12)
    acc_l = {p: [] for p in tt.PARAMS}
    acc_c = {p: tt._Acc() for p in tt.PARAMS}
    for p in tt.PARAMS:
        tr = tt.symbol_trades("X/USDT", cs, p, tf="1d", variant="none", cost=0.1)
        acc_l[p] += tr
        acc_c[p].add(tr)
    spans = {"X/USDT": H._span(cs)}
    assert tt.cell_result(acc_c, spans, "1d") == tt.cell_result(acc_l, spans, "1d")


def test_book_shows_how_much_of_r_the_costs_eat(cfg):
    cfg.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.5))
    book, mkt, close, p = _book("half1r_be", cfg)
    assert p["cost_r"] == pytest.approx(0.5 / p["stop_pct"], rel=1e-3)
    mkt.stop_bars["A/USDT"] = [[close + 300_000, 105, p["p1"] + 0.2, 104.8, p["p1"], 1],
                               [close + 600_000, p["entry"] + 0.1, p["entry"] + 0.2, p["entry"] - 0.3,
                                p["entry"], 1]]
    out = book.tick(close + 1_200_000)
    rec = out["closed"][0]
    full_cost = rec["notional"] * 0.5 / 100        # notional в записи — остаток после половины
    assert rec["cost_usdt"] == pytest.approx(2 * full_cost, rel=1e-6), "издержки обеих половин"
    costs = book.snapshot(with_prices=False)["costs"]
    assert costs["closed"] == 1
    assert costs["avg_gross_r"] == pytest.approx(costs["avg_r"] + costs["avg_cost_r"] + costs["avg_funding_r"])
    assert costs["avg_cost_r"] == pytest.approx(p["cost_r"], rel=1e-3)


def test_positions_opened_before_the_update_get_their_cost_on_the_next_bar(cfg):
    cfg.setattr(de.DonchianBook, "_cost_pct", staticmethod(lambda s: 0.3))
    book, mkt, close, p = _book("channel", cfg)
    p.pop("cost_r")
    assert book.snapshot(with_prices=False)["costs"]["open_median_cost_r"] is None
    nxt = [mkt.bars["A/USDT"][-1][0] + H4, 105, 105.5, 104.5, 105.2, 1]
    mkt.bars["A/USDT"] = mkt.bars["A/USDT"] + [nxt]
    mkt.price["A/USDT"] = 105.2
    book.tick(nxt[0] + H4 + 60_000)
    assert book.positions["A/USDT"]["cost_r"] == pytest.approx(0.3 / p["stop_pct"], rel=1e-3)
    assert book.snapshot(with_prices=False)["costs"]["open_median_cost_r"] == book.positions["A/USDT"]["cost_r"]
