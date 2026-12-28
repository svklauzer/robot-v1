"""(#donchian-signals-2026-12-28) Продуктовый слой на сделках Дончиана.

Каналы VIP/FREE получают сделки книг: сверка позиций книг с реестром
объявленных даёт входы, выходы и переносы стопа; отчёты считаются по архиву
donchian_trades. Числа порогов здесь — аргументы теста, а не откалиброванные
значения: тест проверяет механику, а не настройку."""
from __future__ import annotations

import asyncio
import copy
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

import core.db as cdb
from core.config import settings
from models.donchian_trade import DonchianTrade
from services import donchian_engine as de
from services import donchian_signals as ds

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
SINCE = (NOW - timedelta(days=1)).isoformat()
STEP = 0.5
MAX_AGE = 60.0


def _pos(tf="4h", symbol="BTC/USDT", side="long", minutes_ago=5, **kw):
    p = {"tf": tf, "symbol": symbol, "side": side, "entry": 100.0, "stop": 96.0, "stop_dist": 4.0,
         "opened_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "mode": "live",
         "exit_kind": "channel", "n": 20, "exit_n": 10, "notional": 1000.0, "validated": True}
    p.update(kw)
    return p


def _snap(*positions, history=None, watch=None):
    return {"positions": {ds.key_of(p["tf"], p["symbol"], p["opened_at"]): p for p in positions},
            "history": history or {}, "watch": watch or {}}


def _state(*entries):
    return {"version": 1, "since": SINCE, "positions": {ds.key_of(e["tf"], e["symbol"], e["opened_at"]): e
                                                          for e in entries}, "counters": {}}


def _plan(state, snap, tfs=("1d", "4h", "1h")):
    return ds.plan(state, snap, now=NOW, tfs=tfs, max_age_min=MAX_AGE, step_r=STEP)


def _announced(p, **kw):
    e = ds._entry_record(p, "announced", NOW)
    e.update(kw)
    return e


# ── сверка ───────────────────────────────────────────────────────────────────

def test_first_run_announces_nothing_and_marks_open_positions_as_pre():
    st, events = _plan(None, _snap(_pos()))
    assert events == []
    assert st["since"] == NOW.isoformat()
    assert [e["status"] for e in st["positions"].values()] == ["pre"]


def test_new_position_after_since_is_announced_once():
    p = _pos()
    st, events = _plan(_state(), _snap(p))
    assert [e["kind"] for e in events] == ["entry"]
    assert events[0]["pos"]["symbol"] == "BTC/USDT"
    st2, events2 = _plan(st, _snap(p))
    assert events2 == []
    assert st2 == st


def test_position_opened_before_since_stays_silent_until_its_exit():
    p = _pos(minutes_ago=60 * 30)                        # до since
    st, events = _plan(_state(), _snap(p))
    assert events == [] and list(st["positions"].values())[0]["status"] == "pre"
    _, events = _plan(st, _snap())
    assert events == [], "выход без объявленного входа подписчиков только путает"


def test_paper_timeframes_outside_the_money_set_are_not_announced():
    p = _pos(tf="15m")
    st, events = _plan(_state(), _snap(p), tfs=("1d", "4h", "1h"))
    assert events == []
    assert list(st["positions"].values())[0]["status"] == "skipped"


def test_paper_cells_without_accept_never_reach_the_channels():
    """Регресс первой версии: каналы получали каждую позицию книги, а на 1h
    ~90% сделок — бумага ячеек без перевеса (шорты, ext long, правило 07.12)."""
    p = _pos(side="short", mode="paper", validated=False)
    st, events = _plan(_state(), _snap(p))
    assert events == [] and list(st["positions"].values())[0]["status"] == "unproven"
    _, events = _plan(st, _snap(dict(p, stop=90.0)))
    assert events == []
    _, events = _plan(st, _snap())
    assert events == [], "выход позиции, чей вход не объявлялся, тоже молчит"


