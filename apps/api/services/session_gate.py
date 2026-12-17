"""Окна входа каскада по времени — гейт сессий (#session-gate-2026-12-17).

Разбор signals.json 17.12: 1510 закрытых сделок каскада 12.06–16.12 (бумага и
dry_run), −0.118R на сделку (до издержек +0.023R, издержки 0.141R). R —
closed_net_pnl / |net_pnl_stop|; closed_net_pnl уже содержит частичные выходы
TP1/TP2 (signal_lifecycle._realized_parts), второй раз их не прибавлять. Время
входа — plan.execution.opened_at. Проверка — две половины по времени (граница
07.10) и правило «блокировать худшее прошлого» помесячно.

  Часы UTC по отдельности — шум. Расстановка часов в половинах совпадает на
  −0.03, как у случайных перестановок; правило «4 худших часа прошлого»
  сняло бы сделки со средним −0.077R при среднем тех месяцев −0.117R. Ночь
  21–24 UTC: −0.33R в 1-й половине, +0.26R во 2-й. Часы не блокируются.

  Держатся в обеих половинах — найдены на тех же данных, поэтому гипотезы:
    asia     00–08 UTC: −0.22 / −0.19R, минус в 6 из 7 месяцев; против
             остального −0.13R, 95% по дням [−0.26; +0.01];
    sun_mon  вс и пн UTC: −0.21R против остальных дней [−0.34; −0.07];
             «худший день прошлого» каждый месяц был понедельником и снял бы
             179 сделок с −48.2R из −139.4R за авг–дек (в декабре +4.0R).
  Эффекты не пересекаются (Азия в будни −0.18 против −0.02R; вс/пн вне Азии
  −0.28R). На входе окна не отличаются (спред, стакан, CVD, волатильность,
  объём, ADX, ML-скор): Азия хуже в 22 из 24 третей этих признаков, размер
  стопа и среднего плюса тот же, меньше доля побед (46% против 52%). Без обоих
  окон остаток на тех же данных всё равно −0.020R: перевеса фильтр не создаёт.

Правило проверки вперёд задано до неё (сделки с FORWARD_SINCE, без фантомов —
закрытий за пределом собственного максимума): часть принимается, если внутри
окна и вне его по ≥ MIN_N сделок, разница среднего R ≤ MAX_DIFF_R и верх 95%
интервала (бутстрэп по дням UTC) < 0; отклоняется, если разница ≥ 0 или
внутри набралось MAX_N без принятия. Иначе — сбор. Пороги после замера не
двигаются.

Режим SESSION_GATE_MODE: off | shadow | enforce. В shadow вердикт пишется в
план, вход не трогается; в enforce вход не открывается в окнах частей
SESSION_GATE_PARTS. Дончиан гейт не трогает: дневка входит на закрытии свечи
в 00:00 UTC — всегда «в Азии», и её перевес проверен подбором в эти часы.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime, timezone

from core.config import settings

PARTS: tuple[str, ...] = ("asia", "sun_mon")
ASIA_HOURS_UTC = frozenset(range(0, 8))
SUN_MON_UTC = frozenset({6, 0})  # datetime.weekday(): пн = 0 … вс = 6

FORWARD_SINCE = datetime(2026, 12, 18, tzinfo=timezone.utc)
MIN_N = 150
MAX_N = 600
MAX_DIFF_R = -0.10
BOOT = 4000
SEED = 20261217


def mode() -> str:
    value = str(getattr(settings, "SESSION_GATE_MODE", "shadow") or "shadow").lower().strip()
    return value if value in ("off", "shadow", "enforce") else "shadow"


def enforced_parts() -> tuple[str, ...]:
    """Части, которые блокируют в enforce. Неизвестные имена отбрасываются."""
    raw = str(getattr(settings, "SESSION_GATE_PARTS", "") or "")
    want = {p.strip().lower() for p in raw.split(",") if p.strip()}
    return tuple(p for p in PARTS if p in want)


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def windows(moment: datetime) -> dict[str, bool]:
    ts = _utc(moment)
    return {"asia": ts.hour in ASIA_HOURS_UTC, "sun_mon": ts.weekday() in SUN_MON_UTC}


def evaluate(now: datetime | None = None) -> dict | None:
    """Вердикт на момент входа. None — гейт выключен."""
    current = mode()
    if current == "off":
        return None
    ts = _utc(now or datetime.now(timezone.utc))
    inside = windows(ts)
    parts = enforced_parts()
    would_block = any(inside[p] for p in parts)
    return {
        "mode": current,
        "at": ts.isoformat(),
        "hour_utc": ts.hour,
        "dow_utc": ts.weekday(),
        **inside,
        "parts": list(parts),
        # Вердикт независимо от режима — тень сравнивается с исходами по нему.
        "would_block": would_block,
        "blocks": current == "enforce" and would_block,
    }


# ── замер ────────────────────────────────────────────────────────────────────

def _ts(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return _utc(value)
    try:
        out = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return _utc(out)


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _phantom(row: dict, lifecycle: dict) -> bool:
    """Закрытие за пределом собственного максимума — артефакт учёта, не сделка."""
    side = str(row.get("side") or "").lower()
    exit_price = _num(lifecycle.get("exit_price"))
    exit_price = _num(row.get("closed_exit_price")) if exit_price is None else exit_price
    peak = _num(lifecycle.get("max_profit_price"))
    if side not in ("long", "short") or not exit_price or not peak or exit_price <= 0 or peak <= 0:
        return False
    return exit_price > peak * (1 + 1e-6) if side == "long" else exit_price < peak * (1 - 1e-6)


def trade_of(row: dict) -> dict | None:
    """Закрытая сделка для замера: время входа, окна, R. None — не годится."""
    plan = row.get("plan") if isinstance(row.get("plan"), dict) else {}
    lifecycle = plan.get("lifecycle") if isinstance(plan.get("lifecycle"), dict) else {}
    net = _num(row.get("closed_net_pnl"))
    stop = _num(row.get("net_pnl_stop"))
    stop = _num(plan.get("net_pnl_stop")) if stop is None else stop
    if net is None or stop is None or stop >= 0 or _phantom(row, lifecycle):
        return None
    execution = plan.get("execution") if isinstance(plan.get("execution"), dict) else {}
    t = _ts(execution.get("opened_at")) or _ts(lifecycle.get("first_seen_at")) or _ts(row.get("created_at"))
    if t is None:
        return None
    # Сделка, прошедшая через гейт, судится по его вердикту на момент входа:
    # замер обязан мерить ровно то, что гейт заблокировал бы.
    gate = plan.get("session_gate") if isinstance(plan.get("session_gate"), dict) else {}
    inside = {p: bool(gate[p]) for p in PARTS} if all(p in gate for p in PARTS) else windows(t)
    return {"id": row.get("id"), "t": t, "day": t.date().isoformat(), "r": net / abs(stop), **inside}


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _rnd(value: float | None, nd: int = 3) -> float | None:
    return None if value is None else round(value, nd)


def summarize(trades: list[dict], part: str, *, boot: int = BOOT, seed: int = SEED) -> dict:
    """Окно part против остального: средние R, разница, 95% бутстрэпа по дням UTC
    (сделки одного дня — одно событие рынка, независимых наблюдений меньше,
    чем сделок)."""
    inside = [x["r"] for x in trades if x[part]]
    outside = [x["r"] for x in trades if not x[part]]
    r_in, r_out = _mean(inside), _mean(outside)
    diff = None if r_in is None or r_out is None else r_in - r_out
    by_day: dict[str, list[float]] = defaultdict(lambda: [0.0, 0, 0.0, 0])
    for x in trades:
        acc = by_day[x["day"]]
        if x[part]:
            acc[0] += x["r"]
            acc[1] += 1
        else:
            acc[2] += x["r"]
            acc[3] += 1
    days = list(by_day.values())
    ci = None
    if diff is not None and len(days) >= 2 and boot > 0:
        rnd = random.Random(seed)
        diffs = []
        for _ in range(boot):
            a_s = b_s = 0.0
            a_n = b_n = 0
            for _k in range(len(days)):
                acc = days[rnd.randrange(len(days))]
                a_s += acc[0]
                a_n += acc[1]
                b_s += acc[2]
                b_n += acc[3]
            if a_n and b_n:
                diffs.append(a_s / a_n - b_s / b_n)
        if diffs:
            diffs.sort()
            ci = [round(diffs[int(0.025 * len(diffs))], 3),
                  round(diffs[min(len(diffs) - 1, int(0.975 * len(diffs)))], 3)]
    return {"n_in": len(inside), "n_out": len(outside), "r_in": _rnd(r_in), "r_out": _rnd(r_out),
            "diff": _rnd(diff), "ci95": ci, "days": len(days)}


def verdict(s: dict) -> str:
    if s["n_in"] < MIN_N or s["n_out"] < MIN_N:
        return "collecting"
    ci = s.get("ci95")
    if s["diff"] is not None and s["diff"] <= MAX_DIFF_R and ci and ci[1] < 0:
        return "accept"
    if s["diff"] is None or s["diff"] >= 0 or s["n_in"] >= MAX_N:
        return "reject"
    return "collecting"


def report(rows: list[dict]) -> dict:
    trades = sorted((t for t in (trade_of(r) for r in rows) if t), key=lambda x: x["t"])
    history = [x for x in trades if x["t"] < FORWARD_SINCE]
    forward = [x for x in trades if x["t"] >= FORWARD_SINCE]
    half = len(history) // 2
    out = {
        "mode": mode(),
        "parts": list(enforced_parts()),
        "windows": {"asia": "00–08 UTC", "sun_mon": "вс и пн UTC"},
        "rule": {"forward_since": FORWARD_SINCE.isoformat(), "min_n": MIN_N, "max_n": MAX_N,
                 "max_diff_r": MAX_DIFF_R, "ci": "95%, бутстрэп по дням UTC", "boot": BOOT, "seed": SEED},
        "history": {"trades": len(history), "r": _rnd(_mean([x["r"] for x in history])),
                    "from": history[0]["t"].isoformat() if history else None,
                    "half_at": history[half]["t"].isoformat() if history else None},
        "forward": {"trades": len(forward), "r": _rnd(_mean([x["r"] for x in forward]))},
    }
    for part in PARTS:
        h = summarize(history, part)
        h["halves"] = [summarize(history[:half], part, boot=0)["diff"],
                       summarize(history[half:], part, boot=0)["diff"]]
        out["history"][part] = h
        f = summarize(forward, part)
        f["verdict"] = verdict(f)
        out["forward"][part] = f
    return out


def load_rows(db) -> list[dict]:
    from models.signal import Signal

    rows = []
    for s in db.query(Signal).filter(Signal.status == "closed").all():
        rows.append({
            "id": s.id,
            "side": s.side,
            "created_at": s.created_at,
            "closed_net_pnl": s.closed_net_pnl,
            "net_pnl_stop": s.net_pnl_stop,
            "closed_exit_price": s.closed_exit_price,
            "plan": s.plan_json or {},
        })
    return rows
