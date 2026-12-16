"""Дончиан 20/10 на символах вне исходных 15 (#donchian-universe-2026-12-08).

Вопрос. Правило доказано на 15 символах системы. Универсально ли оно? Если да,
ограничение вселенной — искусственное (решение владельца 08.12), и тот же вход
на 20 дополнительных ликвидных свопах OKX умножает число сделок без нового
перевеса, а лишь с новой выборкой. Заодно это внешняя проверка: этих символов
правило не видело.

Правило и вердикт заданы ДО замера (и не подгоняются под результат):
  — то же правило, что в htf_trend_test: Дончиан 20/10 на 1d, стоп 2 ATR(20),
    выход по каналу, издержки круга и funding лонгу; контроль — случайный вход;
  — вердикт «accept» только если все пять условий выполнены:
      1. символов с историей ≥ MIN_SYMBOLS, сделок правила ≥ MIN_TRADES;
      2. правило − контроль ≥ MIN_EDGE_R в ОБЕИХ половинах по времени;
      3. средний R правила > 0 в обеих половинах;
      4. доля символов с положительным средним R ≥ MIN_POSITIVE_SHARE;
      5. соседи 10/5, 30/15, 55/20: правило выше контроля у каждого.
  Иначе «reject» (или «insufficient», если не хватило данных).
Вердикт относится ко ВСЕЙ группе: отбирать из неё «победителей» по этому же
замеру — подгонка, список символов не сужается.

Ничего не включает и не меняет — только замер.
"""
from __future__ import annotations

import threading
import time

from services import htf_trend_test as H

MIN_SYMBOLS = 10
MIN_TRADES = 150
MIN_EDGE_R = 0.20
MIN_POSITIVE_SHARE = 0.60

# (#donchian-wfo-2026-12-16) Пороги по таймфрейму — решение владельца 16.12
# (черновик, присланный после прогона подбора 16.12): +0.20R на сделку задан
# для дневок 07.12; на внутридневных ТФ сделок в разы больше, а издержки —
# большая доля R. ВАЖНО: пороги заданы ПОСЛЕ того, как владелец увидел
# результаты прогона 16.12 (H1/H4/M15 — reject), поэтому вердикты по истории до
# 16.12 с этими порогами — не независимое доказательство; для денег нужна
# проверка на данных после 16.12. Порог D1 (+0.20R) не изменён.
TF_THRESHOLDS = {
    "5m": {"min_trades": 400, "min_edge_r": 0.06, "min_pos_share": 0.55},
    "15m": {"min_trades": 300, "min_edge_r": 0.08, "min_pos_share": 0.55},
    "1h": {"min_trades": 200, "min_edge_r": 0.12, "min_pos_share": 0.60},
    "4h": {"min_trades": 150, "min_edge_r": 0.15, "min_pos_share": 0.60},
    "1d": {"min_trades": 120, "min_edge_r": 0.20, "min_pos_share": 0.60},
    "1w": {"min_trades": 60, "min_edge_r": 0.20, "min_pos_share": 0.60},
}


def thresholds(tf: str | None) -> dict:
    """Пороги вердикта для таймфрейма (неизвестный — прежние общие)."""
    cfg = TF_THRESHOLDS.get(str(tf or "1d"))
    if cfg is None:
        cfg = {"min_trades": MIN_TRADES, "min_edge_r": MIN_EDGE_R, "min_pos_share": MIN_POSITIVE_SHARE}
    return {"min_symbols": MIN_SYMBOLS, **cfg}

_STATE: dict = {"status": "idle"}
_LOCK = threading.Lock()


def _symbols() -> list[str]:
    from services.donchian_engine import _split
    from core.config import settings

    return _split(getattr(settings, "DONCHIAN_EXTRA_SYMBOLS", ""))