def test_accepted_cell_left_on_paper_by_the_exchange_is_still_announced():
    """Сигнал — решение стратегии: вход ячейки с accept, который биржа отклонила
    (below_min_contract) и книга оставила на бумаге, подписчики получают."""
    p = _pos(mode="paper", validated=True)
    _, events = _plan(_state(), _snap(p))
    assert [e["kind"] for e in events] == ["entry"]


def test_snapshot_marks_validation_by_the_same_check_that_lets_money_in(monkeypatch):
    from services import donchian_live as dl

    class Book:
        tf = "1h"
        positions = {"BTC/USDT": dict(_pos(tf="1h", symbol="BTC/USDT", side="long")),
                     "ETH/USDT": dict(_pos(tf="1h", symbol="ETH/USDT", side="short"))}
        history, watch = [], {}

    book = Book()
    for p in book.positions.values():
        p.pop("validated", None)
    monkeypatch.setattr(de, "active_timeframes", lambda: ["1h"])
    monkeypatch.setattr(de, "get_book", lambda tf, market=None: book)
    monkeypatch.setattr(de, "loaded_books", lambda: [book])
    seen = []
    monkeypatch.setattr(dl, "cell_validated", lambda b, sym, side=None: seen.append((sym, side)) or side == "long")
    snap = ds.snapshot()
    marks = {p["symbol"]: p["validated"] for p in snap["positions"].values()}
    assert marks == {"BTC/USDT": True, "ETH/USDT": False}
    assert sorted(seen) == [("BTC/USDT", "long"), ("ETH/USDT", "short")]

    def boom(*a, **k):
        raise RuntimeError("no validation")

    monkeypatch.setattr(dl, "cell_validated", boom)
    assert not any(p["validated"] for p in ds.snapshot()["positions"].values()), "сбой проверки — не объявлять"


def test_stale_entry_is_not_chased_and_its_exit_is_silent():
    p = _pos(minutes_ago=MAX_AGE + 30)
    st, events = _plan(_state(), _snap(p))
    assert events == [] and list(st["positions"].values())[0]["status"] == "stale"
    _, events = _plan(st, _snap())
    assert events == []


def test_announced_position_gone_from_book_becomes_exit_with_its_record():
    p = _pos()
    rec = {"symbol": p["symbol"], "side": "long", "opened_at": p["opened_at"], "entry": 100.0,
           "exit": 108.0, "r": 1.9, "reason": "channel_exit", "closed_at": NOW.isoformat()}
    st, events = _plan(_state(_announced(p)), _snap(history={"4h": [rec]}))
    assert [e["kind"] for e in events] == ["exit"]
    assert events[0]["rec"]["r"] == 1.9
    assert st["positions"] == {}
    assert st["counters"]["exit"] == 1


def test_reverse_reads_as_exit_then_entry():
    old = _pos(side="long", minutes_ago=600)
    new = _pos(side="short", minutes_ago=1, entry=95.0, stop=99.0)
    st, events = _plan(_state(_announced(old)), _snap(new))
    assert [e["kind"] for e in events] == ["exit", "entry"]
    assert events[1]["side"] == "short"


def test_small_trailing_steps_accumulate_until_the_threshold():
    p = _pos(stop=96.0)
    st = _state(_announced(p))
    moved = dict(p, stop=96.0 + STEP * 4.0 * 0.5)       # полшага
    st, events = _plan(st, _snap(moved))
    assert events == []
    moved2 = dict(p, stop=96.0 + STEP * 4.0 + 0.01)       # шаг набран от последнего объявленного
    st, events = _plan(st, _snap(moved2))
    assert [e["kind"] for e in events] == ["stop"]
    assert events[0]["old"] == 96.0 and events[0]["new"] == moved2["stop"]


def test_first_move_to_breakeven_is_announced_even_below_the_step():
    p = _pos(stop=99.9)                                   # стоп в 0.025R от входа
    st = _state(_announced(p, stop=99.9, stop0=96.0))
    st, events = _plan(st, _snap(dict(p, stop=100.05)))
    assert [e["kind"] for e in events] == ["stop"]
    assert "безубыток" in ds.stop_text(events[0])


