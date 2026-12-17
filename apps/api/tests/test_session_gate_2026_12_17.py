"""Окна входа каскада по времени (#session-gate-2026-12-17).

Разбор 1510 закрытых сделок: часы по отдельности — шум; окна asia (00–08 UTC)
и sun_mon (вс и пн UTC) держатся в обеих половинах, но найдены на тех же
данных. Гейт в тени, вердикт пишется в план; блок — по вердикту проверки
вперёд с правилом, заданным заранее. Тесты не зашивают режим и части: они
проверяют поведение при заданных через monkeypatch значениях и совпадение
кода, блупринта и снимка конфигурации.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from core.config import settings
from services import session_gate as g
from services.decision_config import snapshot
from services.stop_loss_forensics import _CATEGORICAL

ROOT = Path(__file__).resolve().parents[3]

MON_03 = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)    # понедельник, Азия
TUE_03 = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)    # вторник, Азия
SUN_12 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)   # воскресенье, не Азия
THU_10 = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)   # четверг, не Азия


def _cfg(monkeypatch, mode, parts="asia,sun_mon"):
    monkeypatch.setattr(settings, "SESSION_GATE_MODE", mode, raising=False)
    monkeypatch.setattr(settings, "SESSION_GATE_PARTS", parts, raising=False)


def test_windows_are_utc_hours_0_to_8_and_sunday_monday():
    assert g.windows(MON_03) == {"asia": True, "sun_mon": True}
    assert g.windows(TUE_03) == {"asia": True, "sun_mon": False}
    assert g.windows(SUN_12) == {"asia": False, "sun_mon": True}
    assert g.windows(THU_10) == {"asia": False, "sun_mon": False}
    # граница: 07:59 — Азия, 08:00 — уже нет; время в другом поясе приводится к UTC
    assert g.windows(datetime(2026, 12, 24, 7, 59, tzinfo=timezone.utc))["asia"]
    assert not g.windows(datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc))["asia"]
    almaty = timezone(timedelta(hours=5))
    assert g.windows(datetime(2026, 12, 24, 12, 30, tzinfo=almaty))["asia"]      # 07:30 UTC
    assert not g.windows(datetime(2026, 12, 24, 13, 30, tzinfo=almaty))["asia"]  # 08:30 UTC


def test_shadow_records_the_verdict_but_never_blocks(monkeypatch):
    _cfg(monkeypatch, "shadow")
    v = g.evaluate(MON_03)
    assert v["asia"] and v["sun_mon"] and v["would_block"]
    assert v["blocks"] is False
    assert v["hour_utc"] == 3 and v["dow_utc"] == 0
    assert g.evaluate(THU_10)["would_block"] is False


def test_enforce_blocks_only_the_listed_parts(monkeypatch):
    _cfg(monkeypatch, "enforce", "sun_mon")
    assert g.evaluate(SUN_12)["blocks"] is True
    tue = g.evaluate(TUE_03)
    assert tue["asia"] is True and tue["would_block"] is False and tue["blocks"] is False
    _cfg(monkeypatch, "enforce", "asia")
    assert g.evaluate(TUE_03)["blocks"] is True
    assert g.evaluate(SUN_12)["blocks"] is False
    _cfg(monkeypatch, "enforce", "")
    assert g.evaluate(MON_03)["blocks"] is False


def test_off_unknown_mode_and_unknown_parts(monkeypatch):
    _cfg(monkeypatch, "off")
    assert g.evaluate(MON_03) is None
    _cfg(monkeypatch, "eforce")
    assert g.mode() == "shadow"
    assert g.evaluate(MON_03)["blocks"] is False
    _cfg(monkeypatch, "enforce", "asia, Foo ,SUN_MON")
    assert g.enforced_parts() == ("asia", "sun_mon")


def _row(i, at, r, *, side="short", gate=None, phantom=False, execution=True):
    stop = -2.0
    # выход 101 при лучшей цене 100: для шорта это обычный выход, для лонга —
    # закрытие за пределом собственного максимума (фантом)
    lifecycle = {"first_seen_at": (at - timedelta(minutes=5)).isoformat(),
                 "exit_price": 101.0, "max_profit_price": 100.0}
    plan = {"lifecycle": lifecycle}
    if execution:
        plan["execution"] = {"opened_at": at.isoformat()}
    if gate is not None:
        plan["session_gate"] = gate
    return {"id": i, "side": "long" if phantom else side, "created_at": at - timedelta(hours=3),
            "closed_net_pnl": r * abs(stop), "net_pnl_stop": stop, "plan": plan}


def test_trade_takes_fill_time_then_first_seen_then_created():
    at = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    t = g.trade_of(_row(1, at, -1.0))
    assert t["t"] == at and t["r"] == -1.0 and not t["asia"]
    # без исполнения — время первого наблюдения (08:55, вне Азии)
    t = g.trade_of(_row(2, at, 0.5, execution=False))
    assert t["t"] == at - timedelta(minutes=5) and not t["asia"]
    # без исполнения и жизненного цикла — время создания (06:00, Азия)
    row = _row(3, at, 0.5, execution=False)
    row["plan"]["lifecycle"].pop("first_seen_at")
    t = g.trade_of(row)
    assert t["t"] == at - timedelta(hours=3) and t["asia"]


def test_trade_is_judged_by_the_gate_verdict_when_it_has_one():
    at = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)   # по времени исполнения — не Азия
    t = g.trade_of(_row(1, at, -1.0, gate={"asia": True, "sun_mon": False}))
    assert t["asia"] is True


def test_phantoms_and_rows_without_risk_are_left_out():
    at = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    assert g.trade_of(_row(1, at, 5.0, phantom=True)) is None
    row = _row(2, at, -1.0)
    row["net_pnl_stop"] = 0.0
    assert g.trade_of(row) is None
    row = _row(3, at, -1.0)
    row["closed_net_pnl"] = None
    assert g.trade_of(row) is None


def _forward(days, per_day, r_in, r_out, *, start=None):
    """По дням: per_day сделок в Азии (04:00) и per_day вне её (12:00), вт–сб."""
    start = start or datetime(2026, 12, 22, tzinfo=timezone.utc)   # вторник
    rows, i, d = [], 0, 0
    while len({r["created_at"].date() for r in rows}) < days:
        day = start + timedelta(days=d)
        d += 1
        if day.weekday() in (6, 0):
            continue
        for k in range(per_day):
            wobble = 0.3 if k % 2 else -0.3
            rows.append(_row(i, day.replace(hour=4, minute=k), r_in + wobble)); i += 1
            rows.append(_row(i, day.replace(hour=12, minute=k), r_out + wobble)); i += 1
    return rows


def test_forward_verdict_follows_the_rule_set_before_it():
    # мало сделок — сбор
    rep = g.report(_forward(10, 5, -0.5, 0.0))
    assert rep["forward"]["asia"]["verdict"] == "collecting"
    # хватает сделок, окно заметно хуже, интервал ниже нуля — accept
    rep = g.report(_forward(40, 5, -0.5, 0.0))
    f = rep["forward"]["asia"]
    assert f["n_in"] >= g.MIN_N and f["n_out"] >= g.MIN_N
    assert f["diff"] <= g.MAX_DIFF_R and f["ci95"][1] < 0
    assert f["verdict"] == "accept"
    # окно не хуже остального — reject
    rep = g.report(_forward(40, 5, 0.1, 0.0))
    assert rep["forward"]["asia"]["verdict"] == "reject"
    # вс/пн в этой выборке нет — по ним только сбор
    assert rep["forward"]["sun_mon"]["n_in"] == 0
    assert rep["forward"]["sun_mon"]["verdict"] == "collecting"


def test_history_before_the_forward_window_is_not_counted_forward():
    old = _forward(40, 5, -0.5, 0.0, start=datetime(2026, 10, 6, tzinfo=timezone.utc))
    rep = g.report(old)
    assert rep["forward"]["trades"] == 0
    assert rep["history"]["trades"] == len(old)
    assert rep["history"]["asia"]["diff"] < 0
    assert len(rep["history"]["asia"]["halves"]) == 2


def test_mode_and_parts_are_the_same_in_code_blueprint_and_snapshot():
    api = next(x for x in yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))["services"]
               if x["name"] == "robot-api")
    env = {row["key"]: row.get("value") for row in api["envVars"] if "key" in row}
    assert settings.SESSION_GATE_MODE in {"off", "shadow", "enforce"}
    assert env["SESSION_GATE_MODE"] == settings.SESSION_GATE_MODE
    assert env["SESSION_GATE_PARTS"] == settings.SESSION_GATE_PARTS
    assert set(p.strip() for p in settings.SESSION_GATE_PARTS.split(",") if p.strip()) <= set(g.PARTS)
    guards = snapshot(market_type="swap", fee_rate=0.0005)["guards"]
    assert guards["session_gate_mode"] == settings.SESSION_GATE_MODE
    assert guards["session_gate_parts"] == settings.SESSION_GATE_PARTS


def test_a_typo_in_the_mode_is_a_production_blocker():
    from core.config import _MODE_CHOICES

    assert _MODE_CHOICES["SESSION_GATE_MODE"] == frozenset({"off", "shadow", "enforce"})


def test_the_loop_checks_it_and_records_it_in_the_plan():
    from workers.robot_loop import RobotLoop

    src = inspect.getsource(RobotLoop)
    assert "session_gate.evaluate(" in src
    assert '"session_gate": _session' in src
    assert 'decision="blocked_session_gate"' in src


def test_forensics_and_the_feed_know_the_verdict():
    paths = {path for path, _ in _CATEGORICAL}
    assert {"session_gate.asia", "session_gate.sun_mon"} <= paths
    page = (ROOT / "apps/web/app/intelligence/page.tsx").read_text(encoding="utf-8")
    assert '"blocked_session_gate"' in page
    assert "blocked_session_gate:" in page


def test_donchian_does_not_use_the_session_gate():
    for name in ("donchian_engine.py", "donchian_live.py"):
        src = (ROOT / "apps/api/services" / name).read_text(encoding="utf-8")
        assert "session_gate" not in src, name


def test_endpoint_reads_closed_signals_from_the_database(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.db import Base
    from models.bot import Bot
    from models.signal import Signal
    from models.user import User
    from routers import analytics

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[User.__table__, Bot.__table__, Signal.__table__])
    make = sessionmaker(bind=engine)
    db = make()
    user = User(email="o@e.com", password_hash="h")
    db.add(user); db.flush()
    bot = Bot(user_id=user.id, name="Main", status="running", mode="paper", config_json={})
    db.add(bot); db.flush()

    def sig(at, net, **kw):
        base = dict(bot_id=bot.id, symbol="ETH/USDT", side="short", status="closed",
                    entry_zone_json={}, stop_price=1.0, tp_json={}, confidence=60, rationale="t",
                    created_at=at, closed_net_pnl=net, closed_total_cost=0.1, net_pnl_stop=-2.0,
                    plan_json={"execution": {"opened_at": at.isoformat()}})
        base.update(kw)
        db.add(Signal(**base))

    sig(datetime(2026, 12, 24, 3, tzinfo=timezone.utc), -2.0)               # вперёд, Азия, −1R
    sig(datetime(2026, 12, 24, 12, tzinfo=timezone.utc), 1.0)               # вперёд, вне окон, +0.5R
    sig(datetime(2026, 12, 1, 12, tzinfo=timezone.utc), 1.0)                # история
    sig(datetime(2026, 12, 24, 3, tzinfo=timezone.utc), 1.0, status="expired")
    db.commit()
    db.close()
    monkeypatch.setattr(analytics, "SessionLocal", make)
    rep = analytics.analytics_session_gate()
    assert rep["history"]["trades"] == 1 and rep["forward"]["trades"] == 2
    assert rep["forward"]["asia"]["r_in"] == -1.0 and rep["forward"]["asia"]["r_out"] == 0.5
    assert rep["forward"]["asia"]["verdict"] == "collecting"
    paths = {getattr(r, "path", "") for r in analytics.router.routes}
    assert any(p.endswith("/session-gate") for p in paths)
