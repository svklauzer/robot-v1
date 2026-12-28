"""(#money-envelopes-2026-12-28) Конверты капитала: в 100% — только контуры с
реальными деньгами.

Решение владельца 28.12 (вариант 1 из трёх): Дончиан держит 100% капитала,
пока направленные, арбитраж и сетка на бумаге; доли бумажных контуров — для их
расчёта размера и в 100% не входят. Включить live направленным, пока их доля не
помещается рядом с Дончианом, нельзя: вход отклоняется до ордера. Выходы не
блокируются никогда.

Тесты проверяют механику распределения; доли задаются через monkeypatch.
"""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import settings
from services import capital_envelopes as env

API = Path(__file__).resolve().parents[1]
DB = object()          # сессия не нужна: всё, что читает БД, подменено


@pytest.fixture
def world(monkeypatch):
    """Доли как у владельца 28.12: направленные 45, арбитраж 20, сетка 10,
    Дончиан 100 (настроен в live). Арбитраж выключен и пуст — его доля
    передана направленным; сетка v2 работает на бумаге — доля за ней."""
    state = {"donchian_live": True, "directional_live": False, "arb_enabled": False,
             "grid_busy": True, "holds": set()}
    for key, value in (("DONCHIAN_ENVELOPE_PCT", 100.0), ("CAPITAL_ENVELOPE_DIRECTIONAL_PCT", 45.0),
                       ("CAPITAL_ENVELOPE_ARB_PCT", 20.0), ("CAPITAL_ENVELOPE_GRID_PCT", 10.0)):
        monkeypatch.setattr(settings, key, value, raising=False)
    monkeypatch.setattr(env, "donchian_live_configured", lambda: state["donchian_live"])
    monkeypatch.setattr(env, "directional_live", lambda: state["directional_live"])
    monkeypatch.setattr(env, "arb_enabled", lambda: state["arb_enabled"])
    monkeypatch.setattr(env, "grid_enabled", lambda: False)
    monkeypatch.setattr(env, "_grid_holds", lambda: state["grid_busy"])
    monkeypatch.setattr(env, "_arb_holds", lambda db: env.ARB in state["holds"])
    monkeypatch.setattr(env, "_donchian_holds", lambda: env.DONCHIAN in state["holds"])
    monkeypatch.setattr(env, "_directional_holds_money", lambda db: env.DIRECTIONAL in state["holds"])
    monkeypatch.setattr(env, "_arb_holds_money", lambda db: env.ARB in state["holds"])

    def apply(**kw):
        state.update(kw)
        return state

    return apply


def _rows(plan):
    return {r["contour"]: r for r in plan["rows"]}


def test_paper_contours_do_not_count_toward_one_hundred(world):
    """Сумма заданных долей 175%, но деньги держит только Дончиан: 100%, без
    перерасхода. Направленные, арбитраж и сетка — бумага."""
    assert sum(env.configured_shares().values()) == pytest.approx(175.0)
    plan = env.money_plan(db=DB)
    assert [r["contour"] for r in plan["rows"]] == [env.DONCHIAN]
    assert plan["used_pct"] == pytest.approx(100.0) and plan["reserve_pct"] == pytest.approx(0.0)
    assert plan["blocked"] == {}
    assert set(plan["paper"]) == {env.DIRECTIONAL, env.ARB, env.GRID}
    assert env.money_block(env.DONCHIAN, db=DB) is None


def test_directional_cannot_go_live_beside_a_full_donchian(world):
    """Владелец включает live направленным при Дончиане 100%: направленным
    отказ с причиной, Дончиан не трогается. Доля направленных — с переданной
    долей выключенного арбитража: её они тоже могут занять."""
    world(directional_live=True)
    plan = env.money_plan(db=DB)
    rows = _rows(plan)
    assert rows[env.DONCHIAN]["fits"] and not rows[env.DIRECTIONAL]["fits"]
    assert rows[env.DIRECTIONAL]["share_pct"] == pytest.approx(65.0)
    reason = plan["blocked"][env.DIRECTIONAL]
    assert "45% своих + 20% выключенных" in reason and "CAPITAL_ENVELOPE_DIRECTIONAL_PCT" in reason
    assert "Дончиан 100%" in reason and "выходы работают" in reason
    assert plan["used_pct"] == pytest.approx(100.0), "не поместившийся и пустой контур денег не занимает"
    assert env.money_block(env.DIRECTIONAL, db=DB) == reason
    assert env.money_block(env.DONCHIAN, db=DB) is None


