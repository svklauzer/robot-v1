"""(#donchian-coins-2026-12-28) Ревизия монет Дончиана: статистика монеты
против случайного входа, категории по половинам и проверка исключения монет
вперёд (отбор только по фолдам до проверяемого) против случайного исключения.

Тесты проверяют процедуру, а не «выгодность» чисел; пороги ревизии заданы в
модуле до прогона и здесь не дублируются числами там, где проверяется логика."""
from __future__ import annotations

import math
import random

import pytest

from services import donchian_coins as C
from services import donchian_engine as de
from services import donchian_wfo as W

DAY = de.DAY_MS
RULE = W.REFS["rule_0712"]


def _walk(n, seed, step=DAY, start=None, vol=0.025):
    rnd = random.Random(seed)
    px, out, drift = 100.0, [], 0.0
    t0 = start if start is not None else 0
    for i in range(n):
        if i % 60 == 0:
            drift = rnd.gauss(0, 0.006)
        o = px
        c = max(1.0, o * math.exp(drift + rnd.gauss(0, vol)))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 3)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, vol / 3)))
        out.append([t0 + i * step, o, h, l, c, 1.0])
        px = c
    return out


def _trade(fold, r, ctrl=0.0, ts=0):
    return {"ts": ts, "fold": fold, "r": r, "ctrl": ctrl}


def test_categories_need_both_halves_and_enough_trades():
    plus = [_trade(f % 4, 1.0, 0.2, ts=i) for i, f in enumerate(range(12))]
    assert C.coin_stats(plus, 4)["category"] == "stable_plus"
    minus = [_trade(f % 4, -1.0, -0.2, ts=i) for i, f in enumerate(range(12))]
    assert C.coin_stats(minus, 4)["category"] == "stable_minus"
    # плюс только в первой половине — mixed
    mixed = [_trade(0, 2.0, 0.0)] * 6 + [_trade(3, -1.0, 0.0)] * 6
    assert C.coin_stats(mixed, 4)["category"] == "mixed"
    # плюс, но не лучше случайного входа — не stable_plus
    lucky = [_trade(1, 0.5, 0.9)] * 12
    assert C.coin_stats(lucky, 4)["category"] == "mixed"
    assert C.coin_stats(plus[: C.MIN_N - 1], 4)["category"] == "few"


def test_rule_a_uses_only_folds_before_the_tested_one():
    ts = [_trade(0, -1.0, 0.0)] * C.MIN_PRIOR + [_trade(2, 5.0, 0.0)]
    assert C.excluded_by("A", ts, 1) is True          # до фолда 1: убыточна, хуже контроля
    good_later = [_trade(1, -1.0, 0.0)] * C.MIN_PRIOR
    assert C.excluded_by("A", good_later, 1) is False   # фолд 1 ещё не известен в фолде 1
    assert C.excluded_by("A", [_trade(0, -1.0, 0.0)] * (C.MIN_PRIOR - 1), 1) is False
    assert C.excluded_by("B", [_trade(0, 1.0, 0.0)] * C.MIN_PRIOR, 1) is False
    assert C.excluded_by("B", [_trade(0, 1.0, 2.0)] * C.MIN_PRIOR, 1) is True   # хуже контроля


def test_forward_gain_counts_only_what_exclusion_would_have_removed():
    # BAD стабильно теряет, GOOD стабильно зарабатывает: правило A убирает BAD
    by = {"BAD": [_trade(f, -1.0, 0.0) for f in range(4) for _ in range(C.MIN_PRIOR)],
          "GOOD": [_trade(f, 1.0, 0.0) for f in range(4) for _ in range(C.MIN_PRIOR)]}
    res = C.forward_test(by, 4, "A", draws=200)
    assert res["gain_r"] == pytest.approx(3 * C.MIN_PRIOR)      # фолды 1–3, по MIN_PRIOR сделок −1R
    assert res["folds_positive"] == "3/3"
    assert all(f["excluded"] == ["BAD"] for f in res["per_fold"])
    assert res["p_random"] <= 0.6                                # наугад BAD берётся в половине случаев
    # знак монеты меняется между фолдами — исключение по прошлому вредит
    flip = {"X": [_trade(f, (-1.0 if f % 2 == 0 else 1.0), 0.0) for f in range(4) for _ in range(C.MIN_PRIOR)],
            "Y": [_trade(f, 0.0, 0.0) for f in range(4) for _ in range(C.MIN_PRIOR)]}
    res = C.forward_test(flip, 4, "A", draws=200)
    assert res["gain_r"] < 0 and res["justified"] is False