def test_short_stop_moves_down_and_loosening_is_ignored():
    p = _pos(side="short", entry=100.0, stop=104.0)
    st = _state(_announced(p))
    st, events = _plan(st, _snap(dict(p, stop=106.0)))     # против позиции — не объявляем
    assert events == []
    st, events = _plan(st, _snap(dict(p, stop=101.5)))
    assert [e["kind"] for e in events] == ["stop"]


def test_partial_take_is_one_message_without_a_separate_stop_message():
    p = _pos(exit_kind="half1r_be")
    st = _state(_announced(p))
    after = dict(p, stop=100.0, partial={"px": 104.0, "share": 0.5})
    st, events = _plan(st, _snap(after))
    assert [e["kind"] for e in events] == ["partial"]
    _, events = _plan(st, _snap(after))
    assert events == []


def test_signals_state_row_does_not_collide_with_book_rows():
    assert ds.ROW_ID not in de.ROW_IDS.values()
    assert ds.ROW_ID not in (1, 2), "строки 1 и 2 — история сетки"


# ── тексты ───────────────────────────────────────────────────────────────────

def test_vip_entry_has_levels_exit_rule_and_robot_risk_free_teaser_has_no_levels(monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_RISK_BY_TF", "4h:0.2", raising=False)
    p = _pos(entry=43210.5, stop=41830.0)
    vip, free = ds.entry_texts({"kind": "entry", "tf": "4h", "pos": p, "exit_level": 42100.0})
    assert "BTC/USDT · LONG · 4h" in vip
    assert "43 210.5" in vip and "41 830" in vip
    assert "ниже минимума 10 последних свечей" in vip and "42 100" in vip
    assert "0.2% капитала" in vip
    assert "43 210" not in free and "41 830" not in free
    assert "VIP" in free


def test_staged_trailing_exit_is_explained_in_words():
    text = ds.exit_rule_text({"side": "long", "exit_kind": "at10_20_20_10", "n": 20}, "1d")
    assert "+1R стоп в безубыток" in text
    assert "+2R трейлинг 2 ATR" in text
    assert "разворот" in text


def test_exit_texts_carry_result_in_r_and_price_move():
    ev = {"kind": "exit", "tf": "1d", "symbol": "ETH/USDT", "side": "short", "ent": {"entry": 100.0},
          "rec": {"entry": 100.0, "exit": 95.0, "r": 1.25, "reason": "trail_stop",
                  "opened_at": "2026-12-20T00:00:00+00:00", "closed_at": "2026-12-23T04:00:00+00:00"}}
    vip, free = ds.exit_texts(ev)
    assert vip.startswith("✅")
    assert "+1.25R" in vip and "+5.0%" in vip and "трейлинг-стоп" in vip and "3 д 4 ч" in vip
    assert "+1.25R" in free
    loss = dict(ev, rec=dict(ev["rec"], exit=104.0, r=-1.02, reason="stop"))
    vip, _ = ds.exit_texts(loss)
    assert vip.startswith("❌") and "−1.02R" in vip and "−4.0%" in vip


def test_no_cascade_vocabulary_reaches_subscribers():
    p = _pos()
    texts = list(ds.entry_texts({"kind": "entry", "tf": "4h", "pos": p})) + list(ds.exit_texts(
        {"kind": "exit", "tf": "4h", "symbol": "BTC/USDT", "side": "long", "ent": {"entry": 100.0}, "rec": None}))
    for t in texts:
        for word in ("TP1", "TP2", "Класс", "Уверенность", "grade"):
            assert word not in t


# ── доставка ─────────────────────────────────────────────────────────────────

class FakeRouter:
    def __init__(self):
        self.vip, self.free = [], []

    async def publish_vip(self, text, label):
        self.vip.append((label, text))
        return {"ok": True}

    async def publish_free(self, text, label):
        self.free.append((label, text))
        return {"ok": True}


@pytest.fixture
def wired(monkeypatch):
    """Сверка без БД и без книг: реестр и снимок — в памяти."""
    box = {"state": None, "snap": _snap(), "saves": 0, "router": FakeRouter(), "now": NOW}
    monkeypatch.setattr(settings, "DONCHIAN_SIGNALS_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "TELEGRAM_VIP_SIGNALS_CHAT_ID", -1001, raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_TIMEFRAMES", "1d,4h,1h", raising=False)
    monkeypatch.setattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "1d,4h,1h", raising=False)
    monkeypatch.setattr(ds, "SEND_GAP_SEC", 0.0)
    monkeypatch.setattr(ds, "_now", lambda: box["now"])
    monkeypatch.setattr(ds, "load_state", lambda: copy.deepcopy(box["state"]))

    def save(state, sent):
        box["state"] = copy.deepcopy(state)
        box["saves"] += 1

    monkeypatch.setattr(ds, "save_state", save)
    monkeypatch.setattr(ds, "snapshot", lambda extra=(): box["snap"])
    import services.telegram_router as tr

    monkeypatch.setattr(tr, "TelegramRouter", lambda: box["router"])
    return box


