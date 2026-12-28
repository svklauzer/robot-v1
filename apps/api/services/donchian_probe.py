"""Проба фиксированных клеток Дончиана: что меняет выход при том же входе
(#donchian-probe-2026-12-17).

Запрос владельца 17.12 после подбора 16.12, где на M15 и M5 у всех клеток
обеих групп reject и правило ≈ случайный вход: «проведи анализ поведения
лонгов на 15m/5m с уменьшенным порогом безубытка (at05_10_12_06 — безубыток
на +0.5R, трейлинг с +1.0R)».

Задано ДО замера (17.12, до прогона на сервере):
  — клетки PROBE_SETS["be05"]: вход {канал 20 без фильтров — вход правила
    07.12; канал 55 + EMA200 + ADX20 + CHOP40 — клетка, которую подбор 16.12
    выбрал на H4 и H1 и которая лучшая в выборке на M5} × выход {канал;
    at10_15_15_08 — самый тесный ступенчатый трейлинг сетки; at05_10_12_06 —
    предложение 17.12: безубыток на +0.5R, трейлинг 1.2 ATR с +1.0R, 0.6 ATR с
    +3R; стоп 2 ATR у всех};
  — сторона — лонг (запрос владельца), шорт и обе — параметром side;
  — клетка фиксирована и считается по всей истории donchian_tf_test.DAYS, как
    опорные клетки подбора (donchian_wfo.ref_into): на каждую сделку
    CONTROLS_PER_TRADE случайных входов той же стороны с теми же выходами по
    всей истории, соседи — те же настройки с двумя другими каналами входа,
    вердикт — donchian_universe.verdict с порогами таймфрейма;
  — гипотеза «ранний безубыток делает лонги M15/M5 рабочими» принимается,
    только если клетка с at05_10_12_06 получит accept: правило лучше
    случайного входа с тем же выходом на порог ТФ в обеих половинах истории и
    в плюсе в обеих.

Почему контроль с тем же выходом. Выход меняет форму распределения сделок,
но не знание о направлении: на цене без дрейфа ожидание сделки до издержек —
ноль при любом правиле выхода, после издержек — минус издержки. Если вход
ничего не знает о будущем, правило с ранним безубытком останется ≈ случайный
вход с ранним безубытком; разницу «правило − контроль» даёт только вход.

К каждой клетке — разбор, правило и контроль отдельно: средний R до
издержек, издержки круга и funding в R, доли причин выхода (stop — исходный
стоп, be — стоп в безубытке, trail — трейлинг, reverse — обратный пробой,
channel — канал выхода, time — предел удержания), у выходов стопом за ценой —
доля сделок, дошедших до +0.5R / +1R / +2R до бара выхода.

Набор late (#donchian-late-tighten-2026-12-28) — пересланное предложение
28.12: выход по каналу, но когда лучший ход сделки дошёл до +3R, канал выхода
сжимается или включается тесный трейлинг — «защитить крупную прибыль, не мешая
сделке на старте». Задано ДО замера (28.12):
  — вход — ячеек в деньгах: канал 55 без фильтров (1d) и канал 55 + EMA200 +
    ADX20 + CHOP40 (4h, 1h); сторона — лонг; ТФ 1d, 4h, 1h;
  — выходы: канал (как торгуют книги); cx30_08 — основной вариант: с +3.0R
    канал выхода 8 баров вместо 20; соседи: cx40_08 (порог +4.0R), cx30_05
    (канал 5), ca30_10 (с +3.0R к каналу добавляется трейлинг 1.0 ATR входа);
  — основной вариант идёт дальше для ТФ и группы, только если (1) его клетка
    получает accept пробы, (2) суммарный R выше, чем у канала, в обеих
    половинах истории и (3) у всех трёх соседей суммарный R за всю историю не
    ниже, чем у канала, — иначе улучшение держится на точном выборе чисел;
  — даже тогда вариант не включается вручную: он добавляется в сетку подбора,
    и книги переходят на него, только если его выберет walk-forward вне
    выборки. Ячейка входа на 1d без фильтров, на 4h и 1h — с фильтрами;
    чужой вход на ТФ — для сведения.
К разбору добавлен хвост: у сделок, дошедших до +3R, — средний лучший ход,
средний итог и сколько отдано от пика.

Итог в книги НЕ пишется и торговлю не меняет: это исследование. Прогон в
фоне, один за раз и не одновременно с подбором и donchian-tf-test.
"""
from __future__ import annotations

