"""Ход цены после входа по свечам — независимо от наших выходов (#market-path-2026-12-04).

Зачем
-----
Гейт достижимости раньше мерил, как часто цель «бывает», по MFE наших же
закрытых сделок. Но MFE обрывается там, где мы вышли: полоса фиксации до TP1,
стоп на TP1 после TP1, ride, бэкстопы. Каждый такой выход записывался как
«рынок не дал», и гейт учился на решениях контура выхода (разбор 04.12:
частота TP1 по журналу 28%, а фактический результат тренда ≈ −0.1R, не −0.5R,
который из неё следует; в декабре TP2 «не достигался» в 100% — после TP1 стоп
стоит на TP1 и снимает раннер на первом откате).

Здесь ход цены берётся по свечам биржи от входа до касания ИСХОДНОГО стопа или
до горизонта — что раньше. Наши выходы на него не влияют.

Единицы — R этой сделки: ход / |вход − исходный стоп|. Так траектории сделок с
разной шириной стопа складываются в одну выборку, а план кандидата (TP1, TP2 в
его собственных R) проигрывается на всех сразу.

Свеча — [max_R, min_R, close_R] относительно входа, со знаком «в нашу сторону».
Внутри свечи порядок экстремумов неизвестен: если в одной свече задеты и цель,
и стоп, считаем, что сначала стоп (консервативно).

Горизонт — TP_REACH_PATH_HORIZON_HOURS (48): по выгрузке 12.06–04.12 медиана
удержания 1.8 ч, 99% сделок закрываются за 45 ч, максимум 70 ч.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from core.config import settings

# (#market-path-initial-stop-2026-12-10) v1 → v2. Траектории v1 строились от
# signal.stop_price, а после TP1 там уже стоит замок. Выгрузка 10.12, окно
# 01.10–10.12, 720 закрытых: у 179 траектории не было вовсе (все прибыльные —
# post_tp1_lock_stop и соседние: «no_entry_or_stop»), у 61 «стоп» лежал на
# стороне ПРИБЫЛИ (тоже прибыльные: post_tp1_giveback_trail, tp2_trail_*):
# единица R у них в медиане вчетверо меньше настоящей, 21 из 61 оборвался как
# −1R на первой же свече. Выборка, по которой считались
# p(+1R раньше −1R), ожидание плана, TP2-кэп (enforce) и отчёты /analytics/*,
# была обогащена проигравшими: средний R по ней −0.38 против −0.11 по всем
# сделкам окна; p(+1R раньше −1R) 0.34, а по всем сделкам — между 0.37 и 0.54
# при 0.50 у случайного входа. v1 больше не читается и дособирается заново.
PATH_VERSION = 2
TIMEFRAME = "5m"
BAR_MS = 5 * 60 * 1000
_FETCH_LIMIT = 300

_CACHE: dict = {"ts": 0.0, "rows": []}


# ── построение траектории ───────────────────────────────────────────────────

def build_path(*, side: str, entry: float, stop: float, candles: list) -> list[list[float]]:
    """Свечи [ts, o, h, l, c, v] → [[max_R, min_R, close_R], ...] до касания стопа."""
    risk = abs(float(entry) - float(stop))
    if risk <= 0 or float(entry) <= 0:
        return []
    is_long = str(side).lower() in ("long", "buy")
    out: list[list[float]] = []
    for c in candles:
        hi, lo, cl = float(c[2]), float(c[3]), float(c[4])
        if is_long:
            up, down, close = (hi - entry) / risk, (lo - entry) / risk, (cl - entry) / risk
        else:
            up, down, close = (entry - lo) / risk, (entry - hi) / risk, (entry - cl) / risk
        out.append([round(up, 3), round(down, 3), round(close, 3)])
        if down <= -1.0:
            break
    return out


# ── лестница плана на траектории ────────────────────────────────────────────

def simulate(bars: list, *, r1: float, r2: float, lock_r: float,
             partial_share: float = 0.0, cost_r: float = 0.0) -> float:
    """Результат плана в R на одной траектории.

    Лестница — как в signal_lifecycle: до TP1 действует исходный стоп (−1R);
    на TP1 фиксируется доля partial_share, стоп остатка переезжает на lock_r;
    остаток выходит на TP2 или на lock_r. Горизонт кончился — выход по закрытию
    последней свечи. Издержки вычитаются один раз (cost_r — круг в R).
    """
    if not bars:
        return 0.0
    share = min(max(float(partial_share), 0.0), 1.0)
    i, n = 0, len(bars)
    while i < n:
        up, down, _ = bars[i]
        if down <= -1.0:                      # стоп; в одной свече со TP1 — стоп первым
            return -1.0 - cost_r
        if up >= r1:
            break
        i += 1
    else:
        return bars[-1][2] - cost_r          # горизонт до TP1
    banked = share * r1
    runner = 1.0 - share
    if runner <= 0:
        return banked - cost_r
    # раннер — со следующей свечи: порядок внутри свечи TP1 неизвестен
    for up, down, _ in bars[i + 1:]:
        if down <= lock_r:                   # откат к замку; в одной свече с TP2 — замок
            return banked + runner * lock_r - cost_r
        if up >= r2:
            return banked + runner * r2 - cost_r
    # горизонт кончился с открытым раннером: по закрытию, но не ниже замка
    return banked + runner * max(bars[-1][2], lock_r) - cost_r


def plan_stats(paths: list[list], *, r1: float, r2: float, lock_r: float,
               partial_share: float = 0.0, cost_r: float = 0.0) -> dict:
    """Ожидание плана в R по траекториям и его стандартная ошибка."""
    res = [simulate(p, r1=r1, r2=r2, lock_r=lock_r, partial_share=partial_share, cost_r=cost_r)
           for p in paths if p]
    n = len(res)
    if n == 0:
        return {"n": 0}
    ev = sum(res) / n
    var = sum((r - ev) ** 2 for r in res) / (n - 1) if n > 1 else 0.0
    se = math.sqrt(var / n) if n > 1 else float("inf")
    reach1 = sum(1 for p in paths if p and _reaches(p, r1)) / n
    reach2 = sum(1 for p in paths if p and _reaches(p, r2)) / n
    return {"n": n, "ev_r": round(ev, 4), "se_r": round(se, 4),
            "p_tp1_before_stop": round(reach1, 4), "p_tp2_before_stop": round(reach2, 4)}


def _reaches(bars: list, r: float) -> bool:
    for up, down, _ in bars:
        if down <= -1.0:
            return False
        if up >= r:
            return True
    return False


def best_tp2(paths: list[list], *, r1: float, r2_max: float, lock_r: float,
             partial_share: float = 0.0, cost_r: float = 0.0, step: float = 0.25) -> tuple[float, dict]:
    """TP2 в R из [r1 + step, r2_max], при котором ожидание плана наибольшее.

    Только ПОДТЯГИВАЕТ цель: дальше r2_max (то, что поставила стратегия) не
    уходит. Цель берётся из распределения хода цены, а проверка гейта — знак
    ожидания плана целиком; это разные вопросы: даже лучший TP2 может не
    сделать план положительным, и тогда гейт его отвергнет.
    """
    best_r2, best = float(r2_max), plan_stats(paths, r1=r1, r2=r2_max, lock_r=lock_r,
                                             partial_share=partial_share, cost_r=cost_r)
    r = r1 + step
    while r < r2_max - 1e-9:
        s = plan_stats(paths, r1=r1, r2=r, lock_r=lock_r, partial_share=partial_share, cost_r=cost_r)
        if s.get("n") and s["ev_r"] > best.get("ev_r", -1e9) + 1e-9:
            best_r2, best = r, s
        r += step
    return round(best_r2, 4), best


# ── выборка траекторий ──────────────────────────────────────────────────────

def _engine(regime: str) -> str:
    from services.exposure_guard import ExposureGuard

    return ExposureGuard.engine_of_regime(str(regime or "").lower())


def load_paths(db, *, regime: str, ttl_sec: float = 900.0) -> tuple[list[list], str]:
    """Траектории закрытых сделок в окне ML: сначала того же режима, при
    нехватке — того же движка. Возвращает (траектории, источник)."""
    rows = _load_rows(db, ttl_sec)
    min_sample = int(getattr(settings, "TP_REACH_MIN_SAMPLE", 30))
    same = [p for r, p in rows if r == str(regime)]
    if len(same) >= min_sample:
        return same, "regime"
    eng = _engine(regime)
    pool = [p for r, p in rows if _engine(r) == eng]
    return pool, "engine"


def _load_rows(db, ttl_sec: float) -> list[tuple[str, list]]:
    now = time.time()
    if now - float(_CACHE["ts"]) < ttl_sec and _CACHE["rows"]:
        return _CACHE["rows"]
    rows: list[tuple[str, list]] = []
    try:
        from models.signal import Signal

        window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
        cutoff = datetime.now(timezone.utc) - timedelta(days=window)
        q = db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
        for s in q.all():
            plan = s.plan_json if isinstance(s.plan_json, dict) else {}
            mp = usable_path(plan, s.side)
            if not mp:
                continue
            rows.append((str(plan.get("regime") or ""), mp.get("bars") or []))
    except Exception:
        return _CACHE["rows"]
    _CACHE["ts"], _CACHE["rows"] = now, rows
    return rows


# ── дособор по закрытым сделкам ─────────────────────────────────────────────

def _num(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _is_long(side) -> bool:
    return str(side or "").lower() in ("long", "buy")


def stop_on_loss_side(side, entry, stop) -> bool:
    """Стоп ниже входа у лонга и выше у шорта. Замок после TP1 — по другую сторону."""
    e, s = _num(entry), _num(stop)
    if not e or not s or e <= 0 or s <= 0:
        return False
    return s < e if _is_long(side) else s > e


def usable_path(plan: dict, side, key: str = "market_path") -> dict | None:
    """Траектория, годная для замеров, или None (#market-path-initial-stop-2026-12-10).

    Годная — текущей версии, собранная до конца и со стопом на стороне убытка.
    Одна проверка на всех читателей: гейт и TP2-кэп (через _load_rows) и отчёты
    /analytics/* раньше брали любую «complete» и читали в том числе v1 с замком
    вместо стопа.
    """
    version = PATH_VERSION if key == "market_path" else SIGNAL_PATH_VERSION
    mp = (plan or {}).get(key)
    if not isinstance(mp, dict) or mp.get("v") != version or not mp.get("complete"):
        return None
    if not stop_on_loss_side(side, mp.get("entry"), mp.get("initial_stop")):
        return None
    return mp


def _stop_from_planned_loss(signal, plan: dict) -> float | None:
    """Стоп из планового убытка на нём (net_pnl_stop), когда сам уровень потерян.

    План считает убыток на стопе как qty × |вход − стоп| + комиссия входа
    (мейкер у лимитного, тейкер и проскальзывание у рыночного) + комиссия и
    проскальзывание выхода по цене стопа (services/cost_engine.py). Здесь это
    уравнение решено относительно стопа; фондирование не учтено — доли процента
    дистанции. Сверка на выгрузке 10.12 по 481 сделке с известным стопом:
    медиана ошибки дистанции у лимитных входов 0.0%, у рыночных −8% (там стоп
    иногда правился уже после расчёта плана).
    """
    loss, qty = _num(getattr(signal, "net_pnl_stop", None)), _num(getattr(signal, "qty", None))
    if not loss or not qty or qty <= 0:
        return None
    loss = abs(loss)
    ezp = plan.get("entry_zone_plan") if isinstance(plan.get("entry_zone_plan"), dict) else {}
    lc = plan.get("lifecycle") if isinstance(plan.get("lifecycle"), dict) else {}
    entry = _num(ezp.get("entry_price")) or _num(lc.get("entry_price"))
    if not entry or entry <= 0:
        return None
    cfg = plan.get("config") if isinstance(plan.get("config"), dict) else {}
    market = cfg.get("market") if isinstance(cfg.get("market"), dict) else {}
    taker = _num(market.get("taker_fee"))
    taker = taker if taker is not None else float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))
    slip = _num(market.get("slippage_buffer_pct"))
    slip = slip if slip is not None else float(getattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0))
    execution = plan.get("execution") if isinstance(plan.get("execution"), dict) else {}
    maker_in = str(execution.get("entry_liquidity") or "").lower() == "maker"
    c_in = float(getattr(settings, "FUTURES_MAKER_FEE", 0.0002)) if maker_in else taker + slip
    c_out = taker + slip
    per_unit = loss / qty - entry * (c_in + c_out)
    dist = per_unit / (1.0 - c_out) if _is_long(signal.side) else per_unit / (1.0 + c_out)
    if dist <= 0 or dist >= entry:
        return None
    return entry - dist if _is_long(signal.side) else entry + dist


# Насколько текущий signal.stop_price может отличаться от планового риска и всё
# ещё считаться исходным стопом (стоп не двигался, разница — округление и
# комиссии). Сдвинутый к безубытку стоп отличается в разы.
_STOP_AGREEMENT = 0.25


def initial_stop(signal) -> float | None:
    """Исходный стоп сделки — тот, от которого считался её риск.

    (#market-path-initial-stop-2026-12-10) После TP1 signal.stop_price
    перезаписан замком, поэтому он годится, только если лежит на стороне убытка
    и согласуется с плановым риском. Источники по порядку:
    1. plan.initial_stop — пишется при входе;
    2. ml.features.stop_distance_pct — дистанция при входе;
    3. signal.stop_price, если согласуется с плановым убытком (net_pnl_stop) —
       у сделок, чей стоп не двигался, он точный;
    4. восстановление из планового убытка (_stop_from_planned_loss).
    Стоп на стороне прибыли не возвращается никогда: это замок, а не риск.
    Без планового убытка stop_price берётся только у закрытых по стопу и у
    неисполненных — у остальных он мог уехать.
    """
    plan = signal.plan_json if isinstance(signal.plan_json, dict) else {}
    lc = plan.get("lifecycle") if isinstance(plan.get("lifecycle"), dict) else {}
    ezp = plan.get("entry_zone_plan") if isinstance(plan.get("entry_zone_plan"), dict) else {}
    entry = _num(lc.get("entry_price")) or 0.0
    ref = entry if entry > 0 else (_num(ezp.get("entry_price")) or 0.0)
    side = getattr(signal, "side", None)

    def on_loss_side(stop: float | None) -> bool:
        return bool(stop) and (ref <= 0 or stop_on_loss_side(side, ref, stop))

    recorded = _num(plan.get("initial_stop"))
    if recorded and on_loss_side(recorded):
        return recorded
    dist = _num(((plan.get("ml") or {}).get("features") or {}).get("stop_distance_pct"))
    if entry > 0 and dist and dist > 0:
        d = dist / 100.0
        return entry * (1 - d) if _is_long(side) else entry * (1 + d)
    planned = _stop_from_planned_loss(signal, plan)
    current = _num(getattr(signal, "stop_price", None))
    if current and on_loss_side(current):
        if planned is None:
            status = str(getattr(signal, "status", "") or "")
            reason = str(getattr(signal, "closed_reason", "") or "")
            return current if (status == "expired" or reason in ("stop_loss", "hard_stop")) else None
        d_cur, d_plan = abs(ref - current), abs(ref - planned)
        if ref > 0 and d_plan > 0 and abs(d_cur - d_plan) / d_plan <= _STOP_AGREEMENT:
            return current
    return planned


def _fill_ts(signal) -> datetime | None:
    plan = signal.plan_json if isinstance(signal.plan_json, dict) else {}
    raw = ((plan.get("lifecycle") or {}).get("first_seen_at")) or signal.opened_at
    if raw is None:
        return None
    try:
        ts = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def collect(signal, market=None) -> dict | None:
    """Траектория одной закрытой сделки, либо None, если горизонт ещё не прошёл."""
    plan = signal.plan_json if isinstance(signal.plan_json, dict) else {}
    lc = plan.get("lifecycle") if isinstance(plan.get("lifecycle"), dict) else {}
    entry = float(lc.get("entry_price") or 0)
    stop = initial_stop(signal)
    fill = _fill_ts(signal)
    if entry <= 0 or not stop or fill is None:
        # восстановить исходный стоп нечем — повторять бессмысленно
        return {"v": PATH_VERSION, "complete": False, "error": "no_entry_or_stop", "attempts": 3}
    if not stop_on_loss_side(signal.side, entry, stop):
        return {"v": PATH_VERSION, "complete": False, "error": "stop_not_on_loss_side", "attempts": 3}
    horizon_h = float(getattr(settings, "TP_REACH_PATH_HORIZON_HOURS", 48.0))
    # первая полная свеча ПОСЛЕ исполнения: в свече входа экстремумы до филла
    start_ms = (int(fill.timestamp() * 1000) // BAR_MS + 1) * BAR_MS
    end_ms = start_ms + int(horizon_h * 3600 * 1000)
    now_ms = int(time.time() * 1000)

    if market is None:
        from services.market_data import MarketDataService

        market = MarketDataService(exchange=getattr(signal, "exchange", None))
    candles: list = []
    since = start_ms
    while since < min(end_ms, now_ms):
        batch = market.ohlcv_since(signal.symbol, TIMEFRAME, since, _FETCH_LIMIT) or []
        batch = [c for c in batch if start_ms <= int(c[0]) < end_ms]
        if not batch:
            break
        candles.extend(batch)
        since = int(batch[-1][0]) + BAR_MS
        bars = build_path(side=signal.side, entry=entry, stop=stop, candles=candles)
        if bars and bars[-1][1] <= -1.0:
            break
    bars = build_path(side=signal.side, entry=entry, stop=stop, candles=candles)
    stopped = bool(bars) and bars[-1][1] <= -1.0
    if not stopped and now_ms < end_ms:
        return None  # горизонт ещё идёт — дособерём позже
    if not bars:
        # биржа не отдала историю (у HTX нет запроса «свечи с момента»)
        return {"v": PATH_VERSION, "complete": False, "error": "no_candles"}
    return {"v": PATH_VERSION, "tf": TIMEFRAME, "horizon_h": horizon_h,
            "entry": entry, "initial_stop": round(stop, 10),
            "stopped": stopped, "complete": bool(bars), "bars": bars}


def backfill(db, *, limit: int | None = None) -> dict:
    """Дособрать траектории закрытым сделкам окна, у которых их нет."""
    if not bool(getattr(settings, "TP_REACH_PATH_ENABLED", True)):
        return {"collected": 0, "skipped": "disabled"}
    from models.signal import Signal

    limit = int(limit if limit is not None else getattr(settings, "TP_REACH_PATH_BACKFILL_PER_TICK", 3))
    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    done = 0
    pending = 0
    q = (db.query(Signal)
         .filter(Signal.status == "closed", Signal.closed_at >= cutoff)
         .order_by(Signal.closed_at.desc()))
    for s in q.all():
        if done >= limit:
            break
        plan = dict(s.plan_json) if isinstance(s.plan_json, dict) else {}
        mp = plan.get("market_path") if isinstance(plan.get("market_path"), dict) else None
        # траектория прежней версии собрана по другим правилам — собираем заново
        current = bool(mp) and mp.get("v") == PATH_VERSION
        if current and (mp.get("complete") or int(mp.get("attempts", 0)) >= 3):
            continue
        prev_attempts = int(mp.get("attempts", 0)) if current else 0
        try:
            path = collect(s)
        except Exception as exc:  # noqa: BLE001 — биржа недоступна: попробуем позже
            path = {"v": PATH_VERSION, "complete": False, "error": str(exc)[:200],
                    "attempts": prev_attempts + 1}
        if path is None:
            pending += 1
            continue
        if not path.get("complete"):
            path["attempts"] = max(int(path.get("attempts", 0)), prev_attempts + 1)
        plan["market_path"] = path
        s.plan_json = plan
        done += 1
    if done:
        db.flush()
        _CACHE["ts"] = 0.0
    return {"collected": done, "pending_horizon": pending}


# ── отчёт: стоп уже исходного на тех же траекториях ─────────────────────────

def rescale(bars: list, k: float) -> list:
    """Траектория в R стопа k × исходный (k ≤ 1).

    Траектория обрывается на касании ИСХОДНОГО стопа; более близкий стоп
    касается раньше или там же, поэтому для k ≤ 1 пересчёт точен, а для k > 1
    — нет (хвост после исходного стопа не собран)."""
    if k <= 0 or k > 1:
        raise ValueError("k must be in (0, 1]")
    out = []
    for up, down, close in bars:
        row = [up / k, down / k, close / k]
        out.append(row)
        if row[1] <= -1.0:
            break
    return out


def _trade_geometry(signal) -> tuple[float, float, float, float] | None:
    """(стоп %, TP1 %, TP2 %, издержки %) сделки по её исходному стопу."""
    plan = signal.plan_json if isinstance(signal.plan_json, dict) else {}
    lc = plan.get("lifecycle") if isinstance(plan.get("lifecycle"), dict) else {}
    mp = usable_path(plan, signal.side) or {}
    entry = float(mp.get("entry") or lc.get("entry_price") or 0)
    stop = float(mp.get("initial_stop") or 0) or (initial_stop(signal) or 0)
    tp = signal.tp_json if isinstance(signal.tp_json, dict) else {}
    try:
        tp1, tp2 = float(tp.get("tp1")), float(tp.get("tp2"))
    except (TypeError, ValueError):
        return None
    if entry <= 0 or stop <= 0:
        return None
    sign = 1.0 if str(signal.side).lower() == "long" else -1.0
    s = abs(entry - stop) / entry * 100
    d1 = sign * (tp1 - entry) / entry * 100
    d2 = sign * (tp2 - entry) / entry * 100
    fee = float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))
    cost = (fee * 2 + float(getattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0))) * 100
    if s <= 0 or d1 <= 0 or d2 <= d1:
        return None
    return s, d1, d2, cost


def stop_width_report(db, *, engine: str = "trend") -> dict:
    """Ожидание лестницы при стопе уже исходного (#stop-width-market-2026-12-05).

    TP1 и TP2 остаются на тех же ценах; меняется только стоп — и с ним R.
    Результат в R НОВОГО риска: при сайзинге от риска убыток стопа в USDT тот
    же, так что средние в R напрямую сравнимы между правилами.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    rows, actual, reasons = [], [], []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo = _trade_geometry(s)
        if geo:
            rows.append((geo, mp.get("bars") or []))
            actual.append(_actual_r(s, plan))
            reasons.append(str(s.closed_reason or "unknown"))
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    share = (float(getattr(settings, "TP1_PARTIAL_CLOSE_SHARE", 0.5))
             if bool(getattr(settings, "TP1_PARTIAL_ENABLED", False)) else 0.0)

    def run(k_of) -> list[float]:
        res = []
        for (s, d1, d2, cost), bars in rows:
            k = min(1.0, max(0.05, k_of(s, d1)))
            sp = s * k
            r1, r2 = d1 / sp, d2 / sp
            res.append(simulate(rescale(bars, k), r1=r1, r2=r2, lock_r=frac * r1,
                                partial_share=share, cost_r=cost / sp))
        return res

    def summary(res: list[float]) -> dict:
        h = len(res) // 2
        m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
        return {"n": len(res), "ev_r": m(res), "ev_r_halves": [m(res[:h]), m(res[h:])]}

    min_r = float(getattr(settings, "TARGET_GEOMETRY_MIN_R", 1.0))
    bad = [i for i, ((s, d1, *_), _b) in enumerate(rows) if d1 / s < min_r]
    out = {"engine": engine, "trades": len(rows), "trades_tp1_below_stop": len(bad),
           "lock_frac": frac, "partial_share": share, "by_k": {}}
    for k in (1.0, 0.9, 0.8, 0.7, 0.6, 0.5):
        out["by_k"][str(k)] = summary(run(lambda s, d1, k=k: k))
    # правило: стоп не шире TP1/MIN_R (цель ≥ MIN_R) — только сделки, где он шире
    capped = run(lambda s, d1: (d1 / min_r) / s)
    base = run(lambda s, d1: 1.0)
    out["stop_capped_to_tp1"] = {
        "all": summary(capped),
        "only_tp1_below_stop": summary([capped[i] for i in bad]),
        "same_trades_actual_stop": summary([base[i] for i in bad]),
    }
    # (#model-vs-actual-2026-12-05) сверка модели с журналом на тех же сделках:
    # если реальные выходы стабильно лучше модели — гейт по ходу цены
    # недооценивает сопровождение; если совпадают — модели можно верить.
    idx = [i for i, a in enumerate(actual) if a is not None]
    out["model_vs_actual"] = {
        "model_same_trades": summary([base[i] for i in idx]),
        "actual_journal": summary([actual[i] for i in idx]),
        "actual_minus_model": summary([actual[i] - base[i] for i in idx]),
        "by_close_reason": _by_reason(rows_reason=[reasons[i] for i in idx],
                                      act=[actual[i] for i in idx],
                                      mod=[base[i] for i in idx]),
    }
    return out


def _actual_r(signal, plan: dict) -> float | None:
    """Факт в R: closed_net_pnl / |net_pnl_stop|.

    closed_net_pnl уже включает частичные закрытия (signal_lifecycle.
    _realized_parts, #tp1-partial-2026-07-09, #tp2-partial-sum-2026-09-12) —
    прибавлять plan.tp1_partial повторно нельзя.
    """
    try:
        risk = abs(float(signal.net_pnl_stop or 0.0))
        net = float(signal.closed_net_pnl) if signal.closed_net_pnl is not None else None
    except (TypeError, ValueError):
        return None
    if risk <= 0 or net is None:
        return None
    return net / risk


def _by_reason(*, rows_reason: list, act: list, mod: list) -> dict:
    groups: dict[str, list[int]] = {}
    for i, rsn in enumerate(rows_reason):
        groups.setdefault(rsn, []).append(i)
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
    return {k: {"n": len(v), "actual_r": m([act[i] for i in v]), "model_r": m([mod[i] for i in v])}
            for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))}


# ── разбор входа по срезам (#entry-slices-2026-12-05) ───────────────────────

_SLICE_FEATURES = ("stop_distance_pct", "net_rr_tp1", "spread_pct", "cvd_ratio",
                   "di_spread", "adx14", "adx_delta", "extension_atr", "momentum_ord")


def _signal_row(s, plan: dict) -> dict:
    return {"plan": plan, "regime": plan.get("regime"), "trade_mode": plan.get("trade_mode"),
            "stop_price": s.stop_price, "entry_zone": s.entry_zone_json, "side": s.side,
            "rationale": s.rationale, "net_rr_tp1": s.net_rr_tp1, "net_rr_tp2": s.net_rr_tp2,
            "created_at": str(s.created_at) if s.created_at else None,
            "opened_at": str(s.opened_at) if getattr(s, "opened_at", None) else None}


def entry_slices_report(db, *, engine: str = "trend", min_bucket: int = 15) -> dict:
    """Где у входа есть плюс — walk-forward, без подгонки порогов.

    Сделки движка с полной траекторией, по времени закрытия; первая половина —
    обучающая, вторая — проверочная. Пороги терцилей каждого признака берутся
    ТОЛЬКО из первой половины и переносятся на вторую как есть. Для каждого
    среза — факт журнала (closed_net_pnl / плановый риск) и модель лестницы на
    ходе цены, в обеих половинах. robust = факт и модель > 0 в обеих половинах
    при n ≥ min_bucket в каждой. Срезов ~30: один «устойчивый» может быть
    случайностью — это кандидат в гипотезу, а не правило.
    """
    from models.signal import Signal
    from services.ml_features import features_dict

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    share = (float(getattr(settings, "TP1_PARTIAL_CLOSE_SHARE", 0.5))
             if bool(getattr(settings, "TP1_PARTIAL_ENABLED", False)) else 0.0)
    rows = []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo, act = _trade_geometry(s), _actual_r(s, plan)
        if not geo or act is None:
            continue
        st, d1, d2, cost = geo
        model = simulate(mp.get("bars") or [], r1=d1 / st, r2=d2 / st, lock_r=frac * d1 / st,
                         partial_share=share, cost_r=cost / st)
        try:
            feats = features_dict(_signal_row(s, plan))
        except Exception:  # noqa: BLE001 — нет гейтов в плане: только категориальные срезы
            feats = {}
        ts = s.created_at
        hour = ts.hour if ts else None
        rows.append({"act": act, "model": model, "f": feats,
                     "side": "long" if str(s.side).lower() in ("long", "buy") else "short",
                     "hour": None if hour is None else ("00-08" if hour < 8 else "08-16" if hour < 16 else "16-24"),
                     "symbol": str(s.symbol)})
    h = len(rows) // 2
    first, second = rows[:h], rows[h:]
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731

    def cell(sel: list) -> dict:
        return {"n": len(sel), "actual_r": m([r["act"] for r in sel]),
                "model_r": m([r["model"] for r in sel])}

    def bucket(pred) -> dict:
        a, b = [r for r in first if pred(r)], [r for r in second if pred(r)]
        ca, cb = cell(a), cell(b)
        robust = (ca["n"] >= min_bucket and cb["n"] >= min_bucket
                  and all((c[k] or 0) > 0 for c in (ca, cb) for k in ("actual_r", "model_r")))
        return {"first_half": ca, "second_half": cb, "robust": robust}

    out = {"engine": engine, "trades": len(rows), "min_bucket": min_bucket,
           "all": bucket(lambda r: True), "categorical": {}, "terciles": {}}
    for key in ("side", "hour"):
        vals = sorted({r[key] for r in rows if r[key] is not None})
        out["categorical"][key] = {v: bucket(lambda r, k=key, v=v: r[k] == v) for v in vals}
    for name in _SLICE_FEATURES:
        xs = sorted(r["f"][name] for r in first if name in r["f"])
        if len(xs) < 3 * min_bucket or xs[0] == xs[-1]:
            continue
        lo, hi = xs[len(xs) // 3], xs[2 * len(xs) // 3]
        if lo == hi:
            continue
        g = lambda r, nm=name: r["f"].get(nm)  # noqa: E731
        out["terciles"][name] = {
            "cuts_from_first_half": [round(lo, 6), round(hi, 6)],
            "low": bucket(lambda r, g=g, lo=lo: g(r) is not None and g(r) < lo),
            "mid": bucket(lambda r, g=g, lo=lo, hi=hi: g(r) is not None and lo <= g(r) < hi),
            "high": bucket(lambda r, g=g, hi=hi: g(r) is not None and g(r) >= hi),
        }
    out["robust_slices"] = sorted(
        [f"{grp}.{k}.{b}" for grp in ("categorical", "terciles") for k, d in out[grp].items()
         for b, v in d.items() if isinstance(v, dict) and v.get("robust")])
    return out


# ── вход на откате (#pullback-entry-2026-12-05) ─────────────────────────────

def pullback_path(bars: list, q: float, wait_bars: int) -> list | None:
    """Траектория для лимита на откате в q исходных R (0 < q < 1).

    Лимит ждёт wait_bars свечей; не исполнен — None (сделки нет). Стоп, TP1 и
    TP2 на тех же ценах, новый риск = 1 − q; значения в R нового риска:
    x' = (x + q) / (1 − q). Свеча исполнения консервативна: её максимум
    отброшен (мог быть до исполнения), минимум ниже стопа — стоп.
    """
    if not 0 < q < 1:
        raise ValueError("q must be in (0, 1)")
    k = 1.0 - q
    conv = lambda x: (x + q) / k  # noqa: E731
    for i, (up, down, close) in enumerate(bars[: max(1, int(wait_bars))]):
        if down <= -q:
            first = [conv(close), conv(down), conv(close)]
            out = [first]
            if first[1] <= -1.0:
                return out
            for u, d, c in bars[i + 1:]:
                out.append([conv(u), conv(d), conv(c)])
                if out[-1][1] <= -1.0:
                    break
            return out
    return None


def pullback_entry_report(db, *, engine: str = "trend",
                          qs: tuple = (0.25, 0.5), waits: tuple = (12, 48)) -> dict:
    """Лимит на откате вместо входа по сигналу — на ходе цены (модель).

    Мотив из данных, а не из подгонки: 56% трендовых входов выбиваются стопом
    до TP1, и стоп уже исходного только хуже — цена обычно откатывает больше
    чем на половину стопа. Если после отката она чаще идёт к цели, лимит на
    откате берёт тот же ход с меньшим риском. Сетка мала (q × ожидание);
    per_signal — на сигнал (неисполненный = 0), per_fill — на исполненный.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    share = (float(getattr(settings, "TP1_PARTIAL_CLOSE_SHARE", 0.5))
             if bool(getattr(settings, "TP1_PARTIAL_ENABLED", False)) else 0.0)
    rows = []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo = _trade_geometry(s)
        if geo:
            rows.append((geo, mp.get("bars") or []))
    h = len(rows) // 2
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731

    def run(q, wait):
        sig, fills = [], []
        for (st, d1, d2, cost), bars in rows:
            if q == 0:
                r = simulate(bars, r1=d1 / st, r2=d2 / st, lock_r=frac * d1 / st,
                             partial_share=share, cost_r=cost / st)
                sig.append(r); fills.append(r)
                continue
            pb = pullback_path(bars, q, wait)
            if pb is None:
                sig.append(0.0); fills.append(None)
                continue
            k = 1.0 - q
            r1, r2 = (d1 / st + q) / k, (d2 / st + q) / k
            r = simulate(pb, r1=r1, r2=r2, lock_r=frac * r1, partial_share=share,
                         cost_r=cost / (st * k))
            sig.append(r); fills.append(r)

        def half(a, b):
            f = [x for x in fills[a:b] if x is not None]
            return {"n": b - a, "fill_rate": round(len(f) / (b - a), 4) if b > a else None,
                    "per_signal_r": m(sig[a:b]), "per_fill_r": m(f)}
        return {"first_half": half(0, h), "second_half": half(h, len(rows))}

    out = {"engine": engine, "trades": len(rows), "lock_frac": frac,
           "baseline_signal_entry": run(0, 0), "pullback": {}}
    for q in qs:
        for w in waits:
            res = run(float(q), int(w))
            res["robust"] = all((res[k]["per_signal_r"] or 0) > 0 for k in ("first_half", "second_half"))
            out["pullback"][f"q{q}_wait{w}bars"] = res
    return out


# ── есть ли у сигнала направление (#signal-direction-2026-12-05) ────────────

def first_touch(bars: list, up_r: float, down_r: float = -1.0) -> str:
    """Что раньше: +up_r или down_r (в одной свече — down, консервативно)."""
    for u, d, _ in bars:
        if d <= down_r:
            return "down"
        if u >= up_r:
            return "up"
    return "none"


def signal_direction_report(db) -> dict:
    """Предсказывает ли сигнал направление — по каждому движку, по половинам.

    box_1r: что раньше, +1R или −1R исходного стопа. Без умения угадывать
    направление доля «+1R первым» ≈ 0.5; заметно ниже 0.5 в обеих половинах —
    сигнал входит в конце движения, и цена чаще идёт против него.
    inverse_trade: обратная сделка на тех же ценах — цель на нашем стопе, стоп
    на нашем TP1, издержки круга. Это диагностика, а не торговое правило:
    плюс в обеих половинах значит, что сигнал запаздывает, и чинить надо вход,
    а не разворачивать его вслепую.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    by_eng: dict[str, list] = {}
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp:
            continue
        geo = _trade_geometry(s)
        if geo:
            side = "long" if str(s.side).lower() in ("long", "buy") else "short"
            by_eng.setdefault(_engine(str(plan.get("regime") or "")), []).append(
                (geo, mp.get("bars") or [], side))

    def stats(rows: list) -> dict:
        if not rows:
            return {"n": 0}
        box = [first_touch(b, 1.0) for _g, b, _s in rows]
        # (#direction-bias-check-2026-12-05) насколько «−1R первым» создано
        # консервативным правилом: свеча касания задела и +1R, и −1R
        same_bar = 0
        for _g, b, _s in rows:
            for u, d, _c in b:
                if d <= -1.0 or u >= 1.0:
                    same_bar += int(d <= -1.0 and u >= 1.0)
                    break
        sides = {}
        for (_g, _b, sd), t in zip(rows, box):
            sides.setdefault(sd, []).append(t)
        inv = []
        for (st, d1, _d2, cost), bars, _sd in rows:
            r1 = d1 / st
            t = first_touch(bars, r1)
            if t == "up":
                res = -1.0
            elif t == "down":
                res = 1.0 / r1
            else:
                res = -(bars[-1][2] if bars else 0.0) / r1
            inv.append(res - cost / d1)
        n = len(rows)
        return {"n": n,
                "box_1r_up_first": round(box.count("up") / n, 4),
                "box_1r_down_first": round(box.count("down") / n, 4),
                "box_1r_unresolved": round(box.count("none") / n, 4),
                "box_1r_same_bar_both": round(same_bar / n, 4),
                "box_1r_up_first_by_side": {k: {"n": len(v), "up_first": round(v.count("up") / len(v), 4)}
                                            for k, v in sorted(sides.items())},
                "inverse_trade_r": round(sum(inv) / n, 4)}

    out = {}
    for eng, rows in sorted(by_eng.items()):
        h = len(rows) // 2
        out[eng] = {"all": stats(rows), "first_half": stats(rows[:h]), "second_half": stats(rows[h:])}
    return out


# ── ход цены от момента СИГНАЛА (#signal-path-2026-12-05) ───────────────────
#
# Траектории выше начинаются с исполнения лимита. Если исполнение само выбирает
# плохие сделки (лимит берёт тех, к кому цена пришла против нас, а убежавшие
# сигналы истекают неисполненными), то «сигнал против рынка» — свойство входа,
# а не сигнала. Отличить можно только по ВСЕМ сигналам, включая истёкшие: вход
# по рынку на открытии первой свечи после публикации, те же стоп и цели.

# (#market-path-initial-stop-2026-12-10) v1 → v2: исходный стоп у исполненных
# сделок с замком после TP1 брался с замка (см. PATH_VERSION).
SIGNAL_PATH_VERSION = 2


def collect_from_signal(signal, market=None) -> dict | None:
    stop = initial_stop(signal)
    created = signal.created_at
    if not stop or created is None:
        return {"v": SIGNAL_PATH_VERSION, "complete": False, "error": "no_stop_or_time", "attempts": 3}
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    horizon_h = float(getattr(settings, "TP_REACH_PATH_HORIZON_HOURS", 48.0))
    start_ms = (int(created.timestamp() * 1000) // BAR_MS + 1) * BAR_MS
    end_ms = start_ms + int(horizon_h * 3600 * 1000)
    now_ms = int(time.time() * 1000)
    if market is None:
        from services.market_data import MarketDataService

        market = MarketDataService(exchange=getattr(signal, "exchange", None))
    candles: list = []
    since = start_ms
    entry = None
    while since < min(end_ms, now_ms):
        batch = market.ohlcv_since(signal.symbol, TIMEFRAME, since, _FETCH_LIMIT) or []
        batch = [c for c in batch if start_ms <= int(c[0]) < end_ms]
        if not batch:
            break
        candles.extend(batch)
        since = int(batch[-1][0]) + BAR_MS
        entry = float(candles[0][1])
        is_long = str(signal.side).lower() in ("long", "buy")
        if (is_long and entry <= stop) or (not is_long and entry >= stop):
            return {"v": SIGNAL_PATH_VERSION, "complete": False, "error": "open_beyond_stop", "attempts": 3}
        bars = build_path(side=signal.side, entry=entry, stop=stop, candles=candles)
        if bars and bars[-1][1] <= -1.0:
            break
    if entry is None:
        if now_ms < end_ms:
            return None
        return {"v": SIGNAL_PATH_VERSION, "complete": False, "error": "no_candles"}
    bars = build_path(side=signal.side, entry=entry, stop=stop, candles=candles)
    stopped = bool(bars) and bars[-1][1] <= -1.0
    if not stopped and now_ms < end_ms:
        return None
    return {"v": SIGNAL_PATH_VERSION, "tf": TIMEFRAME, "entry": entry, "initial_stop": round(stop, 10),
            "stopped": stopped, "complete": bool(bars), "bars": bars}


def backfill_signal_paths(db, *, limit: int | None = None) -> dict:
    """Траектории от сигнала для закрытых и истёкших сигналов окна."""
    if not bool(getattr(settings, "TP_REACH_PATH_ENABLED", True)):
        return {"collected": 0, "skipped": "disabled"}
    from models.signal import Signal

    limit = int(limit if limit is not None else getattr(settings, "TP_REACH_PATH_SIGNAL_PER_TICK", 5))
    if limit <= 0:
        return {"collected": 0}
    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    done = pending = 0
    # сигналы моложе горизонта не трогаем: иначе каждый тик заново тянул бы
    # свечи по всем свежим сигналам, не продвигаясь по истории
    horizon_h = float(getattr(settings, "TP_REACH_PATH_HORIZON_HOURS", 48.0))
    ripe = datetime.now(timezone.utc) - timedelta(hours=horizon_h)
    q = (db.query(Signal)
         .filter(Signal.status.in_(("closed", "expired")), Signal.created_at >= cutoff,
                 Signal.created_at <= ripe)
         .order_by(Signal.created_at.desc()))
    for s in q.all():
        if done + pending >= limit:
            break
        plan = dict(s.plan_json) if isinstance(s.plan_json, dict) else {}
        sp = plan.get("signal_path") if isinstance(plan.get("signal_path"), dict) else None
        current = bool(sp) and sp.get("v") == SIGNAL_PATH_VERSION
        if current and (sp.get("complete") or int(sp.get("attempts", 0)) >= 3):
            continue
        prev_attempts = int(sp.get("attempts", 0)) if current else 0
        try:
            path = collect_from_signal(s)
        except Exception as exc:  # noqa: BLE001
            path = {"v": SIGNAL_PATH_VERSION, "complete": False, "error": str(exc)[:200],
                    "attempts": prev_attempts + 1}
        if path is None:
            pending += 1
            continue
        if not path.get("complete"):
            path["attempts"] = max(int(path.get("attempts", 0)), prev_attempts + 1)
        plan["signal_path"] = path
        s.plan_json = plan
        done += 1
    if done:
        db.flush()
    return {"collected": done, "pending_horizon": pending}


def signal_entry_report(db) -> dict:
    """Исполненные против неисполненных — от момента сигнала, по движкам.

    Для каждой группы: доля «+1R раньше −1R» и ожидание плана (стоп → TP1 →
    замок → TP2) при входе по рынку в момент сигнала, издержки тейкера, по
    половинам. Если у неисполненных доля заметно выше, чем у исполненных, —
    сигнал видит направление, а лимит набирает проигравших.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    fee = float(getattr(settings, "FUTURES_TAKER_FEE", 0.0005))
    cost_pct = (fee * 2 + float(getattr(settings, "SLIPPAGE_BUFFER_PCT", 0.0))) * 100
    groups: dict[tuple[str, str], list] = {}
    pending = {"collected": 0, "missing": 0}
    for s in (db.query(Signal).filter(Signal.status.in_(("closed", "expired")),
                                      Signal.created_at >= cutoff)
              .order_by(Signal.created_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        sp = usable_path(plan, s.side, key="signal_path")
        if not sp:
            pending["missing"] += 1
            continue
        pending["collected"] += 1
        entry, stop = float(sp.get("entry") or 0), float(sp.get("initial_stop") or 0)
        tp = s.tp_json if isinstance(s.tp_json, dict) else {}
        try:
            tp1, tp2 = float(tp.get("tp1")), float(tp.get("tp2"))
        except (TypeError, ValueError):
            continue
        sign = 1.0 if str(s.side).lower() in ("long", "buy") else -1.0
        risk = abs(entry - stop)
        if entry <= 0 or risk <= 0:
            continue
        r1, r2 = sign * (tp1 - entry) / risk, sign * (tp2 - entry) / risk
        if r1 <= 0 or r2 <= r1:
            continue   # на открытии цель уже пройдена — входа по плану нет
        bars = sp.get("bars") or []
        ev = simulate(bars, r1=r1, r2=r2, lock_r=frac * r1, cost_r=cost_pct / (risk / entry * 100))
        fill = "filled" if s.status == "closed" else "not_filled"
        eng = _engine(str(plan.get("regime") or ""))
        groups.setdefault((eng, fill), []).append((first_touch(bars, 1.0), ev))

    def stats(rows):
        if not rows:
            return {"n": 0}
        n = len(rows)
        return {"n": n, "box_1r_up_first": round(sum(1 for t, _ in rows if t == "up") / n, 4),
                "plan_ev_r_taker": round(sum(e for _, e in rows) / n, 4)}

    out: dict = {"signal_paths": pending}
    for (eng, fill), rows in sorted(groups.items()):
        h = len(rows) // 2
        out.setdefault(eng, {})[fill] = {"all": stats(rows), "first_half": stats(rows[:h]),
                                         "second_half": stats(rows[h:])}
    return out


# ── что стало с отсечёнными кандидатами (#blocked-outcomes-2026-12-05) ──────

def _first_touch_pct(candles: list, i0: int, *, side: str, box_pct: float, horizon_bars: int):
    """Вход по открытию свечи i0; что раньше: +box% по сделке или −box%.

    Возвращает (исход, mfe%, mae%); в одной свече — «down» (консервативно)."""
    if i0 >= len(candles):
        return None
    entry = float(candles[i0][1])
    if entry <= 0:
        return None
    is_long = side == "long"
    mfe = mae = 0.0
    outcome = "none"
    for c in candles[i0:i0 + horizon_bars]:
        hi, lo = float(c[2]), float(c[3])
        up = (hi - entry) / entry * 100 if is_long else (entry - lo) / entry * 100
        dn = (lo - entry) / entry * 100 if is_long else (entry - hi) / entry * 100
        mfe, mae = max(mfe, up), min(mae, dn)
        if outcome == "none":
            if dn <= -box_pct:
                outcome = "down"
            elif up >= box_pct:
                outcome = "up"
    return outcome, mfe, mae


def blocked_outcomes(db, *, hours: float = 48.0, box_pct: float = 1.2,
                     horizon_h: float = 24.0, market=None) -> dict:
    """Отсечённые гейтами кандидаты за последние `hours` часов — что было бы.

    Вход по рынку на открытии 5m-свечи после события; исход — что раньше,
    ±box_pct по направлению сделки (без наших стопов и целей), плюс медианы
    MFE/MAE за горизонт. Повторы (символ × сторона × отказ × 15 минут)
    схлопываются. Для target_below_stop дополнительно — дошла ли цена до TP1
    раньше стопа на ценах самого плана. Ничего не меняет.
    """
    from models.intelligence_event import IntelligenceEvent

    since = datetime.now(timezone.utc) - timedelta(hours=float(hours))
    rows = (db.query(IntelligenceEvent)
            .filter(IntelligenceEvent.created_at >= since,
                    IntelligenceEvent.status.in_(("blocked", "rejected")),
                    IntelligenceEvent.action.in_(("long", "short")))
            .order_by(IntelligenceEvent.created_at.asc()).all())
    seen, events = set(), []
    for e in rows:
        ts = e.created_at
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        key = (e.symbol, e.action, e.decision, int(ts.timestamp()) // 900)
        if key in seen:
            continue
        seen.add(key)
        events.append((e, ts))
    if market is None:
        from services.market_data import MarketDataService

        market = MarketDataService()
    horizon_bars = int(float(horizon_h) * 12)
    now_ms = int(time.time() * 1000)
    candles_by_sym: dict[str, list] = {}
    for sym in sorted({e.symbol for e, _ in events}):
        t0 = min(int(ts.timestamp() * 1000) for e, ts in events if e.symbol == sym)
        since_ms = (t0 // BAR_MS) * BAR_MS
        out: list = []
        guard = 0
        while since_ms < now_ms and guard < 40:
            guard += 1
            try:
                batch = market.ohlcv_since(sym, TIMEFRAME, since_ms, _FETCH_LIMIT) or []
            except Exception:  # noqa: BLE001
                break
            batch = [c for c in batch if int(c[0]) >= since_ms]
            if not batch:
                break
            out.extend(batch)
            since_ms = int(batch[-1][0]) + BAR_MS
        candles_by_sym[sym] = out
    groups: dict[tuple, list] = {}
    geo: dict[str, list] = {}
    tz_failed: dict[tuple, list] = {}
    adx_bands: dict[tuple, list] = {}
    for e, ts in events:
        cs = candles_by_sym.get(e.symbol) or []
        start = (int(ts.timestamp() * 1000) // BAR_MS + 1) * BAR_MS
        i0 = next((i for i, c in enumerate(cs) if int(c[0]) >= start), None)
        if i0 is None:
            continue
        res = _first_touch_pct(cs, i0, side=e.action, box_pct=float(box_pct), horizon_bars=horizon_bars)
        if res is None:
            continue
        bucket = ts.strftime("%m-%d %H:00")[:-5] + f"{(ts.hour // 6) * 6:02d}h"
        groups.setdefault((e.decision or "?", e.action, bucket), []).append(res)
        p = e.payload_json if isinstance(e.payload_json, dict) else {}
        # (#blocked-why-2026-12-05) какое условие резало и при каком ADX
        if e.decision == "tz_entry_conditions":
            for f in (p.get("failed") or []):
                tz_failed.setdefault((e.action, str(f).split(":")[0]), []).append(res[0])
        adx = p.get("adx")
        if isinstance(adx, (int, float)):
            band = "adx<25" if adx < 25 else "adx25-40" if adx < 40 else "adx>=40"
            adx_bands.setdefault((e.action, band), []).append(res[0])
        if e.decision == "target_below_stop" and p.get("entry") and p.get("stop") and p.get("tp1"):
            entry, stop, tp1 = float(p["entry"]), float(p["stop"]), float(p["tp1"])
            s_pct = abs(entry - stop) / entry * 100
            t_pct = abs(tp1 - entry) / entry * 100
            r = _first_touch_pct(cs, i0, side=e.action, box_pct=1e9, horizon_bars=horizon_bars)
            if r:
                # TP1 раньше стопа: MFE дошёл до цели до того, как MAE дошёл до стопа
                t = _first_touch_asym(cs, i0, side=e.action, up_pct=t_pct, down_pct=s_pct,
                                      horizon_bars=horizon_bars)
                geo.setdefault(bucket, []).append(t)

    def med(v):
        v = sorted(v)
        return round(v[len(v) // 2], 3) if v else None

    out = {"hours": hours, "box_pct": box_pct, "horizon_h": horizon_h,
           "events_deduped": len(events), "by_decision": {}}
    for (dec, side, bucket), rs in sorted(groups.items()):
        n = len(rs)
        out["by_decision"].setdefault(dec, {}).setdefault(side, {})[bucket] = {
            "n": n, "box_up_first": round(sum(1 for r in rs if r[0] == "up") / n, 3),
            "box_down_first": round(sum(1 for r in rs if r[0] == "down") / n, 3),
            "median_mfe_pct": med([r[1] for r in rs]), "median_mae_pct": med([r[2] for r in rs])}
    def share(v):
        return {"n": len(v), "box_up_first": round(v.count("up") / len(v), 3),
                "box_down_first": round(v.count("down") / len(v), 3)}

    out["tz_failed_condition"] = {f"{sd}.{c}": share(v) for (sd, c), v in sorted(tz_failed.items())}
    out["by_adx_1h"] = {f"{sd}.{b}": share(v) for (sd, b), v in sorted(adx_bands.items())}
    out["target_below_stop_tp1_before_stop"] = {
        b: {"n": len(v), "tp1_first": round(v.count("up") / len(v), 3),
            "stop_first": round(v.count("down") / len(v), 3)} for b, v in sorted(geo.items()) if v}
    return out


def _first_touch_asym(candles, i0, *, side, up_pct, down_pct, horizon_bars):
    entry = float(candles[i0][1])
    is_long = side == "long"
    for c in candles[i0:i0 + horizon_bars]:
        hi, lo = float(c[2]), float(c[3])
        up = (hi - entry) / entry * 100 if is_long else (entry - lo) / entry * 100
        dn = (lo - entry) / entry * 100 if is_long else (entry - hi) / entry * 100
        if dn <= -down_pct:
            return "down"
        if up >= up_pct:
            return "up"
    return "none"


# ── дать прибыли бежать: варианты лестницы (#ladder-variants-2026-12-05) ────

def simulate_trail(bars: list, *, r1: float | None, k: float, cost_r: float = 0.0) -> float:
    """Без TP2: после TP1 (или сразу, если r1 None) стоп тянется за пиком на k R.

    До TP1 — исходный стоп −1R. После TP1 стоп = max(TP1, пик − k). Внутри
    свечи сначала проверяется стоп по пику ПРОШЛЫХ свечей, потом пик
    обновляется — консервативно. Горизонт кончился — по закрытию, не ниже стопа.
    """
    if not bars:
        return 0.0
    i, n = 0, len(bars)
    if r1 is not None:
        while i < n:
            up, down, _ = bars[i]
            if down <= -1.0:
                return -1.0 - cost_r
            if up >= r1:
                break
            i += 1
        else:
            return bars[-1][2] - cost_r
        floor, peak, i = r1, r1, i + 1
    else:
        floor, peak = -1.0, 0.0
    for up, down, _ in bars[i:]:
        stop = max(floor, peak - k)
        if down <= stop:
            return stop - cost_r
        peak = max(peak, up)
    return max(bars[-1][2], max(floor, peak - k)) - cost_r


def ladder_variants_report(db, *, engine: str = "trend") -> dict:
    """Та же выборка траекторий, разные выходы — по половинам.

    current — как сейчас (TP1 → замок → TP2). tp1_only — всё на TP1.
    trail_after_tp1_k — без TP2, после TP1 стоп за пиком на k R (не ниже TP1).
    trail_no_tp1_k — без целей вовсе: исходный стоп, затем за пиком на k R.
    Траектории обрываются касанием исходного стопа или 48 ч — хвост длинного
    тренда за 48 ч не виден, оценка раннеров снизу.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    rows = []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo = _trade_geometry(s)
        if geo:
            st, d1, d2, cost = geo
            rows.append((d1 / st, d2 / st, cost / st, mp.get("bars") or []))
    variants = {
        "current": lambda r1, r2, c, b: simulate(b, r1=r1, r2=r2, lock_r=frac * r1, cost_r=c),
        "tp1_only": lambda r1, r2, c, b: simulate(b, r1=r1, r2=r1, lock_r=r1, cost_r=c),
    }
    for k in (1.0, 2.0, 3.0):
        variants[f"trail_after_tp1_{k:g}R"] = (
            lambda r1, r2, c, b, k=k: simulate_trail(b, r1=r1, k=k, cost_r=c))
    for k in (1.5, 2.5):
        variants[f"trail_no_tp1_{k:g}R"] = (
            lambda r1, r2, c, b, k=k: simulate_trail(b, r1=None, k=k, cost_r=c))
    h = len(rows) // 2
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
    out = {"engine": engine, "trades": len(rows), "variants": {}}
    for name, fn in variants.items():
        res = [fn(r1, r2, c, b) for r1, r2, c, b in rows]
        srt = sorted(res)
        out["variants"][name] = {"ev_r": m(res), "ev_r_halves": [m(res[:h]), m(res[h:])],
                                 "median_r": round(srt[len(srt) // 2], 4) if srt else None,
                                 "best_5pct_r": m(srt[-max(1, len(srt) // 20):])}
    return out


# ── ширина рынка на входе (#breadth-2026-12-05) ─────────────────────────────

def _breadth_index(db, since):
    """{side: [(ts, symbol)], отсортировано} — кандидаты в сторону по всем символам."""
    from models.intelligence_event import IntelligenceEvent

    idx: dict[str, list] = {"long": [], "short": []}
    q = (db.query(IntelligenceEvent.created_at, IntelligenceEvent.symbol, IntelligenceEvent.action)
         .filter(IntelligenceEvent.created_at >= since,
                 IntelligenceEvent.action.in_(("long", "short"))))
    for ts, sym, act in q.all():
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        idx[act].append((ts.timestamp(), sym))
    for v in idx.values():
        v.sort()
    return idx


def breadth_at(idx: dict, side: str, ts: float, symbol: str, window_sec: float = 1800.0) -> int:
    """Сколько ДРУГИХ символов система хотела торговать в ту же сторону за окно до ts."""
    import bisect

    v = idx.get(side) or []
    lo = bisect.bisect_left(v, (ts - window_sec, ""))
    hi = bisect.bisect_right(v, (ts, "\uffff"))
    return len({s for _t, s in v[lo:hi] if s != symbol})


def breadth_report(db, *, engine: str = "trend", window_min: float = 30.0) -> dict:
    """Результат входа по ширине рынка: сколько других символов в ту же сторону.

    Гипотеза: тренд рынка (как обвал 03–05.12: все 15 символов в шорт) отличается
    от пилы боковика тем, что движется весь рынок, а не один символ. Пороги
    терцилей — из первой половины, проверка на второй; журнал и модель.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)
    idx = _breadth_index(db, cutoff - timedelta(days=3))
    rows = []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo, act = _trade_geometry(s), _actual_r(s, plan)
        if not geo or act is None or s.created_at is None:
            continue
        st, d1, d2, cost = geo
        model = simulate(mp.get("bars") or [], r1=d1 / st, r2=d2 / st, lock_r=frac * d1 / st,
                         cost_r=cost / st)
        ts = s.created_at if s.created_at.tzinfo else s.created_at.replace(tzinfo=timezone.utc)
        side = "long" if str(s.side).lower() in ("long", "buy") else "short"
        b = breadth_at(idx, side, ts.timestamp(), s.symbol, window_min * 60)
        rows.append({"b": b, "act": act, "model": model, "box": first_touch(mp.get("bars") or [], 1.0)})
    h = len(rows) // 2
    first, second = rows[:h], rows[h:]
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731

    def cell(sel):
        return {"n": len(sel), "actual_r": m([r["act"] for r in sel]),
                "model_r": m([r["model"] for r in sel]),
                "box_up_first": round(sum(1 for r in sel if r["box"] == "up") / len(sel), 3) if sel else None}

    xs = sorted(r["b"] for r in first)
    out = {"engine": engine, "trades": len(rows), "window_min": window_min,
           "breadth_distribution_first_half": {"min": xs[0] if xs else None,
                                               "median": xs[len(xs) // 2] if xs else None,
                                               "max": xs[-1] if xs else None}}
    if len(xs) >= 9:
        lo, hi = xs[len(xs) // 3], xs[2 * len(xs) // 3]
        if hi <= lo:
            hi = lo + 1
        bands = {f"low(<{lo})": lambda r: r["b"] < lo,
                 f"mid({lo}..{hi - 1})": lambda r: lo <= r["b"] < hi,
                 f"high(>={hi})": lambda r: r["b"] >= hi}
        out["bands"] = {name: {"first_half": cell([r for r in first if f(r)]),
                               "second_half": cell([r for r in second if f(r)])}
                        for name, f in bands.items()}
    return out


def _r_outcome(candles, i0, *, side, entry, risk_pct, target_pct, horizon_bars):
    """R сделки от entry: стоп risk_pct, цель target_pct; стоп раньше цели в одной свече."""
    is_long = side == "long"
    last = None
    for c in candles[i0:i0 + horizon_bars]:
        hi, lo = float(c[2]), float(c[3])
        fav = (hi - entry) / entry * 100 if is_long else (entry - lo) / entry * 100
        adv = (entry - lo) / entry * 100 if is_long else (hi - entry) / entry * 100
        if adv >= risk_pct:
            return -1.0
        if fav >= target_pct:
            return target_pct / risk_pct
        last = float(c[4])
    if last is None:
        return None
    move = (last - entry) / entry * 100 if is_long else (entry - last) / entry * 100
    return max(move / risk_pct, -1.0)


def geometry_vol_report(db, *, days: float = 45.0, horizon_h: float = 24.0,
                        candles_fn=None) -> dict:
    """(#geometry-vol-2026-12-05) Кандидаты, отсечённые target_below_stop, по
    волатильности.

    TP1 живёт в коридоре TP1_MIN_PCT..TP1_MAX_PCT (в процентах), а стоп — за
    KAMA часовика и растёт с волатильностью. Когда ATR растёт в разы, TP1
    упирается в потолок и гейт «TP1 ≥ 1R» отсекает все трендовые планы.
    Вопрос: при широком стопе кандидаты тоже проигрывают — или там другая
    картина и гейт молчит из-за несогласованных единиц?

    Вход — открытие 5m-свечи после события, стоп плана; цели: TP1 плана, 1R,
    2R; без цели за горизонт — по закрытию. Нетто издержек в R. Повторы
    (символ × сторона × час) схлопнуты. Полосы ширины стопа и половины окна —
    отчётные, ничего не меняет.
    """
    from models.intelligence_event import IntelligenceEvent
    from services import tp_reachability

    since = datetime.now(timezone.utc) - timedelta(days=float(days))
    rows = (db.query(IntelligenceEvent)
            .filter(IntelligenceEvent.created_at >= since,
                    IntelligenceEvent.decision.in_(("target_below_stop", "target_below_stop_shadow")),
                    IntelligenceEvent.action.in_(("long", "short")))
            .order_by(IntelligenceEvent.created_at.asc()).all())
    seen, events = set(), []
    for e in rows:
        p = e.payload_json if isinstance(e.payload_json, dict) else {}
        try:
            entry, stop, tp1 = float(p["entry"]), float(p["stop"]), float(p["tp1"])
        except (KeyError, TypeError, ValueError):
            continue
        ts = e.created_at
        if ts is None or entry <= 0:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        key = (e.symbol, e.action, int(ts.timestamp()) // 3600)
        if key in seen:
            continue
        seen.add(key)
        s_pct = abs(entry - stop) / entry * 100
        t_pct = abs(tp1 - entry) / entry * 100
        if s_pct <= 0 or t_pct <= 0:
            continue
        events.append((e.symbol, e.action, ts, s_pct, t_pct))
    if candles_fn is None:
        from services import candle_store

        def candles_fn(sym):
            return candle_store.get(sym, tf=TIMEFRAME, days=float(days) + 1.5)

    horizon_bars = int(float(horizon_h) * 12)
    cache: dict[str, list] = {}
    recs = []
    for sym, side, ts, s_pct, t_pct in events:
        if sym not in cache:
            try:
                cache[sym] = candles_fn(sym) or []
            except Exception:  # noqa: BLE001 — нет свечей: событие пропускается
                cache[sym] = []
        cs = cache[sym]
        start = (int(ts.timestamp() * 1000) // BAR_MS + 1) * BAR_MS
        i0 = next((i for i, c in enumerate(cs) if int(c[0]) >= start), None)
        if i0 is None or i0 + horizon_bars > len(cs):
            continue  # горизонт ещё не прошёл
        entry = float(cs[i0][1])
        cost_r = tp_reachability.round_trip_cost_pct(sym) / s_pct
        rs = {}
        for name, tgt in (("plan_tp1", t_pct), ("at_1r", s_pct), ("at_2r", 2 * s_pct)):
            r = _r_outcome(cs, i0, side=side, entry=entry, risk_pct=s_pct, target_pct=tgt,
                           horizon_bars=horizon_bars)
            if r is None:
                break
            rs[name] = r - cost_r
        else:
            band = "stop<1.5%" if s_pct < 1.5 else "stop1.5-3%" if s_pct < 3.0 else "stop>=3%"
            recs.append({"ts": ts, "side": side, "band": band, "day": ts.date().isoformat(),
                         "t_over_s": t_pct / s_pct, **rs})
    out = {"days": days, "horizon_h": horizon_h, "events_deduped": len(events),
           "measured": len(recs), "groups": {}}
    if not recs:
        return out
    cut = sorted(r["ts"] for r in recs)[len(recs) // 2]

    def summ(v):
        n = len(v)
        res = {"n": n, "days_with_events": len({r["day"] for r in v}),
               "median_tp1_over_stop": round(sorted(r["t_over_s"] for r in v)[n // 2], 3)}
        for k in ("plan_tp1", "at_1r", "at_2r"):
            res[f"avg_r_{k}"] = round(sum(r[k] for r in v) / n, 3)
        return res

    for band in ("stop<1.5%", "stop1.5-3%", "stop>=3%"):
        for side in ("long", "short"):
            v = [r for r in recs if r["band"] == band and r["side"] == side]
            if not v:
                continue
            out["groups"][f"{side}.{band}"] = {
                "all": summ(v),
                "first_half": summ([r for r in v if r["ts"] < cut]) if any(r["ts"] < cut for r in v) else None,
                "second_half": summ([r for r in v if r["ts"] >= cut]) if any(r["ts"] >= cut for r in v) else None,
            }
    out["split_at"] = cut.isoformat()
    return out


# ── диагностика движка: где теряется R (#engine-diagnosis-2026-12-05) ────────

def _tp_only(bars: list, r: float, cost_r: float) -> float:
    """Весь объём на цели r, исходный стоп; горизонт — по закрытию."""
    return simulate(bars, r1=r, r2=r, lock_r=r, cost_r=cost_r)


def _time_exit(bars: list, n: int, cost_r: float) -> float:
    """Стоп −1R, иначе выход по закрытию n-й свечи (5m)."""
    for i, (up, down, close) in enumerate(bars):
        if down <= -1.0:
            return -1.0 - cost_r
        if i == n - 1:
            return close - cost_r
    return (bars[-1][2] if bars else 0.0) - cost_r


def engine_diagnosis_report(db, *, engine: str = "scalp") -> dict:
    """Где движок теряет: вход, геометрия или издержки — по половинам.

    journal — факт в R (closed_net_pnl / убыток стопа), издержки круга в R
    (cost% / стоп%) и «брутто» = факт + издержки. direction — +1R раньше −1R и
    TP1 раньше стопа против безубыточной доли p* = (1 + c) / (r1 + 1) для
    выхода целиком на TP1. exits — сетка (цель в R × стоп k × исходный) и выход
    по времени; клетка выбирается по ПЕРВОЙ половине, отчёт — её вторая
    половина (walk-forward), плюс число клеток в плюсе в обеих половинах.
    Ничего не меняет.
    """
    from models.signal import Signal

    window = float(getattr(settings, "ML_TRAIN_WINDOW_DAYS", 65.0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    rows = []
    for s in (db.query(Signal).filter(Signal.status == "closed", Signal.closed_at >= cutoff)
              .order_by(Signal.closed_at.asc()).all()):
        plan = s.plan_json if isinstance(s.plan_json, dict) else {}
        mp = usable_path(plan, s.side)
        if not mp or _engine(str(plan.get("regime") or "")) != engine:
            continue
        geo = _trade_geometry(s)
        if not geo:
            continue
        rows.append({"geo": geo, "bars": mp.get("bars") or [], "actual": _actual_r(s, plan),
                     "side": "long" if str(s.side).lower() in ("long", "buy") else "short",
                     "regime": str(plan.get("regime") or ""), "reason": str(s.closed_reason or "unknown")})
    out: dict = {"engine": engine, "trades": len(rows)}
    if not rows:
        return out
    h = len(rows) // 2
    halves = (rows[:h], rows[h:])
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731

    def med(v):
        v = sorted(v)
        return round(v[len(v) // 2], 4) if v else None

    # A. журнал
    def journal(rs):
        act = [(r["actual"], r["geo"][3] / r["geo"][0]) for r in rs if r["actual"] is not None]
        return {"n": len(act), "actual_r": m([a for a, _ in act]), "cost_r": m([c for _, c in act]),
                "gross_r": m([a + c for a, c in act])}

    out["geometry"] = {"median_stop_pct": med([r["geo"][0] for r in rows]),
                       "median_tp1_pct": med([r["geo"][1] for r in rows]),
                       "median_tp2_pct": med([r["geo"][2] for r in rows]),
                       "cost_pct": med([r["geo"][3] for r in rows]),
                       "median_tp1_r": med([r["geo"][1] / r["geo"][0] for r in rows]),
                       "median_cost_r": med([r["geo"][3] / r["geo"][0] for r in rows])}
    out["journal"] = {"all": journal(rows), "halves": [journal(x) for x in halves]}
    reasons: dict[str, list] = {}
    for r in rows:
        if r["actual"] is not None:
            reasons.setdefault(r["reason"], []).append(r["actual"])
    out["journal"]["by_close_reason"] = {k: {"n": len(v), "actual_r": m(v)}
                                        for k, v in sorted(reasons.items(), key=lambda kv: -len(kv[1]))}

    # B. направление
    def direction(rs):
        if not rs:
            return {"n": 0}
        box = [first_touch(r["bars"], 1.0) for r in rs]
        tp1 = [first_touch(r["bars"], r["geo"][1] / r["geo"][0]) for r in rs]
        pstar = [(1 + r["geo"][3] / r["geo"][0]) / (r["geo"][1] / r["geo"][0] + 1) for r in rs]
        return {"n": len(rs), "box_1r_up_first": round(box.count("up") / len(rs), 4),
                "tp1_before_stop": round(tp1.count("up") / len(rs), 4),
                "breakeven_share_tp1_only": m(pstar)}

    out["direction"] = {"all": direction(rows), "halves": [direction(x) for x in halves],
                        "by_side": {sd: direction([r for r in rows if r["side"] == sd])
                                    for sd in ("long", "short")},
                        "by_regime": {rg: direction([r for r in rows if r["regime"] == rg])
                                      for rg in sorted({r["regime"] for r in rows})}}

    # C. текущая лестница: брутто и нетто
    frac = min(max(float(getattr(settings, "POST_TP1_LOCK_FRAC", 0.0) or 0.0), 0.0), 1.0)

    def ladder(rs, with_cost):
        v = []
        for r in rs:
            st, d1, d2, cost = r["geo"]
            r1, r2 = d1 / st, d2 / st
            v.append(simulate(r["bars"], r1=r1, r2=r2, lock_r=frac * r1,
                              cost_r=(cost / st) if with_cost else 0.0))
        return m(v)

    out["current_ladder_model"] = {"net_r": [ladder(x, True) for x in halves],
                                   "gross_r": [ladder(x, False) for x in halves]}

    # D. сетка выходов, walk-forward по половинам
    cells = {}
    for k in (1.0, 0.75, 0.5):
        for tgt in (0.5, 0.75, 1.0, 1.5, 2.0):
            cells[f"stop{k:g}_t{tgt:g}R"] = (
                lambda r, k=k, tgt=tgt: _tp_only(rescale(r["bars"], k), tgt, r["geo"][3] / (r["geo"][0] * k)))
        for n in (3, 6, 12, 24):
            cells[f"stop{k:g}_time{n * 5}m"] = (
                lambda r, k=k, n=n: _time_exit(rescale(r["bars"], k), n, r["geo"][3] / (r["geo"][0] * k)))
    grid = {}
    for name, fn in cells.items():
        a, b = [fn(r) for r in halves[0]], [fn(r) for r in halves[1]]
        grid[name] = [m(a), m(b)]
    first_best = max(grid, key=lambda k: grid[k][0] if grid[k][0] is not None else -9)
    both_pos = sorted(k for k, (a, b) in grid.items() if (a or 0) > 0 and (b or 0) > 0)
    names = list(grid)
    ra = {k: i for i, k in enumerate(sorted(names, key=lambda k: grid[k][0] or -9))}
    rb = {k: i for i, k in enumerate(sorted(names, key=lambda k: grid[k][1] or -9))}
    n = len(names)
    rank_corr = 1 - 6 * sum((ra[k] - rb[k]) ** 2 for k in names) / (n * (n * n - 1)) if n > 2 else None
    out["exits"] = {"grid_halves": grid, "chosen_on_first_half": first_best,
                    "its_second_half": grid[first_best][1],
                    "cells_positive_both_halves": both_pos,
                    "rank_corr_halves": round(rank_corr, 3) if rank_corr is not None else None}
    return out
