"""Сигналы Дончиана подписчикам FREE и VIP (#donchian-signals-2026-12-28).

Продуктовый слой продавал сигналы каскада; 28.12 каскад удалён, и владелец
решил перевести каналы на Дончиана. Каналы получают сделки ячеек, которые
идут в деньги: сторона с вердиктом accept по символу (donchian_live.
cell_validated — та же проверка, что пускает вход выше бумаги). Сигнал —
решение стратегии, а не факт исполнения ордера владельца: позиция такой
ячейки, оставшаяся на бумаге из-за конверта или отказа биржи, объявляется так
же (paper = live). Бумажные сделки ячеек без accept — шорты, ext long на 1h,
правило 07.12 без своего вердикта — это сбор доказательств, в каналы они не
идут (#donchian-signals-validated-2026-12-28: первая версия объявляла все
позиции книг, на 1h это ~90% сделок без перевеса).

Как это работает. После прохода цикла Дончиана сверка сравнивает позиции
книг с реестром объявленных (строка grid_state id=40):
* новая позиция → вход: VIP — вход, стоп, правило выхода и риск робота,
  FREE — тизер со ссылкой в бота;
* объявленная позиция пропала из книги → выход: VIP и FREE — результат в R
  и в процентах хода цены; запись берётся из истории книги, иначе из архива
  donchian_trades;
* стоп объявленной позиции сдвинулся на DONCHIAN_SIGNALS_STOP_STEP_R от
  исходного риска или впервые дошёл до безубытка → VIP: новый стоп;
* частичная фиксация (half1r_be, только бумага) → VIP.

Сверка состояния, а не событий тика: выход по стопу, по каналу, ручное
закрытие из дашборда и сверка с биржей видны одинаково, перезапуск сервиса
ничего не теряет.

Что не объявляется:
* позиции, открытые до первого запуска сверки (since в реестре): входа
  подписчики не видели, выход без входа только путает;
* книги вне DONCHIAN_LIVE_TIMEFRAMES: бумажные таймфреймы — проверка
  гипотез, а не то, во что робот вкладывает деньги;
* позиции ячеек без accept (статус unproven) — и их выходы тоже;
* вход старше DONCHIAN_SIGNALS_MAX_ENTRY_AGE_MIN (сервис лежал, каналы были
  не настроены) — догонять старый пробой нельзя; выход такой позиции тоже
  молчит;
* при выключенном DONCHIAN_SIGNALS_ENABLED или без VIP-канала реестр не
  меняется.

Доставка — SignalBroadcaster: каждое сообщение пишется в журнал доставки,
сетевой сбой уходит на повтор воркером доставки.
"""
from __future__ import annotations

import asyncio
import copy
import logging
from collections import Counter
from datetime import datetime, timezone

from core.config import settings
from core.logging import get_logger, log_event

logger = get_logger(__name__)

# grid_state: 1–2 — сетка (история), 3 и 31–35 — книги Дончиана
ROW_ID = 40
HISTORY_KEEP = 300
# пауза между событиями: Telegram режет группу примерно на 20 сообщений в минуту,
# 429 SignalBroadcaster переживает сам; сверка — отдельная задача, торговлю не держит
SEND_GAP_SEC = 1.0

REASON_LABELS = {
    "channel_exit": "выход по каналу",
    "stop": "стоп",
    "stop_be": "стоп в безубытке",
    "trail_stop": "трейлинг-стоп",
    "reverse": "разворот: пробой в обратную сторону",
    "take_profit": "цель",
    "manual": "закрыта вручную",
    "exit_retry": "выход (повтор ордера)",
    "stop_order_failed": "аварийный выход: стоп не встал на бирже",
}

DISCLAIMER = "⚠️ Не финансовая рекомендация. Соблюдайте риск-менеджмент."

_LAST: dict = {"at": None, "result": None, "error": None}


# ── настройки ────────────────────────────────────────────────────────────────

def enabled() -> bool:
    return bool(getattr(settings, "DONCHIAN_SIGNALS_ENABLED", True))


def vip_chat():
    return getattr(settings, "TELEGRAM_VIP_SIGNALS_CHAT_ID", 0) or None


def free_chat():
    return getattr(settings, "TELEGRAM_FREE_SIGNALS_CHAT_ID", 0) or None