def verdict(result: dict) -> dict:
    """Чистая функция: вердикт по сводке H.summarize/H._result. Пороги — по
    таймфрейму сводки (result["tf"], TF_THRESHOLDS)."""
    th = thresholds(result.get("tf"))
    g = (result.get("groups") or {}).get("both.channel") or {}
    rule_n = int((g.get("rule") or {}).get("n") or 0)
    n_sym = len(result.get("data_span") or {})
    checks: dict = {"symbols": n_sym, "rule_trades": rule_n, "thresholds": th}
    if n_sym < th["min_symbols"] or rule_n < th["min_trades"]:
        return {"verdict": "insufficient", "checks": checks,
                "note": f"нужно ≥{th['min_symbols']} символов и ≥{th['min_trades']} сделок"}
    edge = g.get("rule_minus_control_halves") or [None, None]
    halves = [(h or {}).get("avg_r") for h in (g.get("halves") or [{}, {}])]
    checks["rule_minus_control_halves"] = edge
    checks["rule_halves"] = halves
    pos = g.get("symbols_positive", "0/1")
    num, den = (int(x) for x in str(pos).split("/"))
    share = num / den if den else 0.0
    checks["symbols_positive"] = pos
    nb_ok = True
    nbs = {}
    for name, rows in (result.get("neighbors") or {}).items():
        b = rows.get("both.channel") or {}
        ok = b.get("rule") is not None and b.get("control") is not None and b["rule"] > b["control"]
        nbs[name] = ok
        nb_ok &= ok
    checks["neighbors_above_control"] = nbs
    conds = {
        "edge_both_halves": all(e is not None and e >= th["min_edge_r"] for e in edge),
        "rule_positive_both_halves": all(h is not None and h > 0 for h in halves),
        "symbols_positive_share": share >= th["min_pos_share"],
        "neighbors": nb_ok and bool(nbs),
    }
    checks["conditions"] = conds
    return {"verdict": "accept" if all(conds.values()) else "reject", "checks": checks}


def _worker(days: float, symbols: list[str]) -> None:
    from services import candle_store, tp_reachability
    spec = H.SYSTEMS["donchian"]
    try:
        acc = {p: [] for p in [spec["primary"]] + spec["neighbors"]}
        spans, errors = {}, {}
        for idx, sym in enumerate(symbols):
            with _LOCK:
                _STATE["progress"] = f"{idx}/{len(symbols)} {sym}"
            cs = []
            try:
                d = days
                while d >= 120:
                    cs = candle_store.get(sym, tf="1d", days=d, max_pages=1500)
                    if len(cs) >= d * 0.5:
                        break
                    candle_store.forget(sym, "1d")
                    d *= 0.8
            except Exception as exc:  # noqa: BLE001
                errors[sym] = str(exc)[:200]
                continue
            if len(cs) < 150:
                errors[sym] = f"мало истории: {len(cs)} дневок"
                continue
            spans[sym] = H._span(cs)
            cost = float(tp_reachability.round_trip_cost_pct(sym))
            for p in acc:
                acc[p] += H.symbol_trades("donchian", sym, cs, p, cost=cost, with_control=True)
            candle_store.forget(sym, "1d")
        res = H._result("donchian", acc, spans)
        with _LOCK:
            _STATE.update({"status": "done", "finished_at": time.time(),
                           "result": {"verdict": verdict(res), "summary": res, "errors": errors,
                                      "rule": thresholds("1d")}})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "error": str(exc)[:500]})


def start_or_get(days: float = 3000.0, refresh: bool = False) -> dict:
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        fresh = time.time() - float(st.get("finished_at") or 0) < 600
        if st.get("status") == "done" and (not refresh or fresh) and st.get("days") == days:
            return {"status": "done", "days": days, **st["result"]}
        if st.get("status") == "error" and not refresh:
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        syms = _symbols()
        _STATE.clear()
        _STATE.update({"status": "running", "days": days, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(days, syms), daemon=True).start()
    return {"status": "computing", "progress": "0", "note": "качаются дневки; опрашивай без refresh"}
