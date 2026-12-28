"""(#donchian-review-2026-12-28) Архив сделок Дончиана и выгрузка для разбора.

Строка книги держит последние 500 сделок — на 1h и младших ТФ старые
терялись. Теперь каждая закрытая сделка один раз пишется строкой в
donchian_trades, /donchian/export отдаёт всю историю, а запись сделки несёт
то, без чего не разобрать цену выхода: исходную ширину стопа, бар сигнала,
канал позиции, у live — объём, цену решения, модельный выход и комиссии."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

import core.db as cdb
from core.config import settings
from models.donchian_trade import DonchianTrade
from services import donchian_engine as de

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sqlite_db(monkeypatch):
    engine = sa.create_engine("sqlite:///:memory:")
    cdb.Base.metadata.create_all(bind=engine, tables=[DonchianTrade.__table__])
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    return make


@pytest.fixture
def book(monkeypatch):
    monkeypatch.setattr(de.DonchianBook, "_load", lambda self: None)
    monkeypatch.setattr(de.DonchianBook, "_save", lambda self: None)
    monkeypatch.setattr(settings, "DONCHIAN_EXECUTION_MODE", "paper", raising=False)
    b = de.DonchianBook("4h")
    monkeypatch.setattr(b, "_cost_pct", lambda symbol: 0.1)
    return b


def _pos(**kw):
    p = {"symbol": "ETH/USDT", "side": "long", "entry": 100.0, "stop": 96.0, "notional": 1000.0, "qty": 10.0,
         "risk_usd": 40.0, "opened_at": "2026-12-20T00:00:00+00:00", "stop_pct": 4.0, "stop_dist": 4.0,
         "signal_bar_ts": 1_766_000_000_000, "atr": 2.0, "n": 20, "exit_n": 10, "exit_level": 98.5,
         "cost_r": 0.025, "funding_usd": 0.0, "mode": "paper", "group": "base", "exit_kind": "channel"}
    p.update(kw)
    return p


def test_close_writes_one_archive_row_with_fields_for_exit_review(book, sqlite_db):
    book.positions["ETH/USDT"] = _pos()
    rec = book._close("ETH/USDT", 110.0, "channel_exit")
    for k in ("stop_dist", "signal_bar_ts", "atr", "n", "exit_n", "exit_level", "cost_r"):
        assert k in rec, k
    assert "qty" not in rec                                    # у бумаги — только поля разбора выхода
    db = sqlite_db()
    rows = db.query(DonchianTrade).all()
    assert len(rows) == 1
    row = rows[0]
    assert (row.tf, row.symbol, row.side, row.mode, row.reason) == ("4h", "ETH/USDT", "long", "paper", "channel_exit")
    assert row.r == pytest.approx(rec["r"]) and row.record["exit_level"] == 98.5
    db.close()


def test_archive_failure_does_not_break_the_close(book, monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(cdb, "SessionLocal", boom)
    book.positions["ETH/USDT"] = _pos()
    rec = book._close("ETH/USDT", 90.0, "stop")
    assert rec["reason"] == "stop" and book.archive_errors == 1
    assert de.archive("4h") is None


def test_export_prefers_the_full_archive_over_the_trimmed_memory(book, sqlite_db):
    db = sqlite_db()
    for i in range(7):
        db.add(de._trade_row({"tf": "4h", "symbol": f"S{i}/USDT", "side": "long", "mode": "live", "r": 0.5,
                              "pnl_usdt": 1.0, "reason": "stop", "closed_at": f"2026-12-2{i}T00:00:00+00:00"}))
    db.add(de._trade_row({"tf": "1d", "symbol": "X/USDT", "side": "long", "mode": "paper", "r": 1.0,
                          "closed_at": "2026-12-20T00:00:00+00:00"}))
    db.commit()
    db.close()
    book.history = [{"symbol": "S6/USDT", "r": 0.5}]
    out = book.export()
    assert out["history_source"] == "archive" and len(out["history"]) == 7
    assert out["history_in_memory"] == 1 and out["history_in_archive"] == 7
    assert [h["symbol"] for h in out["history"]] == [f"S{i}/USDT" for i in range(7)]
    assert len(de.archive("4h", mode="live")) == 7 and de.archive("4h", mode="paper") == []


def test_backfill_fills_an_empty_archive_once(book, sqlite_db):
    book.history = [{"symbol": "A/USDT", "side": "long", "mode": "paper", "r": 1.0, "closed_at": "2026-12-20"},
                    {"symbol": "B/USDT", "side": "short", "mode": "live", "r": -1.0, "closed_at": "2026-12-21"}]
    book._backfill_archive()
    book._backfill_archive()                                   # второй раз — не дублирует
    db = sqlite_db()
    assert db.query(DonchianTrade).filter(DonchianTrade.tf == "4h").count() == 2
    db.close()


def test_live_record_keeps_decision_price_model_exit_and_fees(book, sqlite_db, monkeypatch):
    p = _pos(mode="live", ref_entry=99.5, fee_in=0.5, sizing_source="exchange", equity_at_entry=2000.0)
    book.positions["ETH/USDT"] = p
    fill = {"ok": True, "exit": 108.0, "model_exit": 109.0, "fee": 0.6, "source": "market"}
    rec = book._close("ETH/USDT", 109.0, "channel_exit", fill=fill)
    assert rec["ref_entry"] == 99.5 and rec["model_exit"] == 109.0 and rec["qty"] == 10.0
    assert rec["fee_in"] == pytest.approx(0.5) and rec["fee_out"] == pytest.approx(0.6)
    assert rec["exit_source"] == "market" and rec["r_model"] is not None


def test_migration_creates_the_table_and_follows_the_last_revision():
    path = ROOT / "migrations" / "versions" / "20261228_0005_donchian_trades.py"
    spec = importlib.util.spec_from_file_location("donchian_trades_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "20261228_0005" and module.down_revision == "20260902_0004"
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        cols = {c["name"] for c in sa.inspect(conn).get_columns("donchian_trades")}
    assert {"tf", "symbol", "side", "mode", "reason", "opened_at", "closed_at", "r", "pnl_usdt", "record"} <= cols
    # последняя ревизия цепочки — эта: ни одна другая не ссылается на 0004
    others = [p for p in (ROOT / "migrations" / "versions").glob("*.py") if p != path]
    assert not any('down_revision = "20260902_0004"' in p.read_text(encoding="utf-8") for p in others)


def test_routes_exist():
    from routers import analytics
    from routers import donchian

    assert any(getattr(r, "path", "").endswith("/export") for r in donchian.router.routes)
    assert any(getattr(r, "path", "").endswith("/donchian-coins") for r in analytics.router.routes)


def test_export_script_reads_only():
    text = (ROOT.parents[1] / "scripts" / "donchian-export.ps1").read_bytes()
    assert text.startswith(b"\xef\xbb\xbf") and b"\r\n" in text
    body = text.decode("utf-8-sig")
    assert "Invoke-WebRequest" in body and "-Method Post" not in body and "/donchian/export?tf=" in body


def test_blueprint_timeframes_are_the_code_defaults_and_consistent():
    """(#donchian-tf-trim-2026-12-28) Книги, подбор и деньги — одни и те же ТФ в
    render.yaml и в дефолтах кода; подбор и деньги — только среди торгующих книг."""
    from core.config import Settings

    lines = (ROOT.parents[1] / "render.yaml").read_text(encoding="utf-8").splitlines()

    def blueprint(key):
        i = next(n for n, s in enumerate(lines) if s.strip() == f"- key: {key}")
        return lines[i + 1].split("value:", 1)[1].strip().strip('"')

    vals = {}
    for key in ("DONCHIAN_TIMEFRAMES", "DONCHIAN_WFO_APPLY", "DONCHIAN_LIVE_TIMEFRAMES"):
        default = Settings.model_fields[key].default
        assert blueprint(key) == default, key
        vals[key] = {t.strip() for t in default.split(",") if t.strip()}
        assert vals[key] <= set(de.TF_MS), key
    assert vals["DONCHIAN_WFO_APPLY"] <= vals["DONCHIAN_TIMEFRAMES"]
    assert vals["DONCHIAN_LIVE_TIMEFRAMES"] <= vals["DONCHIAN_TIMEFRAMES"]


def test_scripts_default_to_the_trading_timeframes():
    from core.config import Settings

    active = Settings.model_fields["DONCHIAN_TIMEFRAMES"].default
    for name in ("donchian-wfo-all.ps1", "donchian-coins.ps1", "donchian-export.ps1", "donchian-risk-sim.ps1"):
        text = (ROOT.parents[1] / "scripts" / name).read_text(encoding="utf-8-sig")
        assert f'[string]$Timeframes = "{active}"' in text, name