def signal_timeframes() -> list[str]:
    """Книги, чьи сделки уходят в каналы: торгующие и допущенные к деньгам."""
    from services import donchian_engine as de

    live = {s.strip() for s in str(getattr(settings, "DONCHIAN_LIVE_TIMEFRAMES", "") or "").split(",")
            if s.strip()}
    return [tf for tf in de.active_timeframes() if tf in live]


def _max_age_min() -> float:
    return float(getattr(settings, "DONCHIAN_SIGNALS_MAX_ENTRY_AGE_MIN", 60.0) or 60.0)


def _step_r() -> float:
    return float(getattr(settings, "DONCHIAN_SIGNALS_STOP_STEP_R", 0.5) or 0.5)


# ── форматирование ───────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def key_of(tf: str, symbol: str, opened_at) -> str:
    return f"{tf}|{symbol}|{opened_at}"


def fmt_px(v) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "—"
    a = abs(x)
    if a >= 1000:
        s = f"{x:,.1f}"
    elif a >= 100:
        s = f"{x:,.2f}"
    elif a >= 1:
        s = f"{x:,.4f}"
    elif a >= 0.01:
        s = f"{x:.5f}"
    else:
        s = f"{x:.8f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", " ")


def _signed(v: float, digits: int, suffix: str) -> str:
    return f"{v:+.{digits}f}{suffix}".replace("-", "−")


def fmt_r(v) -> str:
    try:
        return _signed(float(v), 2, "R")
    except (TypeError, ValueError):
        return "—"


def fmt_pct(v) -> str:
    try:
        return _signed(float(v), 1, "%")
    except (TypeError, ValueError):
        return "—"


def move_pct(side, entry, exit_px) -> float | None:
    """Ход цены от входа до выхода в сторону позиции, % (без издержек)."""
    try:
        e, x = float(entry), float(exit_px)
    except (TypeError, ValueError):
        return None
    if e <= 0:
        return None
    return (x - e) / e * 100.0 * (1.0 if side == "long" else -1.0)


def reason_label(reason) -> str:
    r = str(reason or "")
    return REASON_LABELS.get(r, r or "—")


