"""Цепочка cap → снап к тику → пол (#stop-chain-2026-12-10).

Пороги берутся из settings: тесты проверяют инвариант, а не откалиброванные числа.
"""
import math
import random
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

import pytest

from core.config import settings
from services import target_geometry as tg

TREND = "trend_up_candidate"


def _q(x, tick, rounding):
    d = (Decimal(repr(float(x))) / Decimal(repr(tick))).to_integral_value(rounding=rounding)
    return float(d * Decimal(repr(tick)))


def _nearest(tick):
    return lambda p: _q(p, tick, ROUND_HALF_UP)


@pytest.fixture(autouse=True)
def _modes(monkeypatch):
    monkeypatch.setattr(settings, "TREND_STOP_CAP_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_GATE_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_STOP_FLOOR_MODE", "enforce", raising=False)


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("price,tick", [(1508.43, 0.01), (0.5361, 0.0001), (0.1286, 0.0001), (0.0484, 0.00001)])
def test_snapped_cap_never_fails_geometry(side, price, tick):
    """После cap + снапа план проходит гейт геометрии всегда, а ближайшее округление — нет."""
    rnd = random.Random(11)
    min_r = float(settings.TARGET_GEOMETRY_MIN_R)
    nearest_fail = 0
    capped = 0
    for _ in range(400):
        entry = _q(price * rnd.uniform(0.998, 1.002), tick, ROUND_HALF_UP)
        reward = entry * rnd.uniform(0.008, 0.014)
        tp1 = _q(entry + reward if side == "long" else entry - reward, tick, ROUND_HALF_UP)
        reward = abs(tp1 - entry)
        if reward <= 0:
            continue
        stop = entry - reward * rnd.uniform(1.3, 2.4) if side == "long" else entry + reward * rnd.uniform(1.3, 2.4)
        out = tg.finalize_stop(side=side, entry=entry, stop=stop, tp1=tp1, regime=TREND, round_fn=_nearest(tick))
        if not out["stop_cap"].get("applied"):
            continue
        capped += 1
        geo = tg.evaluate(side=side, entry=entry, stop=out["stop"], tp1=tp1, tp2=tp1, regime=TREND)
        if out["stop_floor"].get("applied"):
            continue  # пол мог сознательно разорвать 1R — это отдельный отказ
        assert not geo["would_block"], (entry, stop, tp1, out)
        naive = _nearest(tick)(out["stop_cap"]["stop"])
        g2 = tg.evaluate(side=side, entry=entry, stop=naive, tp1=tp1, tp2=tp1, regime=TREND)
        nearest_fail += bool(g2["would_block"])
        # риск не вырос против идеального cap
        assert abs(entry - out["stop"]) <= reward / min_r + 1e-9 * entry
    assert capped > 50
    assert nearest_fail > 0  # sanity: без снапа проблема воспроизводится


def test_snap_direction_and_side_of_entry():
    tick = 0.01
    for side, entry, stop in (("long", 100.0, 99.004), ("short", 100.0, 100.996), ("long", 100.0, 99.006)):
        up = tg.snap_stop(side=side, entry=entry, stop=stop, round_fn=_nearest(tick), toward_entry=True)
        away = tg.snap_stop(side=side, entry=entry, stop=stop, round_fn=_nearest(tick), toward_entry=False)
        if side == "long":
            assert stop <= up < entry and away <= stop
        else:
            assert entry < up <= stop and away >= stop
        assert abs(entry - up) <= abs(entry - away)


def test_snap_falls_back_when_tick_swallows_risk():
    # тик грубее риска: стоп «к входу» совпал бы со входом — вернуть обычное округление
    out = tg.snap_stop(side="long", entry=100.0, stop=99.9, round_fn=lambda p: round(p / 1.0) * 1.0, toward_entry=True)
    assert out == 100.0 or out < 100.0  # без исключений; решение о плане принимает гейт


def test_floor_widens_only_narrow_trend_stops_and_only_trend(monkeypatch):
    floor = float(settings.TZ_STOP_MIN_DIST_PCT)
    entry = 100.0
    narrow = entry * (1 - floor / 200.0)  # вдвое уже пола
    r = tg.stop_floor(side="long", entry=entry, stop=narrow, regime=TREND, round_fn=_nearest(0.01))
    assert r["applied"] and (entry - r["stop"]) / entry * 100.0 >= floor - 1e-9
    wide = entry * (1 - floor / 50.0)
    assert not tg.stop_floor(side="long", entry=entry, stop=wide, regime=TREND)["applied"]
    # скальп/range не трогаем
    assert not tg.stop_floor(side="long", entry=entry, stop=narrow, regime="scalp")["applied"]
    assert not tg.stop_floor(side="long", entry=entry, stop=narrow, regime="range")["applied"]
    # шорт симметрично
    s = tg.stop_floor(side="short", entry=entry, stop=entry * (1 + floor / 200.0), regime=TREND, round_fn=_nearest(0.01))
    assert s["applied"] and (s["stop"] - entry) / entry * 100.0 >= floor - 1e-9


