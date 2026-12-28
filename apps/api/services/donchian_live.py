"""Дончиан в live: конверт капитала, исполнение, правило перехода
(#donchian-live-2026-12-10).

Зачем отдельный контур. Внутридневной каскад остаётся песочницей на бумаге:
его перевес не доказан (10.12: 1430 сделок, −0.12R; гейт live — нижняя
граница 95% ожидания > 0). Дончиан 20/10 на дневках — единственное правило с
доказанным перевесом (07.12: 2020–2026, правило − случайный вход +0.52 /
+0.45R по половинам). Гейт на сотни сделок рассчитан на внутридневной поток и
для дневки (десятки сделок в год) не наберётся годами; риск live у Дончиана —
исполнение, а не перевес. Поэтому у него своё правило перехода.

Правило перехода — все пункты, иначе позиция открывается в dry_run:
  1. владелец: DONCHIAN_EXECUTION_MODE=live, DONCHIAN_LIVE_ENABLED=true,
     таймфрейм в DONCHIAN_LIVE_TIMEFRAMES;
  2. перевес: у ячейки (таймфрейм, группа символов, вариант правила) сохранён
     вердикт accept заранее заданной проверки (services/donchian_tf_test.py)
     с теми же параметрами правила, и символ был в замере. Символ из ячейки
     без accept — только бумага (так ext, 09.12 и 10.12: reject); символ без
     истории в замере (монета моложе 150 баров) — тоже: перевес на нём не мерили;
  3. исполнение: ≥ DONCHIAN_LIVE_MIN_DRY_RUN_ENTRIES входов dry_run с
     капиталом, прочитанным с биржи, без «биржа отклонила бы»; последний —
     чистый;
  4. риск ≤ DONCHIAN_LIVE_MAX_RISK_PCT, плечо ≤ LIVE_MAX_LEVERAGE, конверт > 0,
     свопы включены, биржа OKX;
  5. kill switch владельца выключен, книга не остановлена правилами ниже.

Остановка live (новые входы → dry_run, открытые позиции ведутся до выхода):
  • DONCHIAN_LIVE_MAX_ORDER_FAILURES отказов ордеров подряд;
  • после DONCHIAN_LIVE_GAP_MIN_TRADES сделок средний разрыв «live − бумажный
    двойник» хуже −DONCHIAN_LIVE_MAX_EXECUTION_GAP_R: исполнение съедает перевес;
  • просадка live-счёта книги ≥ DONCHIAN_LIVE_MAX_DRAWDOWN_PCT от пика —
    глубже худшей просадки бэктеста при риске 1% (−53%): правило ведёт себя
    вне проверенного;
  • стоп на бирже не встал после повтора — позиция закрывается сразу.
Снять остановку — POST /donchian/live/clear-halt?tf=… (владелец).

Капитал. Конверт Дончиана — DONCHIAN_ENVELOPE_PCT капитала робота на бирже
(свободные USDT + маржа и нереализованный результат live-позиций Дончиана +
маржа live-сделок направленного контура, если он в live). Конверт делится
поровну между таймфреймами с исполнением выше бумаги: у каждой книги свой
бэктест и свой капитал. Риск сделки — DONCHIAN_RISK_PCT от доли книги;
номинал книги ≤ DONCHIAN_MAX_LEVERAGE × доля (как в бэктесте); маржа всех
позиций Дончиана того же режима ≤ конверта.

Маржа — DONCHIAN_MARGIN_MODE (isolated). Плечо позиции — наибольшее, при
котором ликвидация дальше стопа с запасом: 1/плечо ≥ DONCHIAN_LIQ_BUFFER_STOPS
× стоп + DONCHIAN_LIQ_MMR_PCT. При 10× изолированная позиция ликвидируется в
~9.5% от входа, а стоп 2 ATR дневки у альтов 8–15%: позиция умирала бы
ликвидацией раньше стопа. С таким плечом убыток позиции ограничен её маржой,
а маржа всех позиций — конвертом.

Стоп — на бирже, на уровне стопа книги (условный рыночный): исполнение
повторяет бэктест в ту же минуту, а не при проверке свечей раз в 5 минут.
Свечная проверка остаётся страховкой. (#donchian-atrail-2026-12-16) Выход
стопом за ценой (трейлинг, ступенчатый с безубытком) в live разрешён: книга
подтянула стоп — update_live_stop ставит новый стоп на бирже и снимает старый. Ордера Дончиана помечены
(purpose dch…): сверка направленного контура их узнаёт и не считает сиротами.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone

from core.config import settings
from core.logging import get_logger, log_event

logger = get_logger(__name__)

MODES = ("paper", "dry_run", "live")
PURPOSE_ENTRY, PURPOSE_EXIT, PURPOSE_STOP = "dchin", "dchout", "dchsl"


def _cfg(name: str, default):
    return getattr(settings, name, default)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _split(raw) -> list[str]:
    return [s.strip() for s in str(raw or "").split(",") if s.strip()]


def _executor():
    from services.live_executor import LIVE_EXECUTOR

    return LIVE_EXECUTOR


def swap_symbol(symbol: str) -> str:
    from services.market_routing import _swap_symbol

    return _swap_symbol(symbol)


def margin_mode() -> str:
    return str(_cfg("DONCHIAN_MARGIN_MODE", "isolated") or "isolated").lower().strip()


# ── режимы ──────────────────────────────────────────────────────────────────

def configured_mode(tf: str) -> str:
    """Режим, заданный владельцем книге: paper | dry_run | live."""
    mode = str(_cfg("DONCHIAN_EXECUTION_MODE", "paper") or "paper").lower().strip()
    if mode not in MODES or not bool(_cfg("DONCHIAN_ENABLED", True)):
        return "paper"
    if mode != "paper" and tf not in _split(_cfg("DONCHIAN_LIVE_TIMEFRAMES", "1d")):
        return "paper"
    return mode


def live_timeframes() -> list[str]:
    """Таймфреймы с исполнением выше бумаги — делят конверт поровну."""
    from services.donchian_engine import active_timeframes

    return [tf for tf in active_timeframes() if configured_mode(tf) != "paper"]


REF_RULE = "rule_0712"


def rule_side_verdict(book, group: str, side: str) -> str | None:
    """(#donchian-sides-money-2026-12-17) Вердикт стороны у опорной клетки
    правила 07.12 в последнем подборе книги с текущей сеткой — если клетка ровно
    то правило, которым торгует книга (вариант без фильтра, вход по закрытию,
    выход по каналу, те же каналы, ATR и стоп). Иначе None: замера этой стороны
    нет."""
    from services import donchian_tf_test as tt
    from services import htf_trend_test as H
    from services.donchian_engine import WFO_GRID_ID, cell_key, exit_n_of, parse_params, rule_params

    if getattr(book, "cell_key", None) != cell_key("none", "close", "channel"):
        return None
    w = (getattr(book, "wfo", None) or {}).get(group) or {}
    if w.get("grid") != WFO_GRID_ID:
        return None
    ref = (w.get("refs") or {}).get(REF_RULE) or {}
    p = parse_params(ref.get("cell"))
    if p is None or p["exit"] != "channel" or p["ema"] or p["adx"] or p["chop"]:
        return None
    want = {"entry_n": int(p["n"]), "exit_n": int(exit_n_of(p["n"])), "atr_n": int(tt.ATR_N),
            "stop_atr": float(H.STOP_ATR)}
    if rule_params() != want:
        return None
    return ((ref.get(side) or {}).get("verdict") or {}).get("verdict")


def _accepted_cells(book) -> dict[tuple[str, str], list[str]]:
    """(группа, сторона) → символы, на которых ячейка, которой торгует эта
    сторона, прошла проверку с теми же параметрами правила. Сторона на
    настройках подбора — ячейка wfo_long / wfo_short (#donchian-wfo-2026-12-16),
    иначе — вариант книги (правило 07.12, обе стороны одной ячейкой). Запись без
    списка символов (формат до вечера 10.12) не считается: неизвестно, на чём
    она измерена.

    (#donchian-sides-money-2026-12-17) Вердикт правила 07.12 — один на обе
    стороны, а по отдельности стороны ведут себя по-разному (D1 base, подбор
    16.12: лонг accept, шорт reject, +0.05R). Поэтому сторона на правиле 07.12
    идёт выше бумаги, только если и её собственный вердикт у опорной клетки
    подбора — accept (rule_side_verdict); без такого замера сторона торгует на
    бумаге."""
    from services.donchian_engine import cell_rule

    out: dict[tuple[str, str], list[str]] = {}
    for group, by_variant in (book.validation or {}).items():
        for side in ("long", "short"):
            key = book.cell_key_for(group, side) if hasattr(book, "cell_key_for") else book.cell_key
            v = (by_variant or {}).get(key) or {}
            if not (v.get("verdict") == "accept" and v.get("rule") == cell_rule(key) and v.get("symbols")):
                continue
            if not str(key).startswith("wfo_") and rule_side_verdict(book, group, side) != "accept":
                continue
            out[(group, side)] = list(v["symbols"])
    return out


def _accepted(book) -> dict[str, list[str]]:
    """Группа → символы, у которых хотя бы одна сторона прошла проверку."""
    out: dict[str, list[str]] = {}
    for (group, _side), syms in _accepted_cells(book).items():
        out[group] = sorted(set(out.get(group, [])) | set(syms))
    return out


def validated_groups(book) -> list[str]:
    return sorted(_accepted(book))


def cell_validated(book, symbol: str, side: str | None = None) -> bool:
    from services.donchian_engine import _group

    cells = _accepted_cells(book)
    group = _group(symbol)
    return any(symbol in (cells.get((group, sd)) or []) for sd in ((side,) if side else ("long", "short")))


def _dry_run_evidence(book) -> dict:
    need = int(_cfg("DONCHIAN_LIVE_MIN_DRY_RUN_ENTRIES", 3))
    rows = [r for r in (book.live_state.get("dry_run") or []) if r.get("kind") == "entry"]
    clean = [r for r in rows if not r.get("would_reject") and r.get("sizing_source") == "exchange"]
    last = rows[-1] if rows else None
    ok = len(clean) >= need and last is not None and not last.get("would_reject")
    return {"need": need, "clean": len(clean), "total": len(rows), "last": last, "ok": ok}


def _kill_switch_on() -> bool | None:
    """Kill switch владельца (bot.config_json). None — прочитать не удалось."""
    try:
        from core.db import SessionLocal
        from models.bot import Bot

        db = SessionLocal()
        try:
            bot = db.query(Bot).first()
            return bool((bot.config_json or {}).get("kill_switch_enabled")) if bot is not None else False
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        return None


def live_blockers(book) -> list[str]:
    """Что мешает книге открывать позиции реальными деньгами (пусто — ничего)."""
    out: list[str] = []
    if not bool(_cfg("DONCHIAN_LIVE_ENABLED", False)):
        out.append("DONCHIAN_LIVE_ENABLED=false — владелец не разрешил live")
    from services.donchian_engine import risk_pct_for

    risk, risk_cap = risk_pct_for(book.tf), float(_cfg("DONCHIAN_LIVE_MAX_RISK_PCT", 1.0))
    if risk > risk_cap:
        out.append(f"риск {risk:g}% выше потолка live {risk_cap:g}% (DONCHIAN_LIVE_MAX_RISK_PCT)")
    lev, lev_cap = float(_cfg("DONCHIAN_MAX_LEVERAGE", 10.0)), float(_cfg("LIVE_MAX_LEVERAGE", 5.0))
    if lev > lev_cap:
        out.append(f"DONCHIAN_MAX_LEVERAGE {lev:g} выше LIVE_MAX_LEVERAGE {lev_cap:g}")
    if float(_cfg("DONCHIAN_ENVELOPE_PCT", 0.0) or 0.0) <= 0:
        out.append("конверт Дончиана 0% (DONCHIAN_ENVELOPE_PCT)")
    if not bool(_cfg("ENABLE_FUTURES", False)):
        out.append("ENABLE_FUTURES=false — свопы выключены")
    if str(getattr(settings, "active_exchange", "okx") or "").lower() != "okx":
        out.append("live Дончиана сделан и проверен только для OKX")
    from services.donchian_engine import live_exit_ok

    kinds = {book.exit_kind}
    if hasattr(book, "exit_kind_for"):
        kinds |= {book.exit_kind_for(g, sd) for g in ("base", "ext") for sd in ("long", "short")}
    for kind in sorted(k for k in kinds if not live_exit_ok(k)):
        # (#donchian-exits-2026-12-11) цель и частичная фиксация живут в тике
        # книги; на бирже их нет — в live такая книга не идёт. Стоп за ценой
        # (трейлинг, ступенчатый) переставляется на бирже — разрешён (16.12).
        out.append(f"выход {kind} в live пока не поддержан — только бумага и dry_run")
    if not validated_groups(book):
        out.append(f"нет ячейки с вердиктом accept — запусти /analytics/donchian-tf-test?tf={book.tf}"
                   f"&refresh=true")
    ev = _dry_run_evidence(book)
    if not ev["ok"]:
        tail = ", последний отклонён" if ev["last"] and ev["last"].get("would_reject") else ""
        out.append(f"dry_run: чистых входов {ev['clean']}/{ev['need']}{tail}")
    halt_state = book.live_state.get("halt")
    if halt_state:
        out.append(f"остановлено: {halt_state.get('reason')} — {halt_state.get('detail') or ''}".strip(" —"))
    ks = _kill_switch_on()
    if ks is None:
        out.append("kill switch не прочитан (нет БД)")
    elif ks:
        out.append("kill switch владельца включён")
    # (#money-envelopes-2026-12-28) доля Дончиана должна помещаться в 100% капитала
    # рядом с контурами, которые уже держат деньги; выходы это не трогает
    money = _money_block()
    if money:
        out.append(money)
    return out


_MONEY_CACHE: dict = {}
_MONEY_TTL_SEC = 30.0


def _money_block() -> str | None:
    """Почему Дончиан не может открыть позицию реальными деньгами по конвертам
    (#money-envelopes-2026-12-28). live_blockers зовётся на каждом тике каждой
    книги, а план конвертов читает БД, поэтому ответ живёт 30 с: порядок
    распределения постоянный, и за это время перерасход не возникнет — контур,
    который не помещается, не откроется и деньги не займёт."""
    import time

    now = time.monotonic()
    hit = _MONEY_CACHE.get("value")
    if hit is not None and now - hit[0] < _MONEY_TTL_SEC:
        return hit[1]
    try:
        from services import capital_envelopes

        value = capital_envelopes.money_block(capital_envelopes.DONCHIAN)
    except Exception as exc:  # noqa: BLE001 — неизвестно → деньгами не открываем
        value = f"конверты капитала не посчитаны: {type(exc).__name__}"
    _MONEY_CACHE["value"] = (now, value)
    return value


def entry_mode(book, symbol: str, side: str | None = None) -> str:
    """Режим новой позиции по символу (и стороне: у сторон могут быть разные
    ячейки проверки — настройки подбора)."""
    mode = configured_mode(book.tf)
    if mode == "paper" or not cell_validated(book, symbol, side):
        return "paper"
    if mode == "dry_run":
        return "dry_run"
    return "dry_run" if live_blockers(book) else "live"


def effective_mode(book) -> tuple[str, list[str]]:
    """(режим книги для ячеек с перевесом, блокеры перехода в live)."""
    mode = configured_mode(book.tf)
    if mode == "paper":
        return "paper", []
    blockers = live_blockers(book)
    if mode == "dry_run":
        return "dry_run", blockers
    return ("dry_run" if blockers else "live"), blockers


# ── капитал ─────────────────────────────────────────────────────────────────

def _position_margin(p: dict) -> float:
    return float(p.get("notional") or 0.0) / max(float(p.get("lev") or 1.0), 1.0)


def _book_states() -> list[dict]:
    """Позиции всех книг: книги этого процесса — из памяти (свежее строки),
    остальные — из БД. Ошибка БД — исключение: вызывающий решает, что значит
    «неизвестно»."""
    from services.donchian_engine import ROW_IDS, TIMEFRAMES, loaded_books

    loaded = {b.tf: b for b in loaded_books()}
    out = [{"tf": tf, "positions": dict(b.positions)} for tf, b in loaded.items()]
    missing = [tf for tf in TIMEFRAMES if tf not in loaded]
    if missing:
        from core.db import SessionLocal
        from models.grid_state import GridState as Row

        db = SessionLocal()
        try:
            for tf in missing:
                row = db.get(Row, ROW_IDS[tf])
                if row is not None:
                    out.append({"tf": tf, "positions": dict((row.cycles or {}).get("positions") or {})})
        finally:
            db.close()
    return out


def holds_live_positions() -> bool:
    return any(str(p.get("mode")) == "live" for st in _book_states() for p in st["positions"].values())


def live_margin_usdt() -> float:
    return round(sum(_position_margin(p) for st in _book_states() for p in st["positions"].values()
                     if str(p.get("mode")) == "live"), 6)


def _mode_margin(mode: str) -> float:
    from services.donchian_engine import loaded_books

    return sum(_position_margin(p) for b in loaded_books() for p in b.positions.values()
               if str(p.get("mode")) == mode)


def robot_capital(prices: dict | None = None) -> tuple[float | None, dict]:
    """Капитал робота на бирже: свободные USDT счёта свопов + маржа и
    нереализованный результат live-позиций Дончиана (изолированная маржа и её
    результат в свободный баланс не входят) + маржа live-сделок направленного
    контура. Ручные позиции владельца роботу не принадлежат и не считаются."""
    from services.donchian_engine import loaded_books

    ex = _executor()
    free = ex.free_usdt("swap")
    if free is None:
        return None, {"source": "exchange_unavailable"}
    own_margin = own_upnl = 0.0
    for b in loaded_books():
        for sym, p in b.positions.items():
            if str(p.get("mode")) != "live":
                continue
            own_margin += _position_margin(p)
            px = float((prices or {}).get(sym) or p.get("mark") or p["entry"])
            sign = 1.0 if p["side"] == "long" else -1.0
            own_upnl += float(p["qty"]) * (px - float(p["entry"])) * sign
    directional = 0.0
    try:
        if ex.is_live():
            from core.db import SessionLocal
            from services import capital_envelopes as env

            db = SessionLocal()
            try:
                directional = float(env.used_usdt(env.DIRECTIONAL, db=db) or 0.0)
            finally:
                db.close()
    except Exception:  # noqa: BLE001
        directional = 0.0
    total = max(0.0, float(free) + own_margin + own_upnl + directional)
    return total, {"source": "exchange", "free_usdt": round(float(free), 4),
                   "donchian_margin": round(own_margin, 4), "donchian_upnl": round(own_upnl, 4),
                   "directional_margin": round(directional, 4), "robot_capital": round(total, 4)}


def envelope_capital(prices: dict | None = None) -> tuple[float | None, dict]:
    total, info = robot_capital(prices)
    if total is None:
        return None, info
    pct = max(0.0, float(_cfg("DONCHIAN_ENVELOPE_PCT", 25.0) or 0.0))
    env = total * pct / 100.0
    return env, {**info, "envelope_pct": pct, "envelope_usdt": round(env, 4)}


def sizing_capital(book, mode: str, prices: dict | None = None) -> tuple[float | None, dict]:
    """Капитал, от которого считается риск сделки в этом режиме."""
    if mode == "paper":
        return book.equity(prices), {"source": "book"}
    env, info = envelope_capital(prices)
    n = max(1, len(live_timeframes()))
    if env is None:
        # Баланс биржи не прочитан: выше бумаги размер считать не от чего —
        # сделка уйдёт на бумагу (donchian_engine._open).
        return None, info
    share = env / n
    return share, {**info, "source": "exchange", "books_sharing": n, "book_capital": round(share, 4)}


def stop_safe_leverage(stop_pct: float) -> int:
    """Плечо позиции: в isolated — наибольшее, при котором ликвидация дальше
    стопа на DONCHIAN_LIQ_BUFFER_STOPS его ширины плюс маржа обслуживания."""
    cap = max(1, int(math.floor(min(float(_cfg("DONCHIAN_MAX_LEVERAGE", 10.0)),
                                    float(_cfg("LIVE_MAX_LEVERAGE", 5.0))))))
    if margin_mode() != "isolated":
        return cap
    s = max(0.0, float(stop_pct or 0.0)) / 100.0
    k = float(_cfg("DONCHIAN_LIQ_BUFFER_STOPS", 1.5))
    mmr = float(_cfg("DONCHIAN_LIQ_MMR_PCT", 2.0)) / 100.0
    denom = k * s + mmr
    lev = int(math.floor(1.0 / denom)) if denom > 0 else cap
    return max(1, min(cap, lev))


# ── учёт отказов и остановка ────────────────────────────────────────────────

def halt(book, reason: str, detail: str = "") -> None:
    if book.live_state.get("halt"):
        return
    book.live_state["halt"] = {"reason": reason, "detail": detail, "at": _now_iso()}
    book._alert("Дончиан live остановлен",
                f"{book.tf}: {reason} — {detail}. Новые входы идут в dry_run, открытые позиции "
                f"ведутся до выхода. Снять: POST /donchian/live/clear-halt?tf={book.tf}")
    log_event(logger, logging.ERROR, "donchian_live_halt", tf=book.tf, reason=reason, detail=detail)


def clear_halt(book) -> dict:
    prev = book.live_state.get("halt")
    book.live_state["halt"] = None
    book.live_state["order_failures"] = 0
    if prev and prev.get("reason") == "execution_gap":
        book.live_state["gaps"] = []            # иначе остановка вернётся тем же тиком
    if prev and prev.get("reason") == "drawdown":
        book.live_state["peak"] = book.live_state.get("equity")   # отсчёт просадки — с этой точки
    log_event(logger, logging.WARNING, "donchian_live_halt_cleared", tf=book.tf, previous=prev)
    return {"tf": book.tf, "cleared": prev}


def _order_failure(book, detail: str) -> None:
    n = int(book.live_state.get("order_failures") or 0) + 1
    book.live_state["order_failures"] = n
    book._alert("Дончиан live: ордер не исполнен", f"{book.tf}: {detail} (подряд: {n})")
    if n >= int(_cfg("DONCHIAN_LIVE_MAX_ORDER_FAILURES", 3)):
        halt(book, "order_failures", f"{n} отказов ордеров подряд, последний: {detail}")


def _order_success(book) -> None:
    book.live_state["order_failures"] = 0


def record_dry_run(book, row: dict) -> None:
    rows = list(book.live_state.get("dry_run") or [])
    rows.append({**row, "at": _now_iso()})
    book.live_state["dry_run"] = rows[-50:]


# ── биржа ───────────────────────────────────────────────────────────────────

def _order_fee(res) -> float | None:
    fee = ((getattr(res, "raw", None) or {}).get("fee") or {}) if getattr(res, "raw", None) else {}
    try:
        cost = fee.get("cost")
        return abs(float(cost)) if cost is not None else None
    except (TypeError, ValueError, AttributeError):
        return None


def _trigger(ex, xsym: str, price: float) -> float:
    getter = getattr(getattr(ex, "client", None), "price_to_precision", None)
    try:
        return float(getter(xsym, price)) if callable(getter) else float(price)
    except Exception:  # noqa: BLE001
        return float(price)


def _place_stop(ex, xsym: str, side: str, qty: float, stop: float, mm: str) -> dict:
    try:
        contracts = ex.contracts_for(xsym, float(qty), "swap")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    trigger = _trigger(ex, xsym, stop)
    res = ex.place_stop_order(xsym, side, contracts, trigger, market_type="swap", margin_mode=mm,
                              purpose=PURPOSE_STOP) or {}
    return {**res, "trigger": trigger}


def _cancel_stop(book, ex, xsym: str, p: dict) -> None:
    oid = p.get("stop_order_id")
    if not oid:
        return
    if not ex.cancel_stop_order(xsym, str(oid), "swap"):
        stale = list(book.live_state.get("stale_stops") or [])
        stale.append({"symbol": xsym, "order_id": str(oid), "since": _now_iso()})
        book.live_state["stale_stops"] = stale[-50:]


def _stop_fill_price(ex, xsym: str, p: dict) -> tuple[float, str]:
    """Цена, по которой биржа исполнила стоп; не нашли — уровень срабатывания."""
    sid, scid = str(p.get("stop_order_id") or ""), str(p.get("stop_client_id") or "")
    try:
        orders = ex.client.fetch_closed_orders(xsym, limit=20) or []
    except Exception:  # noqa: BLE001
        orders = []
    for o in reversed(orders):
        info = o.get("info") if isinstance(o.get("info"), dict) else {}
        ids = {str(info.get("algoId") or ""), str(info.get("algoClOrdId") or ""),
               str(o.get("clientOrderId") or "")} - {""}
        if (sid and sid in ids) or (scid and scid in ids):
            avg = o.get("average") or o.get("price")
            if avg:
                return float(avg), "exchange_stop_fill"
    return float(p.get("stop_trigger") or p["stop"]), "stop_level"


def _robot_equity_for_cap(book_capital: float) -> float:
    pct = float(_cfg("DONCHIAN_ENVELOPE_PCT", 25.0) or 0.0)
    n = max(1, len(live_timeframes()))
    return book_capital * n * 100.0 / pct if pct > 0 else book_capital


def execute_open(book, pos: dict, book_capital: float) -> dict:
    """Вход dry_run/live. {"ok", "position": поля для позиции} или {"ok": False, "reason", "error"}."""
    mode = pos["mode"]
    ex = _executor()
    sym = pos["symbol"]
    xsym = swap_symbol(sym)
    mm = margin_mode()
    lev = stop_safe_leverage(pos["stop_pct"])
    envelope = float(book_capital) * max(1, len(live_timeframes()))
    margin_new = float(pos["notional"]) / lev
    used = _mode_margin(mode)
    if used + margin_new > envelope + 1e-9:
        return {"ok": False, "reason": "envelope_full",
                "error": f"маржа {used:.2f}+{margin_new:.2f} > конверт {envelope:.2f}"}
    qty_req = float(pos["notional"]) / float(pos["entry"])
    qty, meta = ex.quantize_base(xsym, qty_req, "swap")
    would_reject = None
    if meta.get("error"):
        would_reject = f"contract:{meta.get('error')}"
    elif not qty or qty <= 0:
        would_reject = "below_min_contract"
    side_order = "buy" if pos["side"] == "long" else "sell"
    equity = _robot_equity_for_cap(book_capital)

    if mode == "dry_run":
        params = None
        if would_reject is None:
            res = ex.place_market(xsym, side_order, float(qty), market_type="swap", reduce_only=False,
                                  leverage=lev, margin_mode=mm, reference_price=float(pos["entry"]),
                                  purpose=PURPOSE_ENTRY, mode="dry_run", equity=equity)
            if res.error and str(res.error).startswith("would_reject:"):
                would_reject = str(res.error)[len("would_reject:"):]
            try:
                _side, _cid, params = ex.stop_order_params(pos["side"], mm, hedged=None, market_type="swap",
                                                          purpose=PURPOSE_STOP)
                if ex.contracts_for(xsym, float(qty), "swap") <= 0:
                    would_reject = would_reject or "stop_below_min_contract"
            except ValueError as exc:
                would_reject = would_reject or f"stop:{exc}"
        record_dry_run(book, {"kind": "entry", "tf": book.tf, "symbol": sym, "side": pos["side"],
                               "qty": qty, "lev": lev, "notional": round(float(qty or 0) * float(pos["entry"]), 4),
                               "would_reject": would_reject, "sizing_source": pos.get("sizing_source")})
        log_event(logger, logging.WARNING if would_reject else logging.INFO, "donchian_dry_run_entry",
                  tf=book.tf, symbol=xsym, side=side_order, qty=qty, leverage=lev, margin_mode=mm,
                  stop=pos["stop"], stop_params=params, would_reject=would_reject)
        if would_reject:
            return {"ok": False, "reason": "would_reject", "error": would_reject}
        return {"ok": True, "position": {"qty": float(qty), "notional": float(qty) * float(pos["entry"]),
                                         "risk_usd": float(qty) * float(pos["stop_dist"]), "lev": lev,
                                         "margin": float(qty) * float(pos["entry"]) / lev,
                                         "swap_symbol": xsym, "margin_mode": mm}}

    # ── live ──
    if would_reject:
        return {"ok": False, "reason": "contract", "error": would_reject}
    from services.donchian_engine import loaded_books

    for other in loaded_books():
        if other is not book and str((other.positions.get(sym) or {}).get("mode")) == "live":
            return {"ok": False, "reason": "symbol_taken", "error": f"live-позиция книги {other.tf}"}
    # Чужая позиция того же инструмента в том же режиме маржи смешается с
    # нашей на бирже (One-way) — вход не делаем, а не «докупаем» к ней.
    for sd in ("long", "short"):
        held = ex.exchange_position_base(xsym, sd, "swap", mm)
        if held is None:
            return {"ok": False, "reason": "exchange_positions_unknown", "error": "позиции биржи не прочитаны"}
        if held > 0:
            return {"ok": False, "reason": "exchange_position_exists", "error": f"{sd} {held}"}
    res = ex.place_market(xsym, side_order, float(qty), market_type="swap", reduce_only=False,
                          leverage=lev, margin_mode=mm, reference_price=float(pos["entry"]),
                          purpose=PURPOSE_ENTRY, mode="live", equity=equity)
    filled = float(res.filled_qty or 0.0)
    if not res.sent or filled <= 0:
        _order_failure(book, f"вход {sym}: {res.error or res.status}")
        return {"ok": False, "reason": "order_failed", "error": res.error or res.status}
    _order_success(book)
    entry = float(res.avg_price or pos["entry"])
    stop_dist = float(pos["stop_dist"])
    stop = entry - stop_dist if pos["side"] == "long" else entry + stop_dist
    fields = {"entry": entry, "qty": filled, "notional": filled * entry, "stop": stop, "lev": lev,
              "margin": filled * entry / lev, "risk_usd": filled * stop_dist,
              "stop_pct": round(stop_dist / entry * 100, 4), "swap_symbol": xsym, "margin_mode": mm,
              "fee_in": _order_fee(res), "entry_order_id": res.exchange_order_id,
              "entry_client_id": res.client_order_id}
    if book.live_state.get("start_capital") is None:
        book.live_state["start_capital"] = float(book_capital)
        book.live_state["peak"] = float(book_capital)
    st = _place_stop(ex, xsym, pos["side"], filled, stop, mm)
    if not st.get("ok"):
        st = _place_stop(ex, xsym, pos["side"], filled, stop, mm)
    if st.get("ok"):
        fields.update({"stop_order_id": st.get("order_id"), "stop_client_id": st.get("client_order_id"),
                       "stop_trigger": st.get("trigger")})
    else:
        fields["unprotected"] = True
        book._alert("Дончиан live: стоп на бирже не встал",
                    f"{book.tf} {sym}: {st.get('error')} — позиция закрывается рыночным ордером")
    book._alert("Дончиан live: вход", f"{book.tf} {sym} {pos['side']} {filled:g} @ {entry:g}, стоп {stop:g}, "
                                      f"плечо {lev}× {mm}")
    log_event(logger, logging.INFO, "donchian_live_entry", tf=book.tf, symbol=xsym, side=side_order,
              qty=filled, entry=entry, stop=stop, leverage=lev, stop_order=fields.get("stop_order_id"))
    return {"ok": True, "position": fields}


def _realize_partial(book, p: dict, filled: float, px: float, fee: float | None) -> None:
    """Частичное исполнение выхода: закрытая часть — в счёт live, остаток
    остаётся позицией и закрывается следующей попыткой."""
    qty = float(p["qty"])
    frac = min(1.0, filled / qty) if qty > 0 else 1.0
    cost_pct = float(book._cost_pct(p["symbol"]))
    sign = 1.0 if p["side"] == "long" else -1.0
    fee_in_all = p.get("fee_in")
    if fee_in_all is None:
        fee_in_all = qty * float(p["entry"]) * cost_pct / 100 / 2
    fee_out = fee if fee is not None else filled * px * cost_pct / 100 / 2
    pnl = filled * (px - float(p["entry"])) * sign - float(fee_in_all) * frac - float(fee_out)
    led = book._ledger("live")
    led["realized"] = float(led.get("realized", 0.0)) + pnl
    p["partial_pnl"] = float(p.get("partial_pnl", 0.0)) + pnl     # в запись сделки — при закрытии
    for k in ("notional", "margin"):
        if p.get(k) is not None:
            p[k] = float(p[k]) * (1.0 - frac)
    p["fee_in"] = float(fee_in_all) * (1.0 - frac)
    p["qty"] = qty - filled


def execute_close(book, p: dict, ref_price: float, reason: str) -> dict:
    """Выход dry_run/live. {"ok", "exit", "model_exit", "fee", "source"} или {"ok": False, "error"}."""
    mode = str(p.get("mode") or "paper")
    if mode == "paper":
        return {"ok": True, "exit": ref_price, "model_exit": ref_price, "source": "paper"}
    ex = _executor()
    sym = p["symbol"]
    xsym = p.get("swap_symbol") or swap_symbol(sym)
    mm = p.get("margin_mode") or margin_mode()
    close_side = "sell" if p["side"] == "long" else "buy"
    if mode == "dry_run":
        would = None
        if reason != "stop":   # стоп dry_run исполнил бы биржевой стоп, рыночного ордера нет
            res = ex.place_market(xsym, close_side, float(p["qty"]), market_type="swap", reduce_only=True,
                                  margin_mode=mm, reference_price=float(ref_price), purpose=PURPOSE_EXIT,
                                  mode="dry_run")
            if res.error and str(res.error).startswith("would_reject:"):
                would = str(res.error)[len("would_reject:"):]
        record_dry_run(book, {"kind": "exit", "tf": book.tf, "symbol": sym, "reason": reason,
                               "would_reject": would})
        return {"ok": True, "exit": ref_price, "model_exit": ref_price, "source": "dry_run"}

    # ── live ──
    held = ex.exchange_position_base(xsym, p["side"], "swap", mm)
    qty = float(p["qty"])
    if held is not None and held <= qty * 0.01:
        # На бирже уже пусто: сработал стоп (или ликвидация, или рука) —
        # цена из ордера стопа, остаток стопа снимаем.
        px, src = _stop_fill_price(ex, xsym, p)
        _cancel_stop(book, ex, xsym, p)
        return {"ok": True, "exit": px, "model_exit": ref_price, "fee": None, "source": src}
    send = qty if held is None else min(qty, float(held))
    res = ex.place_market(xsym, close_side, send, market_type="swap", reduce_only=True, margin_mode=mm,
                          reference_price=float(ref_price), purpose=PURPOSE_EXIT, mode="live")
    filled = float(res.filled_qty or 0.0)
    if not res.sent or filled <= 0:
        _order_failure(book, f"выход {sym} ({reason}): {res.error or res.status}")
        return {"ok": False, "error": res.error or res.status}
    _order_success(book)
    px = float(res.avg_price or ref_price)
    fee = _order_fee(res)
    if filled < qty * 0.999:
        _realize_partial(book, p, filled, px, fee)
        book._alert("Дончиан live: выход исполнен частично",
                    f"{book.tf} {sym}: {filled:g} из {qty:g}, остаток — следующей попыткой")
        return {"ok": False, "error": f"partial_fill {filled}/{qty}"}
    _cancel_stop(book, ex, xsym, p)
    book._alert("Дончиан live: выход", f"{book.tf} {sym} {reason}: {filled:g} @ {px:g}")
    log_event(logger, logging.INFO, "donchian_live_exit", tf=book.tf, symbol=xsym, reason=reason,
              qty=filled, price=px)
    return {"ok": True, "exit": px, "model_exit": ref_price, "fee": fee, "source": "market"}


def update_live_stop(book, p: dict, new_stop: float) -> bool:
    """(#donchian-atrail-2026-12-16) Книга подтянула стоп (безубыток или
    трейлинг). live: новый условный стоп на бирже, затем снять старый — сначала
    ставим, чтобы позиция ни на миг не осталась без стопа; старый не снялся —
    в stale_stops, housekeeping повторит; новый не встал — на бирже остаётся
    прежний, а свечная проверка закроет по стопу книги (страховка). Сдвиг
    меньше DONCHIAN_LIVE_STOP_MIN_MOVE_PCT от стоящего на бирже — биржу не
    трогаем (у 5m/15m стопы проверяются каждую минуту). dry_run — только счёт
    перестановок: путь ордера проверен при входе, а строки доказательств
    dry_run (последние 50) не должны вытесняться перестановками."""
    mode = str(p.get("mode") or "paper")
    if mode == "paper":
        return False
    sym = p["symbol"]
    xsym = p.get("swap_symbol") or swap_symbol(sym)
    if mode == "dry_run":
        ls = book.live_state
        ls["dry_run_stop_moves"] = int(ls.get("dry_run_stop_moves") or 0) + 1
        ls["dry_run_last_stop_move"] = {"symbol": sym, "side": p["side"], "stop": float(new_stop), "at": _now_iso()}
        return True
    old = float(p.get("stop_trigger") or 0.0)
    min_move = float(_cfg("DONCHIAN_LIVE_STOP_MIN_MOVE_PCT", 0.05) or 0.0) / 100.0
    if old > 0 and abs(float(new_stop) - old) / old < min_move:
        return False
    ex = _executor()
    mm = p.get("margin_mode") or margin_mode()
    before = dict(p)
    st = _place_stop(ex, xsym, p["side"], float(p["qty"]), float(new_stop), mm)
    if not st.get("ok"):
        log_event(logger, logging.WARNING, "donchian_live_stop_trail_failed", tf=book.tf, symbol=xsym,
                  side=p["side"], stop=float(new_stop), error=st.get("error"))
        return False
    _cancel_stop(book, ex, xsym, before)
    p.update({"stop_order_id": st.get("order_id"), "stop_client_id": st.get("client_order_id"),
              "stop_trigger": st.get("trigger")})
    log_event(logger, logging.INFO, "donchian_live_stop_trailed", tf=book.tf, symbol=xsym, side=p["side"],
              stop=st.get("trigger"), previous=old or None)
    return True


def on_stop_hit(book, sym: str, model_px: float) -> dict | None:
    """Свечи коснулись стопа live-позиции. Биржевой стоп сработал — цена его
    исполнения; позиция ещё на бирже — рыночный выход (страховка)."""
    return book._close(sym, model_px, "stop")


def reconcile(book) -> list[dict]:
    """Сверка live-позиций книги с биржей: позиция закрыта вне робота, объём
    разошёлся, стоп пропал. Возвращает закрытые записи."""
    closed: list[dict] = []
    live = [(s, p) for s, p in list(book.positions.items()) if str(p.get("mode")) == "live"]
    if not live:
        return closed
    ex = _executor()
    for sym, p in live:
        if p.get("pending_exit"):
            continue
        xsym = p.get("swap_symbol") or swap_symbol(sym)
        mm = p.get("margin_mode") or margin_mode()
        held = ex.exchange_position_base(xsym, p["side"], "swap", mm)
        if held is None:
            continue
        qty = float(p["qty"])
        if held <= qty * 0.01:
            px, src = _stop_fill_price(ex, xsym, p)
            rec = book._close(sym, px, "stop", fill={"ok": True, "exit": px, "model_exit": float(p["stop"]),
                                                    "source": src})
            _cancel_stop(book, ex, xsym, p)
            book._alert("Дончиан live: позиция закрыта на бирже", f"{book.tf} {sym}: {src} @ {px:g}")
            if rec:
                closed.append(rec)
            continue
        if held < qty * 0.99:
            frac = float(held) / qty
            for k in ("qty", "notional", "risk_usd", "margin"):
                if p.get(k) is not None:
                    p[k] = float(p[k]) * frac
            book._alert("Дончиан live: объём на бирже меньше учёта",
                        f"{book.tf} {sym}: биржа {held:g}, книга {qty:g} — книга приведена к бирже, стоп переставлен")
            old = dict(p)
            st = _place_stop(ex, xsym, p["side"], p["qty"], p["stop"], mm)
            if st.get("ok"):
                _cancel_stop(book, ex, xsym, old)
                p.update({"stop_order_id": st.get("order_id"), "stop_client_id": st.get("client_order_id"),
                          "stop_trigger": st.get("trigger")})
            continue
        if held > qty * 1.01 and not p.get("excess_warned"):
            p["excess_warned"] = True
            book._alert("Дончиан live: на бирже больше учёта",
                        f"{book.tf} {sym}: биржа {held:g}, книга {qty:g} — вероятно, ручная позиция в том же "
                        f"режиме маржи; робот закрывает только свой объём")
        stops = ex.open_stop_orders(xsym, "swap")
        if stops is None:
            continue
        ids = {str(s.get("order_id")) for s in stops}
        if not p.get("stop_order_id") or str(p["stop_order_id"]) not in ids:
            st = _place_stop(ex, xsym, p["side"], p["qty"], p["stop"], mm)
            if st.get("ok"):
                p.update({"stop_order_id": st.get("order_id"), "stop_client_id": st.get("client_order_id"),
                          "stop_trigger": st.get("trigger")})
                book._alert("Дончиан live: стоп на бирже восстановлен", f"{book.tf} {sym} @ {st.get('trigger')}")
            else:
                book._alert("Дончиан live: стопа на бирже нет", f"{book.tf} {sym}: {st.get('error')}")
    return closed


def housekeeping(book) -> None:
    """Повтор снятия стопов, которые не снялись при выходе: старый стоп
    закрыл бы часть следующей позиции по чужой цене."""
    stale = list(book.live_state.get("stale_stops") or [])
    if not stale:
        return
    ex = _executor()
    keep = [s for s in stale if not ex.cancel_stop_order(s["symbol"], s["order_id"], "swap")]
    book.live_state["stale_stops"] = keep[-50:]


def after_tick(book, prices: dict | None = None) -> None:
    """Правила остановки live и сообщение владельцу о смене режима."""
    ls = book.live_state
    if ls.get("start_capital") is not None:
        led = book._ledger("live")
        eq = float(ls["start_capital"]) + float(led.get("realized", 0.0)) + book._unrealized(prices or {}, "live")
        peak = max(float(ls.get("peak") or eq), eq)
        ls["peak"], ls["equity"] = round(peak, 6), round(eq, 6)
        dd = (1.0 - eq / peak) * 100.0 if peak > 0 else 0.0
        ls["drawdown_pct"] = round(dd, 3)
        limit = float(_cfg("DONCHIAN_LIVE_MAX_DRAWDOWN_PCT", 55.0))
        if dd >= limit:
            halt(book, "drawdown", f"просадка live {dd:.1f}% ≥ {limit:g}% — глубже худшей в бэктесте")
    gaps = [float(g) for g in (ls.get("gaps") or [])]
    n_min = int(_cfg("DONCHIAN_LIVE_GAP_MIN_TRADES", 10))
    if len(gaps) >= n_min:
        mean_gap = sum(gaps) / len(gaps)
        limit = float(_cfg("DONCHIAN_LIVE_MAX_EXECUTION_GAP_R", 0.10))
        if mean_gap < -limit:
            halt(book, "execution_gap", f"live хуже бумажного двойника на {mean_gap:+.3f}R за {len(gaps)} сделок")
    mode, blockers = effective_mode(book)
    if mode != ls.get("last_mode"):
        if ls.get("last_mode") is not None:
            book._alert("Дончиан: режим исполнения",
                        f"{book.tf}: {ls.get('last_mode')} → {mode}" + (f". Блокеры live: {'; '.join(blockers)}"
                                                                        if blockers and mode != "live" else ""))
        ls["last_mode"] = mode
    ls["last_blockers"] = blockers


def status(book, prices: dict | None = None, with_capital: bool = False) -> dict:
    """Состояние перехода в live — для страницы и /donchian/live."""
    from services.donchian_engine import risk_pct_for

    mode, blockers = effective_mode(book)
    ls = book.live_state
    gaps = [float(g) for g in (ls.get("gaps") or [])]
    out = {
        "configured_mode": configured_mode(book.tf),
        "effective_mode": mode,
        "go_live_blockers": blockers,
        "validated_groups": validated_groups(book),
        "validated_symbols": _accepted(book),
        "validated_cells": {f"{g}:{sd}": syms for (g, sd), syms in _accepted_cells(book).items()},
        "dry_run_stop_moves": ls.get("dry_run_stop_moves") or 0,
        "dry_run_evidence": _dry_run_evidence(book),
        "halt": ls.get("halt"),
        "order_failures": ls.get("order_failures") or 0,
        "ledgers": ls.get("ledgers"),
        "live_equity": ls.get("equity"), "live_peak": ls.get("peak"), "drawdown_pct": ls.get("drawdown_pct"),
        "execution_gap": {"trades": len(gaps), "mean_r": round(sum(gaps) / len(gaps), 4) if gaps else None},
        "stale_stops": len(ls.get("stale_stops") or []),
        "rules": {"risk_pct": risk_pct_for(book.tf),
                  "live_max_risk_pct": _cfg("DONCHIAN_LIVE_MAX_RISK_PCT", 1.0),
                  "envelope_pct": _cfg("DONCHIAN_ENVELOPE_PCT", 25.0), "margin_mode": margin_mode(),
                  "min_dry_run_entries": _cfg("DONCHIAN_LIVE_MIN_DRY_RUN_ENTRIES", 3),
                  "max_order_failures": _cfg("DONCHIAN_LIVE_MAX_ORDER_FAILURES", 3),
                  "gap_min_trades": _cfg("DONCHIAN_LIVE_GAP_MIN_TRADES", 10),
                  "max_execution_gap_r": _cfg("DONCHIAN_LIVE_MAX_EXECUTION_GAP_R", 0.10),
                  "max_drawdown_pct": _cfg("DONCHIAN_LIVE_MAX_DRAWDOWN_PCT", 55.0)},
    }
    if with_capital and mode != "paper":
        try:
            env, info = envelope_capital(prices)
            n = max(1, len(live_timeframes()))
            out["capital"] = {**info, "books_sharing": n,
                              "book_capital": round(env / n, 4) if env is not None else None}
        except Exception as exc:  # noqa: BLE001
            out["capital"] = {"error": str(exc)[:200]}
    return out


def exchange_footprint() -> list[dict]:
    """Live-позиции и стопы Дончиана — для сверки направленного контура:
    без них его стопы выглядели бы сиротами, а позиции — ручными. Книги не
    создаёт: читает память процесса или строки БД (ошибка БД — исключение)."""
    out = []
    for st in _book_states():
        for sym, p in st["positions"].items():
            if str(p.get("mode")) != "live":
                continue
            out.append({"symbol": p.get("swap_symbol") or swap_symbol(sym), "side": p["side"],
                        "margin_mode": p.get("margin_mode") or margin_mode(), "qty": float(p["qty"]),
                        "stop_id": p.get("stop_order_id"), "tag": f"donchian:{st['tf']}:{sym}"})
    return out