def test_sync_sends_entry_once_and_remembers_it(wired):
    wired["now"] = NOW - timedelta(minutes=10)
    asyncio.run(ds.sync())                                # первый запуск: since, тишина
    assert wired["router"].vip == [] and wired["state"]["since"] == wired["now"].isoformat()
    wired["now"] = NOW
    p = _pos(minutes_ago=1)
    wired["snap"] = _snap(p)
    res = asyncio.run(ds.sync())
    assert res["sent"] == 1
    assert [x[0] for x in wired["router"].vip] == ["donchian_entry"]
    assert [x[0] for x in wired["router"].free] == ["donchian_free_entry"]
    asyncio.run(ds.sync())
    assert len(wired["router"].vip) == 1, "повтор сверки не дублирует сигнал"


def test_sync_is_silent_and_keeps_the_registry_when_disabled(wired, monkeypatch):
    monkeypatch.setattr(settings, "DONCHIAN_SIGNALS_ENABLED", False, raising=False)
    wired["snap"] = _snap(_pos())
    assert asyncio.run(ds.sync()) == {"active": False, "reason": "disabled"}
    assert wired["saves"] == 0 and wired["router"].vip == []


def test_sync_without_vip_channel_does_not_touch_the_registry(wired, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_VIP_SIGNALS_CHAT_ID", 0, raising=False)
    wired["snap"] = _snap(_pos())
    assert asyncio.run(ds.sync())["reason"] == "vip_chat_not_configured"
    assert wired["saves"] == 0


def test_stop_and_exit_go_to_vip_and_exit_also_to_free(wired):
    p = _pos(minutes_ago=1)
    wired["state"] = _state(_announced(p))
    wired["snap"] = _snap(dict(p, stop=100.2))
    asyncio.run(ds.sync())
    assert [x[0] for x in wired["router"].vip] == ["donchian_stop"]
    assert wired["router"].free == []
    rec = {"symbol": p["symbol"], "side": "long", "opened_at": p["opened_at"], "entry": 100.0, "exit": 103.0,
           "r": 0.7, "reason": "trail_stop", "closed_at": NOW.isoformat()}
    wired["snap"] = _snap(history={"4h": [rec]})
    asyncio.run(ds.sync())
    assert [x[0] for x in wired["router"].vip] == ["donchian_stop", "donchian_exit"]
    assert [x[0] for x in wired["router"].free] == ["donchian_free_exit"]


def test_the_loop_runs_signals_beside_the_ticks_not_inside_them():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    loop = src[src.index("async def background_donchian_loop"):src.index("async def _donchian_signals_sync")]
    assert "asyncio.create_task(_donchian_signals_sync())" in loop
    assert "donchian_signals_task.done()" in loop, "одна сверка за раз"


# ── отчёты ───────────────────────────────────────────────────────────────────

@pytest.fixture
def report_db(monkeypatch):
    engine = sa.create_engine("sqlite:///:memory:")
    cdb.Base.metadata.create_all(bind=engine, tables=[DonchianTrade.__table__])
    db = sessionmaker(bind=engine)()
    now = datetime.now(timezone.utc)

    def add(tf, symbol, side, mode, r, entry, exit_px, hours_ago, opened_hours_ago, pnl=None, cost=None):
        opened = (now - timedelta(hours=opened_hours_ago)).isoformat()
        closed = (now - timedelta(hours=hours_ago)).isoformat()
        rec = {"tf": tf, "symbol": symbol, "side": side, "mode": mode, "r": r, "entry": entry, "exit": exit_px,
               "reason": "channel_exit", "opened_at": opened, "closed_at": closed, "pnl_usdt": pnl,
               "cost_usdt": cost}
        db.add(DonchianTrade(tf=tf, symbol=symbol, side=side, mode=mode, reason="channel_exit", opened_at=opened,
                             closed_at=closed, r=r, pnl_usdt=pnl, record=rec))

    add("1d", "BTC/USDT", "long", "live", 2.0, 100.0, 110.0, 2, 40, pnl=12.5, cost=0.4)
    add("4h", "ETH/USDT", "short", "live", -1.0, 100.0, 103.0, 3, 10, pnl=-6.0, cost=0.3)
    add("1h", "SOL/USDT", "long", "paper", 0.5, 10.0, 10.2, 5, 6)
    add("1h", "XRP/USDT", "long", "paper", 1.0, 1.0, 1.05, 50, 60)       # вне окна 24ч
    db.commit()
    since = (now - timedelta(hours=20)).isoformat()                      # каналы включены 20ч назад
    monkeypatch.setattr(ds, "_safe_state", lambda: {"since": since, "positions": {}, "counters": {"entry": 2}})
    monkeypatch.setattr(ds, "open_positions", lambda state=None: [
        {"tf": "1d", "symbol": "ADA/USDT", "side": "long", "mode": "live", "entry": 0.5, "stop": 0.45,
         "announced": True},
        {"tf": "4h", "symbol": "DOT/USDT", "side": "short", "mode": "live", "entry": 5.0, "stop": 5.4,
         "announced": False}])
    yield db
    db.close()


def test_summary_counts_r_by_timeframe_and_live_money_separately(report_db):
    from services.report_service import ReportService

    s = ReportService().collect_stats(report_db, 24)
    assert s["closed"] == 3 and s["wins"] == 2 and s["sum_r"] == 1.5
    assert s["by_tf"]["1d"]["sum_r"] == 2.0 and list(s["by_tf"]) == ["1d", "4h", "1h"]
    assert s["live"] == {"closed": 2, "pnl_usdt": 6.5, "costs_usdt": 0.7}
    assert s["best"]["symbol"] == "BTC/USDT" and s["worst"]["symbol"] == "ETH/USDT"
    assert s["best"]["result_pct"] == 10.0 and s["worst"]["result_pct"] == -3.0


def test_public_reports_cover_only_trades_whose_entry_reached_the_channels(report_db):
    from services.report_service import ReportService

    svc = ReportService()
    s = svc.collect_stats(report_db, 24)
    assert s["public"]["closed"] == 2                     # BTC открыт 40ч назад — до каналов
    assert {t["symbol"] for t in s["public"]["trades"]} == {"ETH/USDT", "SOL/USDT"}
    vip = svc._vip_report_text(s)
    assert "BTC/USDT" not in vip
    assert "ADA/USDT" in vip and "DOT/USDT" not in vip     # открытые — только объявленные
    free = svc._free_report_text(s)
    assert "Открыто сейчас: 1" in free and "ADA" not in free and "0.45" not in free
    owner = svc._owner_report_text(s)
    assert "BTC/USDT" in owner and "Live: +6.50 USDT" in owner
    for text in (vip, free, owner):
        assert "Winrate" not in text and "TP" not in text


def test_reports_page_and_router_speak_the_new_summary():
    page = (ROOT.parent / "web" / "app" / "reports" / "page.tsx").read_text(encoding="utf-8")
    for key in ("sum_r", "open_positions", "/reports/signals", "public"):
        assert key in page, key
    assert not re.search(r"\bGradeBadge\b|closeReasonLabel|tp_json|net_rr_tp2", page)