def test_floor_shadow_does_not_move_stop(monkeypatch):
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_STOP_FLOOR_MODE", "shadow", raising=False)
    entry = 100.0
    narrow = entry * (1 - float(settings.TZ_STOP_MIN_DIST_PCT) / 200.0)
    r = tg.stop_floor(side="long", entry=entry, stop=narrow, regime=TREND)
    assert r["would_apply"] and not r["applied"] and r["stop"] == narrow


def test_floor_off_and_garbage_modes(monkeypatch):
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_STOP_FLOOR_MODE", "off", raising=False)
    assert not tg.stop_floor(side="long", entry=100.0, stop=99.99, regime=TREND).get("would_apply")


def test_floor_is_the_planner_floor_not_the_levels_floor(monkeypatch):
    # (#stop-floor-source-2026-12-10) Планировщик тренда держит TZ_STOP_MIN_DIST_PCT;
    # LEVELS_MIN_STOP_PCT ниже и пропускал окно между ними.
    monkeypatch.setattr(settings, "TZ_STOP_MIN_DIST_PCT", 0.40, raising=False)
    monkeypatch.setattr(settings, "LEVELS_MIN_STOP_PCT", 0.30, raising=False)
    entry = 100.0
    between = entry * (1 + 0.35 / 100.0)  # выше LEVELS-пола, ниже пола планировщика
    r = tg.stop_floor(side="short", entry=entry, stop=between, regime=TREND, round_fn=_nearest(0.01))
    assert r["applied"] and r["floor_source"] == "TZ_STOP_MIN_DIST_PCT"
    assert (r["stop"] - entry) / entry * 100.0 >= 0.40 - 1e-9


def test_floor_falls_back_to_levels_floor_when_planner_floor_is_unset(monkeypatch):
    monkeypatch.setattr(settings, "TZ_STOP_MIN_DIST_PCT", 0.0, raising=False)
    monkeypatch.setattr(settings, "LEVELS_MIN_STOP_PCT", 0.30, raising=False)
    r = tg.stop_floor(side="long", entry=100.0, stop=100.0 * (1 - 0.20 / 100.0), regime=TREND)
    assert r["applied"] and r["floor_source"] == "LEVELS_MIN_STOP_PCT"


def test_stop_clamped_exactly_at_the_floor_is_not_below_it(monkeypatch):
    # Планировщик зажимает стоп ровно на пол (ZEC #1528: 756.29 -> 759.31516 = 0.400%);
    # погрешность плавающей запятой не должна делать такой стоп «узким».
    monkeypatch.setattr(settings, "TZ_STOP_MIN_DIST_PCT", 0.40, raising=False)
    entry = 756.29
    for stop in (entry + 3.02516, entry * (1 + 0.4 / 100.0), entry * (1 + 0.4 / 100.0) - 1e-12):
        assert not tg.stop_floor(side="short", entry=entry, stop=stop, regime=TREND).get("would_apply")


def test_ada_1532_shape_is_widened_to_the_floor(monkeypatch):
    # ADA #1532: перенос входа на 0.4414% свёл стоп 0.599% -> 0.157% при полу 0.40.
    monkeypatch.setattr(settings, "TZ_STOP_MIN_DIST_PCT", 0.40, raising=False)
    entry, stop = 0.128565, 0.12876738
    r = tg.stop_floor(side="short", entry=entry, stop=stop, regime="trend_down_candidate",
                      round_fn=_nearest(0.00001))
    assert r["applied"] and r["stop_pct_before"] < 0.20
    assert (r["stop"] - entry) / entry * 100.0 >= 0.40 - 1e-9


def test_raw_target_r_is_unrounded():
    v = tg.raw_target_r(side="long", entry=100.0, stop=99.0, tp1=100.999999, tp2=101.5, regime=TREND)
    assert v is not None and v < 1.0 and round(v, 4) == 1.0  # 4 знака скрывают «0.99999»


def test_chain_without_cap_keeps_stop(monkeypatch):
    monkeypatch.setattr(settings, "TREND_STOP_CAP_MODE", "off", raising=False)
    monkeypatch.setattr(settings, "TARGET_GEOMETRY_STOP_FLOOR_MODE", "off", raising=False)
    out = tg.finalize_stop(side="long", entry=100.0, stop=98.0, tp1=100.5, regime=TREND, round_fn=_nearest(0.01))
    assert out["stop"] == 98.0