def test_justification_needs_most_folds_and_beating_random():
    by = {f"S{i}": [_trade(f, 0.1, 0.0) for f in range(4) for _ in range(C.MIN_PRIOR)] for i in range(5)}
    res = C.forward_test(by, 4, "A", draws=200)
    assert res["gain_r"] == 0 and res["justified"] is False     # нечего исключать — пользы нет


def test_run_on_synthetic_candles_returns_coins_sides_and_forward_tests():
    now = 1_700_000_000_000 // DAY * DAY
    n = int(W.DAYS["1d"])
    start = now - n * DAY
    data = {f"S{i:02d}/USDT": _walk(n, i, start=start) for i in range(6)}
    groups = {"base": sorted(data)[:4], "ext": sorted(data)[4:]}
    cells = {g: {sd: RULE for sd in C.SIDES} for g in groups}
    res = C.coins_evaluate(data, tf="1d", cost_fn=lambda s: 0.1, groups=groups, cells=cells, now_ms=now)
    assert len(res["bounds"]) == W.FOLDS + 1
    base = res["groups"]["base"]["sides"]["long"]
    assert base["cell"] == RULE and set(base["coins"]) == set(groups["base"])
    for c in base["coins"].values():
        assert c["category"] in {"stable_plus", "stable_minus", "mixed", "few"}
        assert len(c["folds"]) == W.FOLDS and sum(f["n"] for f in c["folds"]) == c["n"]
    assert set(base["forward"]) == {"A", "B"}
    rows = C.table(res)
    assert {r["symbol"] for r in rows} == set(data)


def test_controls_come_from_the_trade_fold():
    now = 1_700_000_000_000 // DAY * DAY
    n = int(W.DAYS["1d"])
    cs = _walk(n, 7, start=now - n * DAY)
    D = W.SymbolData("X/USDT", cs, "1d", 0.1)
    bounds = W.fold_bounds(now - n * DAY, now, W.FOLDS)
    trades = C.coin_trades(D, "1d", "long", RULE, bounds, 3)
    assert trades and all(0 <= t["fold"] < W.FOLDS for t in trades)
    for t in trades:
        lo = bounds[t["fold"]]
        hi = bounds[t["fold"] + 1] if t["fold"] + 1 < len(bounds) - 1 else 2 ** 62
        assert lo <= t["ts"] < hi


def test_book_trades_by_coin_are_descriptive_sums():
    hist = [{"symbol": "A/USDT", "r": -1.0, "pnl_usdt": -2.0, "mode": "live", "reason": "stop"},
            {"symbol": "A/USDT", "r": 3.0, "pnl_usdt": 6.0, "mode": "paper", "reason": "channel"},
            {"symbol": "B/USDT", "r": -0.5, "pnl_usdt": -1.0, "mode": "live", "reason": "channel"},
            {"symbol": "B/USDT", "r": None}]
    out = C.book_by_coin(hist)
    assert list(out) == ["B/USDT", "A/USDT"]                     # по сумме R, худшие сверху
    assert out["A/USDT"]["by_mode"]["live"] == {"n": 1, "sum_r": -1.0, "pnl_usdt": -2.0}
    assert out["A/USDT"]["reasons"] == {"stop": 1, "channel": 1}
    assert out["B/USDT"]["n"] == 1


def test_coin_audit_does_not_write_to_books():
    import inspect

    src = inspect.getsource(C)
    assert "record_wfo" not in src and "record_validation" not in src and "_save(" not in src


def test_a_rule_that_loses_in_total_is_not_justified_even_if_it_beats_random():
    """28.12: польза в 2 фолдах из 3 и лучше случайного исключения, но в сумме
    минус — исключать монеты незачем."""
    # A: положительная стратегия; X проигрывает в фолдах 0–2 и сильно выигрывает в фолде 3
    def coin(rs):
        return [_trade(f, r, 0.0) for f, r in enumerate(rs) for _ in range(C.MIN_PRIOR)]
    by = {"X": coin([-1.0, -0.5, -0.5, 5.0])}
    by.update({f"G{i}": coin([1.0, 1.0, 1.0, 1.0]) for i in range(6)})
    res = C.forward_test(by, 4, "A", draws=300)
    assert res["folds_positive"] == "2/3" and res["gain_r"] < 0
    assert res["justified"] is False