import random
import threading
import time

from services import donchian_engine as E
from services import donchian_tf_test as tt
from services import donchian_universe as U
from services import donchian_wfo as W
from services import htf_trend_test as H

PROBE_SETS = {
    # 17.12, до прогона: вход × выход, см. описание модуля
    "be05": [
        "n20.channel.ema0.adx0.chop0",
        "n20.at10_15_15_08.ema0.adx0.chop0",
        "n20.at05_10_12_06.ema0.adx0.chop0",
        "n55.channel.ema200.adx20.chop40",
        "n55.at10_15_15_08.ema200.adx20.chop40",
        "n55.at05_10_12_06.ema200.adx20.chop40",
    ],
}
# 28.12, до прогона: позднее сжатие выхода, см. описание модуля
PROBE_SETS["late"] = [
    f"n55.{ex}.ema{e}.adx{a}.chop{c}"
    for e, a, c in ((0, 0, 0), (200, 20, 40))
    for ex in ("channel", "cx30_08", "cx40_08", "cx30_05", "ca30_10")
]
DEFAULT_SET = "be05"
MAX_CELLS = 12
SIDES = ("long", "short", "both")
MFE_LEVELS = (0.5, 1.0, 2.0)
TAIL_R = 3.0                    # хвост: сделки, дошедшие до +3R (порог сжатия набора late)


def parse_cell(key) -> dict | None:
    """Клетка пробы: клетка книги (donchian_engine.parse_params) или клетка с
    выходом только для пробы (donchian_wfo.parse_late_tighten)."""
    p = E.parse_params(key)
    if p is not None:
        return p
    try:
        n, ex, e, a, c = str(key).split(".")
        q = {"n": int(n[1:]), "exit": ex, "ema": int(e[3:]), "adx": int(a[3:]), "chop": int(c[4:])}
    except (ValueError, TypeError):
        return None
    if not (n.startswith("n") and e.startswith("ema") and a.startswith("adx") and c.startswith("chop")):
        return None
    if q["n"] < 2 or W.parse_late_tighten(ex) is None:
        return None
    return q


def parse_cells(cells: str = "", preset: str = "") -> tuple[list[str] | None, str | None]:
    """Клетки пробы: список через запятую или набор PROBE_SETS (по умолчанию
    be05). (клетки, None) или (None, ошибка)."""
    raw = [c.strip() for c in str(cells or "").split(",") if c.strip()]
    if not raw:
        name = str(preset or DEFAULT_SET).strip()
        if name not in PROBE_SETS:
            return None, f"набор {name!r}: один из {sorted(PROBE_SETS)}"
        raw = list(PROBE_SETS[name])
    out: list[str] = []
    for c in raw:
        p = parse_cell(c)
        if p is None:
            return None, f"клетка {c!r} не разобрана (пример: n20.at05_10_12_06.ema0.adx0.chop0)"
        key = E.params_key(p)
        if key not in out:
            out.append(key)
    if len(out) > MAX_CELLS:
        return None, f"не больше {MAX_CELLS} клеток за прогон"
    return out, None