def test_shares_that_fit_go_live_together(world):
    world(directional_live=True)
    for key, value in (("DONCHIAN_ENVELOPE_PCT", 35.0),):
        setattr(settings, key, value)
    plan = env.money_plan(db=DB)
    assert plan["blocked"] == {}
    assert [r["contour"] for r in plan["rows"]] == [env.DONCHIAN, env.DIRECTIONAL]
    assert plan["used_pct"] == pytest.approx(100.0)


def test_a_contour_holding_money_comes_first(world):
    """Кто уже держит деньги, того не снять: при направленных с live-позициями
    новые входы закрываются Дончиану, а не им."""
    world(directional_live=True, holds={env.DIRECTIONAL})
    plan = env.money_plan(db=DB)
    assert [r["contour"] for r in plan["rows"]] == [env.DIRECTIONAL, env.DONCHIAN]
    assert env.DONCHIAN in plan["blocked"] and env.DIRECTIONAL not in plan["blocked"]
    assert plan["used_pct"] == pytest.approx(65.0)


def test_holders_that_overflow_still_count_and_get_no_new_entries(world):
    world(directional_live=True, holds={env.DONCHIAN, env.DIRECTIONAL})
    plan = env.money_plan(db=DB)
    assert plan["used_pct"] == pytest.approx(165.0) and plan["reserve_pct"] == pytest.approx(-65.0)
    assert list(plan["blocked"]) == [env.DIRECTIONAL]


def test_a_live_hedge_must_fit_too(world):
    """Арбитраж настройки live не имеет — live-хедж открывает владелец; на
    открытии контур считается (asking), даже если пуст. Открыть live-хедж можно
    только при ENABLE_FUNDING_ARB — тогда его доля за ним, а не у направленных."""
    world(arb_enabled=True)
    assert "арбитраж" in env.money_block(env.ARB, db=DB)
    settings.DONCHIAN_ENVELOPE_PCT = 80.0
    assert env.money_block(env.ARB, db=DB) is None, "80 + 20 = 100 — помещается"


