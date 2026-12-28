"""Конверт капитала (#capital-envelopes-2026-08-21, #money-envelopes-2026-12-28,
#bury-cascade-2026-12-28).

После удаления каскада, сетки и арбитража деньгами торгует один контур —
Дончиан. Инвариант прежний: контурам с реальными деньгами нельзя обещать больше
100% капитала; контур, который не помещается, не открывает новых позиций
деньгами, выходы не блокируются. Доли задаются через monkeypatch.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import settings
from services import capital_envelopes as env

API = Path(__file__).resolve().parents[1]


@pytest.fixture
def donchian(monkeypatch):
    """Дончиан настроен в live, live-позиций нет; доля 100%."""
    state = {"live": True, "holds": False}
    monkeypatch.setattr(settings, "DONCHIAN_ENVELOPE_PCT", 100.0, raising=False)
    monkeypatch.setattr(env, "donchian_live_configured", lambda: state["live"])
    monkeypatch.setattr(env, "_donchian_holds", lambda: state["holds"])

    def apply(**kw):
        state.update(kw)
        return state

    return apply


def test_the_only_contour_with_money_is_donchian():
    assert env.MONEY_ORDER == (env.DONCHIAN,)
    assert set(env.configured_shares()) == {env.DONCHIAN}


def test_full_share_fits_in_one_hundred(donchian):
    plan = env.money_plan()
    assert [r["contour"] for r in plan["rows"]] == [env.DONCHIAN]
    assert plan["used_pct"] == pytest.approx(100.0) and plan["reserve_pct"] == pytest.approx(0.0)
    assert plan["blocked"] == {} and env.money_block(env.DONCHIAN) is None


def test_a_share_above_one_hundred_closes_new_money_entries(donchian):
    settings.DONCHIAN_ENVELOPE_PCT = 120.0
    reason = env.money_block(env.DONCHIAN)
    assert reason and "не помещается" in reason and "DONCHIAN_ENVELOPE_PCT" in reason
    assert "выходы работают" in reason
    donchian(holds=True)
    plan = env.money_plan()
    assert plan["used_pct"] == pytest.approx(120.0), "держащий деньги занимает их, даже если не помещается"
    assert plan["reserve_pct"] == pytest.approx(-20.0)


def test_paper_donchian_is_not_in_money(donchian):
    donchian(live=False)
    plan = env.money_plan()
    assert plan["rows"] == [] and plan["paper"] == [env.DONCHIAN] and plan["used_pct"] == 0.0
    shares = env.effective_shares()
    assert shares[env.DONCHIAN] == 0.0 and shares["_released_pct"] == pytest.approx(100.0)
    # собирается открыть позицию деньгами — считается, даже если не настроен
    assert [r["contour"] for r in env.money_plan(asking=env.DONCHIAN)["rows"]] == [env.DONCHIAN]


def test_unknown_state_blocks_rather_than_promises(donchian, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("no db")

    monkeypatch.setattr(env, "money_plan", boom)
    assert "не посчитаны" in env.money_block(env.DONCHIAN)


def test_used_margin_is_the_margin_of_live_positions(monkeypatch):
    from services import donchian_live

    monkeypatch.setattr(donchian_live, "live_margin_usdt", lambda: 12.5)
    assert env.used_usdt(env.DONCHIAN) == 12.5
    assert env.used_usdt("grid") is None, "неизвестный контур — посчитать нечем, это не ноль"


def test_no_db_is_treated_as_holding(monkeypatch):
    """Не прочитали книги — неизвестно, держат ли они live-позиции: доля за ними."""
    from services import donchian_live

    def _boom():
        raise RuntimeError("no db")

    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "paper", raising=False)
    monkeypatch.setattr(donchian_live, "holds_live_positions", _boom)
    assert env._donchian_holds() is True
    assert env.effective_shares()[env.DONCHIAN] == env.configured_shares()[env.DONCHIAN]


def test_no_other_service_sends_orders():
    """Сторож: ордера на биржу шлют только исполнитель, клиенты бирж и книги
    Дончиана. Появится новый контур с ордерами — тест упадёт: его надо добавить
    в MONEY_ORDER, чтобы сумма долей снова проверялась."""
    allowed = {"live_executor.py", "okx_client.py", "htx_client.py", "donchian_live.py", "exchange_client.py"}
    calls = ("place_market(", "place_limit(", "create_order(", "create_market_order(", "create_stop_loss_order(")
    offenders = [p.name for p in (API / "services").glob("*.py")
                 if p.name not in allowed and any(c in p.read_text(encoding="utf-8") for c in calls)]
    assert offenders == []


def test_the_page_shows_money_not_promises(donchian, monkeypatch):
    from routers.system import system_capital_envelopes
    from services import donchian_live

    monkeypatch.setattr(settings, "DONCHIAN_ENVELOPE_PCT", 80.0, raising=False)
    monkeypatch.setattr(donchian_live, "robot_capital", lambda prices=None: (500.0, {"source": "exchange"}))
    monkeypatch.setattr(donchian_live, "live_margin_usdt", lambda: 20.0)
    out = system_capital_envelopes()
    row = out["contours"][0]
    assert out["equity_usdt"] == 500.0 and out["money_total_pct"] == 80.0 and out["reserve_pct"] == 20.0
    assert row["contour"] == env.DONCHIAN and row["money"] is True and row["money_blocked"] is None
    assert row["envelope_usdt"] == 400.0 and row["used_usdt"] == 20.0 and row["over_envelope"] is False


def test_the_page_survives_an_unreachable_exchange(donchian, monkeypatch):
    from routers.system import system_capital_envelopes
    from services import donchian_live

    monkeypatch.setattr(donchian_live, "robot_capital", lambda prices=None: (None, {"source": "exchange_unavailable"}))
    out = system_capital_envelopes()
    assert out["equity_usdt"] is None and out["contours"][0]["envelope_usdt"] is None
    assert "exchange_unavailable" in out["equity_source"]


def test_preflight_fails_while_the_share_does_not_fit(donchian):
    from services.live_preflight import FAIL, OK, LivePreflight

    pf = LivePreflight(executor=SimpleNamespace())
    pf._check_capital_envelopes()
    assert pf.checks[-1]["id"] == "capital_envelopes" and pf.checks[-1]["status"] == OK
    settings.DONCHIAN_ENVELOPE_PCT = 150.0
    pf._check_capital_envelopes()
    assert pf.checks[-1]["status"] == FAIL and "не помещается" in pf.checks[-1]["detail"]


def test_the_live_leverage_cap_is_pinned_in_the_blueprint():
    """Потолок плеча live (ограничивает плечо позиций Дончиана) закреплён в
    блупринте значением, равным дефолту кода."""
    from core.config import Settings

    blueprint = (API.parents[1] / "render.yaml").read_text(encoding="utf-8")
    default_cap = Settings.model_fields["LIVE_MAX_LEVERAGE"].default
    cap = blueprint.split("key: LIVE_MAX_LEVERAGE", 1)[1].split("- key:", 1)[0]
    assert f'value: "{default_cap:.0f}"' in cap