class Diag:
    """Разбор сделок клетки одной стороны: суммы и счётчики, без списков."""

    __slots__ = ("n", "r", "gross", "cost", "fund", "why", "mfe_n", "mfe_ge", "tail_n", "tail_mfe", "tail_r")

    def __init__(self):
        self.n = 0
        self.r = self.gross = self.cost = self.fund = 0.0
        self.why: dict[str, int] = {}
        self.mfe_n = 0
        self.mfe_ge = {lv: 0 for lv in MFE_LEVELS}
        self.tail_n = 0
        self.tail_mfe = self.tail_r = 0.0

    def add(self, d: dict | None, r: float) -> None:
        if not d:
            return
        self.n += 1
        self.r += r
        self.cost += d["cost_r"]
        self.fund += d["funding_r"]
        self.gross += r + d["cost_r"] + d["funding_r"]
        self.why[d["reason"]] = self.why.get(d["reason"], 0) + 1
        m = d.get("mfe_r")
        if m is not None:
            self.mfe_n += 1
            for lv in MFE_LEVELS:
                if m >= lv:
                    self.mfe_ge[lv] += 1
            if m >= TAIL_R:
                self.tail_n += 1
                self.tail_mfe += m
                self.tail_r += r

    def out(self) -> dict:
        if not self.n:
            return {"n": 0}
        n = self.n
        return {"n": n, "avg_r": round(self.r / n, 3), "avg_gross_r": round(self.gross / n, 3),
                "avg_cost_r": round(self.cost / n, 3), "avg_funding_r": round(self.fund / n, 3),
                "exit_share": {k: round(v / n, 3) for k, v in sorted(self.why.items())},
                "mfe_reached": ({f"{lv:g}R": round(c / self.mfe_n, 3) for lv, c in self.mfe_ge.items()}
                                if self.mfe_n else None),
                # (#donchian-late-tighten-2026-12-28) хвост: сделки с лучшим ходом ≥ TAIL_R
                "tail": ({"from_r": TAIL_R, "n": self.tail_n, "share": round(self.tail_n / n, 3),
                          "avg_mfe_r": round(self.tail_mfe / self.tail_n, 3),
                          "avg_r": round(self.tail_r / self.tail_n, 3),
                          "avg_giveback_r": round((self.tail_mfe - self.tail_r) / self.tail_n, 3),
                          "sum_r": round(self.tail_r, 2)}
                         if self.tail_n else None)}


def _diag_slot(sides: tuple[str, ...]) -> dict:
    return {sd: {"rule": Diag(), "ctrl": Diag()} for sd in sides}


def probe_into(D: W.SymbolData, tf: str, key: str, k: int, sides: tuple[str, ...], store: dict,
               diag: dict) -> None:
    """Клетка по всей истории символа — как donchian_wfo.ref_into, но только
    нужные стороны: сделки, k случайных входов той же стороны на сделку с
    теми же выходами, соседи по каналу; разбор — у самой клетки."""
    p = parse_cell(key)
    for role, q in [("main", p)] + [(f"n{q['n']}", q) for q in W.neighbors_of(p)]:
        st = store.setdefault(role, W._slot())
        rnd = random.Random(f"{D.sym}:probe:{tf}:{E.params_key(q)}")
        n, ex = int(q["n"]), str(q["exit"])
        rows = []
        for i0, sd, r, _xj, held in D.trades(q):
            if sd not in sides:
                continue
            rows.append(W._trade(D.sym, sd, "rule", D.ts[i0], r, held))
            if role == "main":
                diag[sd]["rule"].add(D.diag(n, ex, i0, sd), r)
            for b, (r2, _x2, h2) in D.controls(q, sd, rnd, 0, D.L, k):
                st["ctrl"].add(D.ts[b], r2, sd, h2)
                if role == "main":
                    diag[sd]["ctrl"].add(D.diag(n, ex, b, sd), r2)
        st["rule"].add(rows)