def test_unknown_state_blocks_rather_than_promises(world, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("no db")

    monkeypatch.setattr(env, "money_plan", boom)
    assert "не посчитаны" in env.money_block(env.DIRECTIONAL, db=DB)


def test_whatever_the_shares_the_contours_allowed_new_money_fit_in_one_hundred(world):
    """Свойство на 3000 случайных состояниях: сумма долей контуров, которым
    открыты новые позиции деньгами, ≤ 100%; каждый закрытый — с причиной;
    держащие идут первыми."""
    rnd = random.Random(20261228)
    keys = ("DONCHIAN_ENVELOPE_PCT", "CAPITAL_ENVELOPE_DIRECTIONAL_PCT", "CAPITAL_ENVELOPE_ARB_PCT",
            "CAPITAL_ENVELOPE_GRID_PCT")
    for _ in range(3000):
        for key in keys:
            setattr(settings, key, float(rnd.choice([0, 5, 10, 20, 25, 35, 45, 55, 65, 100, 120])))
        world(donchian_live=rnd.random() < 0.6, directional_live=rnd.random() < 0.5,
              arb_enabled=rnd.random() < 0.3, grid_busy=rnd.random() < 0.5,
              holds={c for c in env.MONEY_ORDER if rnd.random() < 0.2})
        asking = rnd.choice([None, *env.MONEY_ORDER])
        plan = env.money_plan(db=DB, asking=asking)
        allowed = [r for r in plan["rows"] if r["fits"]]
        assert sum(r["share_pct"] for r in allowed) <= 100.0 + 1e-6
        assert {r["contour"] for r in plan["rows"] if not r["fits"]} == set(plan["blocked"])
        assert all(plan["blocked"][c] for c in plan["blocked"])
        flags = [r["holds"] for r in plan["rows"]]
        assert flags == sorted(flags, reverse=True), "держащие деньги — первыми"
        assert len({r["contour"] for r in plan["rows"]}) == len(plan["rows"])
        if asking:
            assert asking in {r["contour"] for r in plan["rows"]}


def test_the_grid_has_no_live_execution_path():
    """Сетка (v1 и v2) в 100% не входит, потому что реальных ордеров не ставит.
    Появится живое исполнение — этот тест упадёт: сетку надо добавить в
    MONEY_ORDER."""
    for path in sorted((API / "services").glob("grid*.py")):
        text = path.read_text(encoding="utf-8")
        for call in ("place_market(", "place_limit(", "create_order(", "create_market_order("):
            assert call not in text, f"{path.name}: {call}"
    assert env.GRID not in env.MONEY_ORDER


def test_preflight_fails_while_directional_does_not_fit(monkeypatch):
    from services.live_preflight import FAIL, OK, LivePreflight

    plan = {"rows": [{"contour": env.DONCHIAN, "label": "Дончиан", "share_pct": 100.0, "holds": False,
                      "fits": True}], "used_pct": 100.0, "reserve_pct": 0.0,
            "blocked": {env.DIRECTIONAL: "направленные: доля 65% не помещается"}, "paper": []}
    monkeypatch.setattr(env, "money_plan", lambda db=None, asking=None: plan)
    pf = LivePreflight(executor=SimpleNamespace())
    pf._check_capital_envelopes()
    assert pf.checks[-1]["id"] == "capital_envelopes" and pf.checks[-1]["status"] == FAIL
    assert "не помещается" in pf.checks[-1]["detail"]

    monkeypatch.setattr(env, "money_plan", lambda db=None, asking=None: {**plan, "blocked": {},
                                                                          "reserve_pct": 10.0})
    pf._check_capital_envelopes()
    assert pf.checks[-1]["status"] == OK and "запас 10%" in pf.checks[-1]["detail"]


def test_health_page_shows_money_not_promises(monkeypatch):
    """Запас — до 100% по контурам с деньгами (раньше 100 − 175 = −75%)."""
    from routers.system import system_capital_envelopes

    plan = {"rows": [{"contour": env.DONCHIAN, "label": "Дончиан", "share_pct": 90.0, "holds": False,
                      "fits": True}], "used_pct": 90.0, "reserve_pct": 10.0,
            "blocked": {env.ARB: "арбитраж: доля 20% не помещается"},
            "paper": [env.DIRECTIONAL, env.ARB, env.GRID]}
    monkeypatch.setattr(env, "money_plan", lambda db=None, asking=None: plan)
    out = system_capital_envelopes()
    rows = {c["contour"]: c for c in out["contours"]}
    assert out["money_total_pct"] == 90.0 and out["reserve_pct"] == 10.0
    assert rows[env.DONCHIAN]["money"] is True and rows[env.DIRECTIONAL]["money"] is False
    assert rows[env.ARB]["money_blocked"] and rows[env.DONCHIAN]["money_blocked"] is None


def test_with_the_owner_shares_the_preflight_says_directional_has_no_room(world):
    """Доли 28.12 (Дончиан 100%): переключить направленных в live сейчас нельзя —
    preflight показывает это до переключения, а не отказами после."""
    from services.live_preflight import FAIL, LivePreflight

    pf = LivePreflight(executor=SimpleNamespace())
    pf._check_capital_envelopes()
    check = pf.checks[-1]
    assert check["status"] == FAIL and "направленные: доля 65%" in check["detail"]
    assert check["plan"]["used_pct"] == pytest.approx(100.0)