def hold_text(opened_at, closed_at) -> str:
    a, b = _parse(opened_at), _parse(closed_at)
    if not a or not b or b < a:
        return "—"
    m = int((b - a).total_seconds() // 60)
    d, rest = divmod(m, 1440)
    h, mi = divmod(rest, 60)
    if d:
        return f"{d} д {h} ч"
    if h:
        return f"{h} ч {mi} мин"
    return f"{mi} мин"


def title(tf: str, symbol: str, side: str) -> str:
    return f"{symbol} · {str(side).upper()} · {tf}"


def _emoji(side) -> str:
    return "🟢" if side == "long" else "🔴"


def _result_mark(r) -> str:
    try:
        x = float(r)
    except (TypeError, ValueError):
        return "⚪"
    return "✅" if x > 0.05 else "❌" if x < -0.05 else "⚪"


def exit_rule_text(pos: dict, tf: str, level=None) -> str:
    """Как выходим — словами, по выходу самой позиции."""
    from services import donchian_engine as de

    kind = str(pos.get("exit_kind") or "channel")
    n = int(pos.get("n") or getattr(settings, "DONCHIAN_ENTRY_N", 20))
    reverse = f"пробой канала {n} свечей {tf} в обратную сторону — выход и разворот"
    at = de.parse_atrail(kind)
    if at:
        steps = []
        if at["be_r"] > 0:
            steps.append(f"с +{at['be_r']:g}R стоп в безубыток")
        steps.append(f"с +{at['act_r']:g}R трейлинг {at['k']:g} ATR от экстремума")
        steps.append(f"с +{at['tight_r']:g}R — {at['tight_k']:g} ATR")
        return "стоп подтягивается за ценой: " + ", ".join(steps) + f"; {reverse}"
    k = de.trail_mult(kind)
    if k is not None:
        return f"трейлинг-стоп {k:g} ATR от экстремума; {reverse}"
    if kind == "tp2r":
        return f"цель +{de.TP_R:g}R целиком"
    if kind == "half1r_be":
        return f"половина на +{de.PARTIAL_R:g}R, остаток — стоп в безубыток и выход по каналу"
    m = int(pos.get("exit_n") or getattr(settings, "DONCHIAN_EXIT_N", 10))
    edge = "ниже минимума" if pos.get("side") == "long" else "выше максимума"
    text = f"закрытие свечи {tf} {edge} {m} последних свечей"
    if level:
        text += f" (сейчас {fmt_px(level)})"
    return text


def entry_texts(ev: dict) -> tuple[str, str]:
    from services import donchian_engine as de
    from services.telegram_router import vip_cta

    pos, tf = ev["pos"], ev["tf"]
    side, sym = pos["side"], pos["symbol"]
    entry, stop = float(pos["entry"]), float(pos["stop"])
    dist_pct = abs(entry - stop) / entry * 100.0 if entry else None
    stop_line = fmt_px(stop) + (f" ({dist_pct:.1f}% от входа)" if dist_pct is not None else "")
    vip = (
        f"{_emoji(side)} Новый сигнал · {title(tf, sym, side)}\n\n"
        f"Вход: {fmt_px(entry)} (по рынку)\n"
        f"Стоп: {stop_line}\n"
        f"Выход: {exit_rule_text(pos, tf, ev.get('exit_level'))}.\n"
        f"Риск робота: {de.risk_pct_for(tf):g}% капитала на сделку.\n\n"
        f"{DISCLAIMER}"
    )
    free = (
        f"{_emoji(side)} Новый сигнал · {title(tf, sym, side)}\n\n"
        f"Вход, стоп и сопровождение до выхода — в VIP.\n"
        f"{vip_cta('👉 Полный сигнал и VIP-доступ')}"
    )
    return vip, free


def exit_texts(ev: dict) -> tuple[str, str]:
    from services.telegram_router import vip_cta

    ent, rec = ev.get("ent") or {}, ev.get("rec") or {}
    tf, sym, side = ev["tf"], ev["symbol"], ev["side"]
    head = f"Закрыта · {title(tf, sym, side)}"
    if rec:
        r = rec.get("r")
        pct = move_pct(side, rec.get("entry", ent.get("entry")), rec.get("exit"))
        mark = _result_mark(r)
        vip = (
            f"{mark} {head}\n\n"
            f"Вход {fmt_px(rec.get('entry', ent.get('entry')))} → выход {fmt_px(rec.get('exit'))} ({fmt_pct(pct)})\n"
            f"Результат: {fmt_r(r)} · {reason_label(rec.get('reason'))}\n"
            f"В сделке: {hold_text(rec.get('opened_at'), rec.get('closed_at'))}"
        )
        free_head = f"{mark} {head}: {fmt_r(r)} ({fmt_pct(pct)})"
    else:
        vip = f"⚪ {head}\n\nПозиция закрыта роботом, результат — в отчёте."
        free_head = f"⚪ {head}"
    free = f"{free_head}\n\n{vip_cta('👉 Входы, стопы и сопровождение — в VIP')}"
    return vip, free


def stop_text(ev: dict) -> str:
    ent = ev["ent"]
    side = ev["side"]
    sign = 1.0 if side == "long" else -1.0
    entry = float(ent["entry"])
    dist0 = float(ent.get("stop_dist") or 0.0)
    new, old = float(ev["new"]), float(ev["old"])
    locked = (new - entry) * sign / dist0 if dist0 > 0 else None
    if locked is not None and 0.0 <= locked < 0.1:
        tag = "безубыток"
    elif locked is not None and locked >= 0.1:
        tag = f"фиксирует {fmt_r(locked)}"
    else:
        tag = "подтянут"
    return (f"🔒 Стоп перенесён · {title(ev['tf'], ev['symbol'], side)}\n\n"
            f"{fmt_px(old)} → {fmt_px(new)} ({tag})")


def partial_text(ev: dict) -> str:
    pos = ev["pos"]
    part = pos.get("partial") or {}
    return (f"💰 Частичная фиксация · {title(ev['tf'], ev['symbol'], ev['side'])}\n\n"
            f"Половина закрыта по {fmt_px(part.get('px'))}, стоп остатка — в безубыток "
            f"{fmt_px(pos.get('stop'))}.")


# ── сверка (чистая функция: реестр + снимок книг → новый реестр и события) ──

def _entry_record(pos: dict, status: str, now: datetime) -> dict:
    entry, stop = float(pos["entry"]), float(pos["stop"])
    return {"tf": pos["tf"], "symbol": pos["symbol"], "side": pos["side"],
            "opened_at": pos.get("opened_at"), "status": status, "mode": pos.get("mode"),
            "entry": entry, "stop0": stop, "stop": stop,
            "stop_dist": float(pos.get("stop_dist") or abs(entry - stop)),
            "be": False, "partial": bool(pos.get("partial")), "registered_at": now.isoformat()}


def _exit_level(pos: dict, snap: dict):
    if pos.get("exit_level"):
        return pos["exit_level"]
    w = ((snap.get("watch") or {}).get(pos["tf"]) or {}).get(pos["symbol"]) or {}
    return w.get("next_exit_low") if pos.get("side") == "long" else w.get("next_exit_high")


def _find_close(ent: dict, snap: dict) -> dict | None:
    for rec in reversed((snap.get("history") or {}).get(ent["tf"]) or []):
        if rec.get("symbol") == ent["symbol"] and str(rec.get("opened_at")) == str(ent.get("opened_at")):
            return rec
    return None


def _stop_event(key: str, pos: dict, ent: dict, step_r: float) -> dict | None:
    side = ent["side"]
    sign = 1.0 if side == "long" else -1.0
    old, new = float(ent["stop"]), float(pos["stop"])
    gain = (new - old) * sign
    if gain <= 0:
        return None
    dist0 = float(ent.get("stop_dist") or 0.0) or abs(float(ent["entry"]) - float(ent["stop0"]))
    be_now = (new - float(ent["entry"])) * sign >= 0
    if not ((dist0 > 0 and gain >= step_r * dist0) or (be_now and not ent.get("be"))):
        return None
    ent["stop"] = new
    ent["be"] = bool(ent.get("be")) or be_now
    return {"kind": "stop", "key": key, "tf": ent["tf"], "symbol": ent["symbol"], "side": side,
            "pos": pos, "ent": dict(ent), "old": old, "new": new}


def plan(state: dict | None, snap: dict, *, now: datetime, tfs, max_age_min: float,
         step_r: float) -> tuple[dict, list[dict]]:
    """Реестр + снимок позиций книг → (новый реестр, события). Порядок событий:
    выходы, входы, сопровождение — разворот читается «закрыли, открыли»."""
    first = state is None
    st = ({"version": 1, "since": now.isoformat(), "positions": {}, "counters": {}} if first
          else copy.deepcopy(state))
    st.setdefault("positions", {})
    st.setdefault("counters", {})
    since = _parse(st.get("since")) or now
    reg = st["positions"]
    current = snap.get("positions") or {}
    tfs = set(tfs or ())
    exits, entries, updates = [], [], []

    for key in list(reg):
        if key in current:
            continue
        ent = reg.pop(key)
        if ent.get("status") == "announced":
            exits.append({"kind": "exit", "key": key, "tf": ent["tf"], "symbol": ent["symbol"],
                          "side": ent["side"], "ent": ent, "rec": _find_close(ent, snap)})

    for key, pos in current.items():
        ent = reg.get(key)
        if ent is None:
            opened = _parse(pos.get("opened_at"))
            if first or opened is None or opened < since:
                status = "pre"
            elif pos["tf"] not in tfs:
                status = "skipped"
            elif not pos.get("validated"):
                status = "unproven"
            elif (now - opened).total_seconds() / 60.0 > max_age_min:
                status = "stale"
            else:
                status = "announced"
            reg[key] = _entry_record(pos, status, now)
            if status == "announced":
                entries.append({"kind": "entry", "key": key, "tf": pos["tf"], "symbol": pos["symbol"],
                                "side": pos["side"], "pos": pos, "exit_level": _exit_level(pos, snap)})
            continue
        if ent.get("status") != "announced":
            continue
        if pos.get("partial") and not ent.get("partial"):
            # стоп остатка уже в безубытке — отдельного сообщения о стопе не нужно
            ent["partial"], ent["be"], ent["stop"] = True, True, float(pos["stop"])
            updates.append({"kind": "partial", "key": key, "tf": ent["tf"], "symbol": ent["symbol"],
                            "side": ent["side"], "pos": pos})
            continue
        ev = _stop_event(key, pos, ent, step_r)
        if ev:
            updates.append(ev)

    events = exits + entries + updates
    for ev in events:
        st["counters"][ev["kind"]] = int(st["counters"].get(ev["kind"], 0)) + 1
    return st, events


# ── состояние: строка grid_state id=40 ───────────────────────────────────────

def load_state() -> dict | None:
    from core.db import SessionLocal
    from models.grid_state import GridState as Row

    db = SessionLocal()
    try:
        row = db.get(Row, ROW_ID)
        if row is None or not row.cycles:
            return None
        return dict(row.cycles)
    finally:
        db.close()


def save_state(state: dict, sent: list[dict]) -> None:
    from core.db import SessionLocal
    from models.grid_state import GridState as Row

    db = SessionLocal()
    try:
        row = db.get(Row, ROW_ID)
        if row is None:
            row = Row(id=ROW_ID, enabled=True)
            db.add(row)
        row.cycles = copy.deepcopy(state)
        if sent:
            row.history = (list(row.history or []) + list(sent))[-HISTORY_KEEP:]
        row.closed_count = int((state.get("counters") or {}).get("exit", 0))
        db.commit()
    finally:
        db.close()


def recent_events(limit: int = 100) -> list[dict]:
    try:
        from core.db import SessionLocal
        from models.grid_state import GridState as Row

        db = SessionLocal()
        try:
            row = db.get(Row, ROW_ID)
            items = list(row.history or []) if row is not None else []
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — нет БД: пустой журнал
        items = []
    return list(reversed(items))[: max(1, int(limit))]


def _safe_state() -> dict | None:
    try:
        return load_state()
    except Exception:  # noqa: BLE001
        return None


# ── снимок книг ──────────────────────────────────────────────────────────────

def snapshot(extra_tfs=()) -> dict:
    """Позиции, история и уровни каналов книг — копией под замком движка
    (тик идёт в потоке и держит тот же замок)."""
    from services import donchian_engine as de

    books = {}
    for tf in list(de.active_timeframes()) + [t for t in extra_tfs if t]:
        if tf in de.TF_MS and tf not in books:
            books[tf] = de.get_book(tf)
    for book in de.loaded_books():
        books.setdefault(book.tf, book)
    out: dict = {"positions": {}, "history": {}, "watch": {}}
    with de._LOCK:
        for tf, book in books.items():
            for sym, p in (book.positions or {}).items():
                pos = dict(p)
                pos["tf"] = tf
                pos.setdefault("symbol", sym)
                pos["validated"] = _validated(book, sym, p.get("side"))
                out["positions"][key_of(tf, sym, p.get("opened_at"))] = pos
            out["history"][tf] = [dict(r) for r in list(book.history or [])[-300:]]
            out["watch"][tf] = {s: dict(w) for s, w in (book.watch or {}).items()}
    return out


def _validated(book, symbol: str, side) -> bool:
    """Ячейка стороны прошла проверку по символу — идёт в деньги. Сбой
    проверки — не объявлять: лишний сигнал хуже пропущенного."""
    try:
        from services import donchian_live as dl

        return bool(dl.cell_validated(book, symbol, side))
    except Exception:  # noqa: BLE001
        return False


def _archive_lookup(ent: dict) -> dict | None:
    try:
        from core.db import SessionLocal
        from models.donchian_trade import DonchianTrade

        db = SessionLocal()
        try:
            row = (db.query(DonchianTrade)
                   .filter(DonchianTrade.tf == ent["tf"], DonchianTrade.symbol == ent["symbol"],
                           DonchianTrade.opened_at == str(ent.get("opened_at"))[:40])
                   .order_by(DonchianTrade.id.desc()).first())
            return dict(row.record or {}) if row is not None else None
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        return None


def open_positions(state: dict | None = None) -> list[dict]:
    """Открытые позиции книг для отчётов: в каналах ли, где стоп, ≈R сейчас."""
    reg = ((state if state is not None else _safe_state()) or {}).get("positions") or {}
    try:
        snap = snapshot([e.get("tf") for e in reg.values()])
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for key, p in snap["positions"].items():
        try:
            entry, stop = float(p["entry"]), float(p["stop"])
        except (KeyError, TypeError, ValueError):
            continue
        sign = 1.0 if p.get("side") == "long" else -1.0
        dist0 = float(p.get("stop_dist") or abs(entry - stop))
        mark = p.get("mark")
        r_now = None
        if mark is not None and dist0 > 0:
            r_now = round((float(mark) - entry) * sign / dist0, 2)
        ent = reg.get(key) or {}
        rows.append({"tf": p["tf"], "symbol": p.get("symbol"), "side": p.get("side"), "mode": p.get("mode"),
                     "entry": entry, "stop": stop, "mark": mark, "opened_at": p.get("opened_at"),
                     "exit_kind": p.get("exit_kind"), "r_now": r_now,
                     "signal_status": ent.get("status"), "announced": ent.get("status") == "announced"})
    rows.sort(key=lambda r: str(r.get("opened_at") or ""), reverse=True)
    return rows


def status(state: dict | None = None) -> dict:
    st = state if state is not None else _safe_state()
    positions = (st or {}).get("positions") or {}
    by_status = Counter(str(e.get("status")) for e in positions.values())
    return {"enabled": enabled(), "vip_configured": bool(vip_chat()), "free_configured": bool(free_chat()),
            "timeframes": signal_timeframes(), "since": (st or {}).get("since"),
            "counters": dict((st or {}).get("counters") or {}), "positions": dict(by_status),
            "last_sync": dict(_LAST)}


# ── доставка ─────────────────────────────────────────────────────────────────

def _prepare() -> tuple[dict | None, dict, list[dict]]:
    loaded = load_state()
    extra = [e.get("tf") for e in ((loaded or {}).get("positions") or {}).values()]
    snap = snapshot(extra)
    st, events = plan(loaded, snap, now=_now(), tfs=signal_timeframes(),
                      max_age_min=_max_age_min(), step_r=_step_r())
    for ev in events:
        if ev["kind"] == "exit" and not ev.get("rec"):
            ev["rec"] = _archive_lookup(ev["ent"])
    return loaded, st, events


async def _deliver(router, ev: dict) -> dict:
    kind = ev["kind"]
    if kind == "entry":
        vip, free = entry_texts(ev)
    elif kind == "exit":
        vip, free = exit_texts(ev)
    elif kind == "stop":
        vip, free = stop_text(ev), None
    else:
        vip, free = partial_text(ev), None
    v = await router.publish_vip(vip, f"donchian_{kind}")
    f = await router.publish_free(free, f"donchian_free_{kind}") if free else None
    rec = ev.get("rec") or {}
    price = (ev["pos"].get("entry") if kind == "entry" else rec.get("exit") if kind == "exit"
             else ev.get("new") if kind == "stop" else (ev["pos"].get("partial") or {}).get("px"))
    return {"at": _now().isoformat(), "kind": kind, "tf": ev["tf"], "symbol": ev["symbol"], "side": ev["side"],
            "price": price, "r": rec.get("r") if kind == "exit" else None,
            "reason": rec.get("reason") if kind == "exit" else None,
            "vip_ok": bool(v and v.get("ok")),
            "free_ok": None if f is None or f.get("skipped") else bool(f.get("ok"))}


def _remember(result: dict, error: str | None = None) -> dict:
    _LAST.update({"at": _now().isoformat(), "result": result, "error": error})
    return result


async def sync() -> dict:
    """Один проход сверки. Ошибка не роняет цикл: она в результате и в логе."""
    if not enabled():
        return _remember({"active": False, "reason": "disabled"})
    if not vip_chat():
        return _remember({"active": False, "reason": "vip_chat_not_configured"})
    try:
        loaded, st, events = await asyncio.to_thread(_prepare)
        sent: list[dict] = []
        if events:
            from services.telegram_router import TelegramRouter

            router = TelegramRouter()
            for i, ev in enumerate(events):
                if i:
                    await asyncio.sleep(SEND_GAP_SEC)
                sent.append(await _deliver(router, ev))
        if sent or st != loaded:
            await asyncio.to_thread(save_state, st, sent)
        result = {"active": True, "sent": len(sent), "kinds": dict(Counter(e["kind"] for e in sent))}
        if sent:
            log_event(logger, logging.INFO, "donchian_signals_sent", **result["kinds"])
        return _remember(result)
    except Exception as exc:  # noqa: BLE001
        log_event(logger, logging.ERROR, "donchian_signals_error", error_type=type(exc).__name__,
                  error=str(exc)[:300])
        return _remember({"active": True, "sent": 0, "error": type(exc).__name__},
                         error=f"{type(exc).__name__}: {str(exc)[:200]}")