def probe_run(tf: str, groups: dict[str, list[str]], cells: list[str], side: str, load, cost_fn,
              now_ms: int, progress=None, forget=None) -> dict:
    """Один проход по символам: свечи → клетки пробы → вердикт и разбор по
    группам. Чистая функция от load/cost_fn (тесты гоняют её на готовых свечах)."""
    tf_ms = E.TF_MS[tf]
    k = max(1, int(W.CONTROLS_PER_TRADE.get(tf, 1)))
    sides = ("long", "short") if side == "both" else (side,)
    views = sides + (("both",) if side == "both" else ())
    acc = {g: {key: {} for key in cells} for g in groups}
    diags = {g: {key: _diag_slot(sides) for key in cells} for g in groups}
    spans: dict = {g: {} for g in groups}
    errors: dict = {}
    syms = [(g, s) for g, ss in groups.items() for s in ss]
    for idx, (group, sym) in enumerate(syms):
        if progress:
            progress(f"проба {idx}/{len(syms)} {sym}")
        try:
            cs = load(sym)
        except Exception as exc:  # noqa: BLE001
            errors[sym] = str(exc)[:200]
            continue
        cs = [b for b in cs if int(b[0]) + tf_ms <= now_ms]          # только закрытые бары
        if len(cs) < 150:
            errors[sym] = f"мало истории: {len(cs)} баров {tf}"
            if forget:
                forget(sym)
            continue
        D = W.SymbolData(sym, cs, tf, float(cost_fn(sym)), keep_diag=True)
        spans[group][sym] = H._span(cs)
        for key in cells:
            probe_into(D, tf, key, k, sides, acc[group][key], diags[group][key])
        del D
        if forget:
            forget(sym)
    out: dict = {}
    for group in groups:
        if not spans[group]:
            continue
        cells_out = {}
        for key in cells:
            per = {}
            for which in views:
                rres = W._ref_result(tf, key, acc[group][key], spans[group], which)
                rb = rres["groups"].get("both.channel") or {}
                v = U.verdict(rres)
                per[which] = {"verdict": v.get("verdict"), "checks": v.get("checks"), "note": v.get("note"),
                              "n": (rb.get("rule") or {}).get("n"), "rule_r": (rb.get("rule") or {}).get("avg_r"),
                              "control_r": (rb.get("control") or {}).get("avg_r"), "summary": tt._brief(rres)}
            cells_out[key] = {"sides": per,
                              "diag": {sd: {role: d.out() for role, d in x.items()}
                                       for sd, x in diags[group][key].items()}}
        out[group] = {"cells": cells_out, "symbols": sorted(spans[group]), "controls_per_trade": k}
    return {"tf": tf, "side": side, "cells": list(cells), "groups": out, "errors": errors,
            "controls_per_trade": k, "thresholds": U.thresholds(tf), "days": W.DAYS[tf]}


def probe_evaluate(data: dict[str, list], *, tf: str, cost_fn, groups: dict[str, list[str]],
                   cells: list[str], side: str = "long", now_ms: int | None = None) -> dict:
    """Проба на готовых свечах (тесты)."""
    return probe_run(tf, groups, cells, side, lambda s: data.get(s) or [], cost_fn,
                     int(now_ms or time.time() * 1000))


def table(res: dict) -> list[dict]:
    """Строки сводки: группа × клетка × сторона."""
    rows = []
    for group, g in (res.get("groups") or {}).items():
        for key, c in ((g or {}).get("cells") or {}).items():
            for which, x in ((c or {}).get("sides") or {}).items():
                x = x or {}
                ch = x.get("checks") or {}
                dg = ((c.get("diag") or {}).get(which) or {})
                dr, dc = dg.get("rule") or {}, dg.get("ctrl") or {}
                sm = ((x.get("summary") or {}).get(f"{which}.channel") or {})
                halves = sm.get("halves") or []
                rows.append({"group": group, "cell": key, "side": which, "verdict": x.get("verdict"),
                             "n": x.get("n"), "rule_r": x.get("rule_r"), "control_r": x.get("control_r"),
                             "rule_halves": ch.get("rule_halves"),
                             "edge_halves": ch.get("rule_minus_control_halves"),
                             "symbols_positive": ch.get("symbols_positive"),
                             "total_r": (sm.get("curve") or {}).get("total_r"),
                             "max_drawdown_r": (sm.get("curve") or {}).get("max_drawdown_r"),
                             "halves_total_r": ([round(h["n"] * h["avg_r"], 2) if h.get("n") and h.get("avg_r") is not None
                                                 else 0.0 for h in halves] if halves else None),
                             "gross_r": dr.get("avg_gross_r"), "control_gross_r": dc.get("avg_gross_r"),
                             "cost_r": dr.get("avg_cost_r"), "exit_share": dr.get("exit_share"),
                             "mfe_reached": dr.get("mfe_reached"), "tail": dr.get("tail")})
    return rows


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULTS: dict[str, dict] = {}
_LOCK = threading.Lock()


def running() -> bool:
    with _LOCK:
        return _STATE.get("status") == "running"


def _rkey(tf: str, side: str, cells: list[str]) -> str:
    return f"{tf}|{side}|{','.join(cells)}"


def _worker(rkey: str, tf: str, cells: list[str], side: str) -> None:
    from services import candle_store, trade_costs

    def progress(msg: str) -> None:
        with _LOCK:
            _STATE["progress"] = msg

    try:
        res = probe_run(tf, tt._groups(), cells, side, lambda s: tt._load(s, tf, W.DAYS[tf]),
                        lambda s: float(trade_costs.round_trip_cost_pct(s)), int(time.time() * 1000),
                        progress=progress, forget=lambda s: candle_store.forget(s, tf))
        res.update({"table": table(res), "finished_at": time.time()})
        with _LOCK:
            _RESULTS[rkey] = res
            _STATE.update({"status": "done", "key": None, "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "key": None, "tf": None, "error": f"{rkey}: {str(exc)[:500]}"})


def _compact(res: dict) -> dict:
    keep = ("status", "tf", "side", "cells", "table", "errors", "finished_at", "progress", "elapsed_sec",
            "running", "running_tf", "note", "error", "thresholds", "controls_per_trade", "days")
    return {k: res[k] for k in keep if k in res}


def start_or_get(tf: str, cells: str = "", preset: str = "", side: str = "long", refresh: bool = False,
                 compact: bool = False) -> dict:
    tf = str(tf or "").strip().lower()
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    side = str(side or "long").strip().lower()
    if side not in SIDES:
        return {"status": "error", "error": f"side {side!r}: long, short или both"}
    keys, err = parse_cells(cells, preset)
    if err:
        return {"status": "error", "error": err}
    res = _start_or_get(tf, keys, side, refresh)
    return _compact(res) if compact else res


def _start_or_get(tf: str, keys: list[str], side: str, refresh: bool) -> dict:
    rkey = _rkey(tf, side, keys)
    with tt._LOCK:
        tt_busy = tt._STATE.get("status") == "running"
        tt_tf = tt._STATE.get("tf")
    wfo_busy = W.running()
    with W._LOCK:
        wfo_tf = W._STATE.get("tf")
    from services import donchian_risk_sim as RS

    risk_busy = RS.running()
    with _LOCK:
        st = dict(_STATE)
        running_now = st.get("status") == "running"
        if running_now and st.get("key") == rkey:
            return {"status": "computing", "tf": tf, "side": side, "cells": keys, "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{rkey}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        if not refresh and _RESULTS.get(rkey):
            return {"status": "done", **_RESULTS[rkey]}
        if running_now:
            return {"status": "busy", "running": "donchian-probe", "running_tf": st.get("tf"),
                    "progress": st.get("progress"), "note": "одновременно идёт одна проба — повтори после неё"}
        if wfo_busy:
            return {"status": "busy", "running": "donchian-wfo", "running_tf": wfo_tf,
                    "note": "идёт подбор donchian-wfo — проба запустится после него (повтори запрос)"}
        if tt_busy:
            return {"status": "busy", "running": "donchian-tf-test", "running_tf": tt_tf,
                    "note": "идёт проверка donchian-tf-test — проба запустится после неё (повтори запрос)"}
        if risk_busy:
            return {"status": "busy", "running": "donchian-risk-sim",
                    "note": "идёт расчёт риска donchian-risk-sim — проба запустится после него (повтори запрос)"}
        _STATE.clear()
        _STATE.update({"status": "running", "key": rkey, "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(rkey, tf, keys, side), daemon=True).start()
    # почти всё время — загрузка свечей (после деплоя кеш пуст)
    hint = {"1w": "~1–3 минут", "1d": "~2–5 минут", "4h": "~5–15 минут", "1h": "~10–30 минут",
            "15m": "~15–40 минут", "5m": "~20–60 минут"}[tf]
    return {"status": "computing", "tf": tf, "side": side, "cells": keys, "progress": "0",
            "note": f"проба {tf}: {len(keys)} клеток, сторона {side}, "
                    f"{sum(len(v) for v in tt._groups().values())} символов — до {hint} со скачиванием "
                    f"свечей; опрашивай без refresh. В книги не пишется."}
