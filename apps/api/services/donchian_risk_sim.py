"""Риск книги Дончиана по таймфрейму: портфель по сделкам вне выборки и
блочный бутстреп просадки (#donchian-risk-sim-2026-12-17).

Зачем. Подбор 16.12 дал accept лонгам D1 base, H4 base и ext, H1 base. Риск
сделки — один DONCHIAN_RISK_PCT (1%) на все книги, а худшие серии вне выборки
(сумма R по закрытиям) — −26R у D1, −69R у H4, −82R у H1: при 1% это около
−23%, −50% и −56% капитала книги, а стоп-кран live —
DONCHIAN_LIVE_MAX_DRAWDOWN_PCT (55%). Решение владельца 17.12: прогнать сделки
через портфель и выбрать риск по таймфрейму (DONCHIAN_RISK_BY_TF).

Задано ДО замера (17.12):
  — сделки — те, по которым подбор дал accept: для каждой принятой пары
    (группа, сторона) из итога подбора в книге (сетка — текущая) — клетка,
    выбранная до фолда, и её сделки с входом в этом фолде (фолды 2–4,
    последний — до конца данных), ровно как donchian_wfo.oos_side. Справочно —
    клетка «сейчас» по всей истории (она выбрана на этой же истории, поэтому
    только фактический прогон, без бутстрепа);
  — портфель как в книге (DonchianBook._try_open): риск r × капитал, номинал
    = риск / ширина стопа; вход пропускается, если номинал открытых позиций с
    ним превысит DONCHIAN_MAX_LEVERAGE × капитал, и если по символу уже есть
    позиция; капитал — с переоценкой открытых позиций на каждой полуночи UTC
    по закрытию бара (как капитал бумажной книги и счёт биржи у стоп-крана);
    R сделки — уже за вычетом издержек круга и funding; в переоценке издержки
    круга списываются сразу;
  — сетка риска RISKS: 0.2, 0.35, 0.5, 0.75, 1.0% (1% — потолок live);
  — блочный бутстреп: время вне выборки режется на календарные блоки
    BLOCK_DAYS (7 дней у H1/H4, 30 у D1: сделки одного обвала остаются в
    одном блоке), PATHS траекторий длиной ≈ год из блоков с возвращением,
    зерно SEED; у каждой — наибольшая просадка капитала от пика;
  — рекомендованный риск — наибольший из сетки, при котором 95-й перцентиль
    годовой просадки ≤ DD_P95_MAX (35%) и 99-й ≤ DD_P99_MAX (50%).

Итог — таблица для решения владельца: риск книг меняется ключом
DONCHIAN_RISK_BY_TF по коммиту, здесь ничего не включается и в книги не
пишется. Прогон в фоне, один за раз и не одновременно с подбором, пробой и
donchian-tf-test.
"""
from __future__ import annotations

import copy
import math
import random
import threading
import time
from datetime import datetime, timezone

from services import donchian_engine as E
from services import donchian_tf_test as tt
from services import donchian_wfo as W
from services import htf_trend_test as H

RISKS = (0.002, 0.0035, 0.005, 0.0075, 0.01)
BLOCK_DAYS = {"1w": 30, "1d": 30, "4h": 7, "1h": 7, "15m": 7, "5m": 7}
PATHS = 2000
HORIZON_DAYS = 365
SEED = 20261217
DD_P95_MAX = 0.35
DD_P99_MAX = 0.50
DAY = E.DAY_MS
FOREVER = 2 ** 62

# сделка: (вход мс, выход мс, R, ширина стопа %, символ, ((полночь мс, R переоценки), …))


def _ms(date: str) -> int:
    d = datetime.fromisoformat(str(date)[:10]).replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def _marks(D: W.SymbolData, i0: int, xj: int, side: str, d: dict) -> tuple:
    """Переоценка открытой сделки: R по закрытию бара, который закрывается в
    полночь UTC, за вычетом издержек круга и накопленного funding."""
    tf_ms = E.TF_MS[D.tf]
    entry, risk_pct = float(d["entry"]), float(d["risk_pct"])
    sign = 1.0 if side == "long" else -1.0
    out = []
    for j in range(i0, xj):
        t_close = D.ts[j] + tf_ms
        if t_close % DAY:
            continue
        move = (D.c[j] - entry) * sign / entry * 100
        fund = H.FUNDING_PER_DAY_PCT * (j - i0 + 1) * D.bar_days if side == "long" else 0.0
        out.append((t_close, (move - D.cost - fund) / risk_pct))
    return tuple(out)


def _trade(D: W.SymbolData, p: dict, i0: int, xj: int, side: str, r: float) -> tuple | None:
    d = D.diag(int(p["n"]), str(p["exit"]), i0, side)
    if not d:
        return None
    # выход — внутри бара (стоп) или на его открытии (сигнал): в середине
    # бара, после входов на его открытии
    t_out = D.ts[xj] + E.TF_MS[D.tf] // 2
    return (D.ts[i0], t_out, float(r), float(d["risk_pct"]), D.sym, _marks(D, i0, xj, side, d))


def oos_trades(D: W.SymbolData, side: str, per_fold: list, bounds: list[int]) -> list[tuple]:
    """Сделки стороны вне выборки на символе — как donchian_wfo.oos_side: в
    фолде f — клетка, выбранная до него, вход в окне фолда; последний фолд —
    до конца данных."""
    out = []
    for pf in per_fold or []:
        key = (pf or {}).get("selected")
        p = E.parse_params(key) if key else None
        if p is None:
            continue
        f = int(pf["fold"]) - 1
        t_to = bounds[f + 1] if f + 1 < len(bounds) - 1 else FOREVER
        lo_i, hi_i = D.bar_range(bounds[f], t_to)
        for i0, sd, r, xj, _held in D.trades(p):
            if sd != side or not (lo_i <= i0 < hi_i):
                continue
            t = _trade(D, p, i0, xj, sd, r)
            if t:
                out.append(t)
    return out


def full_trades(D: W.SymbolData, side: str, key: str) -> list[tuple]:
    """Все сделки стороны одной клетки по всей истории символа."""
    p = E.parse_params(key)
    if p is None:
        return []
    out = []
    for i0, sd, r, xj, _held in D.trades(p):
        if sd == side:
            t = _trade(D, p, i0, xj, sd, r)
            if t:
                out.append(t)
    return out


def events(trades: list[tuple]) -> list[tuple]:
    """События по времени: переоценка на полуночи (0) — раньше входов на
    открытии бара (1), выходы (2) — внутри бара."""
    ev = []
    for k, t in enumerate(trades):
        ev.append((t[0], 1, k, 0.0))
        for tm, m in t[5]:
            ev.append((tm, 0, k, m))
        ev.append((t[1], 2, k, 0.0))
    ev.sort(key=lambda e: (e[0], e[1]))
    return ev


def simulate(trades: list[tuple], risk: float, lev: float, ev: list | None = None) -> dict:
    """Один счёт книги по сделкам: капитал с переоценкой, наибольшая просадка
    от пика (доля), пропуски по плечу и по занятому символу."""
    ev = events(trades) if ev is None else ev
    realized, unreal, peak, mdd, gross = 1.0, 0.0, 1.0, 0.0, 0.0
    open_: dict[int, list] = {}
    busy: set = set()
    taken = skip_lev = skip_sym = 0
    for _t, typ, k, m in ev:
        if typ == 1:
            tr = trades[k]
            if tr[4] in busy:
                skip_sym += 1
                continue
            eq = realized + unreal
            if eq <= 0:
                break
            risk_usd = risk * eq
            notional = risk_usd / (tr[3] / 100.0)
            if gross + notional > lev * eq:
                skip_lev += 1
                continue
            open_[k] = [risk_usd, notional, tr[4], 0.0]
            busy.add(tr[4])
            gross += notional
            taken += 1
            continue
        pos = open_.get(k)
        if pos is None:
            continue
        if typ == 0:
            unreal += pos[0] * (m - pos[3])
            pos[3] = m
        else:
            realized += pos[0] * trades[k][2]
            unreal -= pos[0] * pos[3]
            gross -= pos[1]
            busy.discard(pos[2])
            del open_[k]
        eq = realized + unreal
        if eq > peak:
            peak = eq
        elif peak > 0:
            dd = 1.0 - eq / peak
            if dd > mdd:
                mdd = dd
    final = realized + unreal
    if final <= 0:
        mdd = 1.0
    return {"final": final, "max_dd": min(1.0, mdd), "taken": taken, "skipped_margin": skip_lev,
            "skipped_symbol": skip_sym}


def _pct(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, math.ceil(q / 100.0 * len(sorted_vals)) - 1))
    return sorted_vals[i]


def actual(trades: list[tuple], risks, lev: float, t0: int, t1: int) -> dict:
    """Фактический прогон по сделкам как они шли: на каждый риск."""
    ev = events(trades)
    years = max(1e-9, (t1 - t0) / DAY / 365.0)
    out = {}
    for r in risks:
        s = simulate(trades, r, lev, ev)
        fin = s["final"]
        cagr = fin ** (1.0 / years) - 1.0 if fin > 0 else -1.0
        n_all = s["taken"] + s["skipped_margin"] + s["skipped_symbol"]
        out[r] = {"final": round(fin, 4), "cagr": round(cagr, 4), "max_dd": round(s["max_dd"], 4),
                  "mar": round(cagr / s["max_dd"], 3) if s["max_dd"] > 0 else None,
                  "taken": s["taken"], "skipped_margin": s["skipped_margin"],
                  "skipped_symbol": s["skipped_symbol"],
                  "skipped_margin_share": round(s["skipped_margin"] / n_all, 4) if n_all else None}
    return out


def bootstrap(trades: list[tuple], t0: int, t1: int, block_days: int, risks, lev: float, kill: float,
              paths: int = PATHS, seed: int = SEED, horizon_days: int = HORIZON_DAYS) -> dict:
    """Блочный бутстреп: календарные блоки по block_days из [t0, t1), траектория
    ≈ horizon_days из блоков с возвращением; сделки блока — со своим временем
    внутри блока (одновременные позиции остаются одновременными)."""
    B = int(block_days) * DAY
    nb = int((t1 - t0) // B)
    if nb < 2:
        return {"error": f"мало времени вне выборки для бутстрепа: {nb} блок(ов) по {block_days} дней"}
    blocks: list[list] = [[] for _ in range(nb)]
    for t in trades:
        b = int((t[0] - t0) // B)
        if 0 <= b < nb:
            base = t0 + b * B
            blocks[b].append((t[0] - base, t[1] - base, t[2], t[3], t[4],
                              tuple((tm - base, m) for tm, m in t[5])))
    m_blocks = max(1, math.ceil(horizon_days / block_days))
    rnd = random.Random(seed)
    dds: dict = {r: [] for r in risks}
    rets: dict = {r: [] for r in risks}
    for _ in range(int(paths)):
        path = []
        for j in range(m_blocks):
            off = j * B
            for a, b_out, r, sp, sym, marks in blocks[rnd.randrange(nb)]:
                path.append((off + a, off + b_out, r, sp, sym, tuple((off + tm, mm) for tm, mm in marks)))
        ev = events(path)
        for r in risks:
            s = simulate(path, r, lev, ev)
            dds[r].append(s["max_dd"])
            rets[r].append(s["final"] - 1.0)
    by_risk = {}
    for r in risks:
        d, x = sorted(dds[r]), sorted(rets[r])
        by_risk[r] = {"dd_p50": round(_pct(d, 50), 4), "dd_p95": round(_pct(d, 95), 4),
                      "dd_p99": round(_pct(d, 99), 4),
                      "p_kill": round(sum(1 for v in d if v >= kill) / len(d), 4),
                      "ret_p05": round(_pct(x, 5), 4), "ret_p50": round(_pct(x, 50), 4)}
    return {"blocks": nb, "block_days": int(block_days), "paths": int(paths),
            "horizon_days": m_blocks * int(block_days), "seed": seed, "by_risk": by_risk}


def recommend(by_risk: dict) -> float | None:
    """Наибольший риск сетки, при котором годовая просадка p95 ≤ DD_P95_MAX и
    p99 ≤ DD_P99_MAX; None — такого нет."""
    ok = [r for r, v in (by_risk or {}).items()
          if v.get("dd_p95") is not None and v["dd_p95"] <= DD_P95_MAX and v["dd_p99"] <= DD_P99_MAX]
    return max(ok) if ok else None


def recent_block(oos: list[tuple], accepted: list, wfo: dict, t1: int, tf: str, lev: float, kill: float,
                 paths: int) -> dict | None:
    """(#donchian-recalc-2026-12-28) Чувствительность к последнему периоду: тот же
    факт и бутстреп только по сделкам последнего проверочного фолда подбора.
    Разбор 28.12: у дневки средний R ячейки по фолдам +5.4 → +10.3 → +1.4 →
    −0.24 — общая рекомендация по фолдам 2–4 этого не видит. Рекомендация риска
    НЕ меняется (правило задано 17.12): блок — для решения владельца."""
    # границы фолдов [B0, …, B_k]: B_k — конец данных, последний фолд — [B_k-1, конец)
    starts = [_ms(wfo[g]["folds"][-2]) for g, _ in accepted if len(wfo[g].get("folds") or []) >= 3]
    if not starts:
        return None
    t0 = max(starts)
    trades = [t for t in oos if t[0] >= t0]
    if not trades:
        return {"from": W._date(t0), "trades": 0, "note": "сделок в последнем фолде нет"}
    act = actual(trades, RISKS, lev, t0, t1)
    boot = bootstrap(trades, t0, t1, BLOCK_DAYS.get(tf, 7), RISKS, lev, kill, paths=paths)
    rows = [{"risk_pct": round(r * 100, 3), "cagr": act[r]["cagr"], "max_dd": act[r]["max_dd"],
             "boot": (boot.get("by_risk") or {}).get(r)} for r in RISKS]
    best = recommend(boot.get("by_risk") or {})
    return {"from": W._date(t0), "to": W._date(t1), "trades": len(trades),
            "avg_r": round(sum(t[2] for t in trades) / len(trades), 4),
            "recommended_risk_pct": round(best * 100, 3) if best else None, "rows": rows,
            "bootstrap_error": boot.get("error")}


def run(tf: str, wfo: dict, groups: dict[str, list[str]], load, cost_fn, now_ms: int, progress=None,
        forget=None, paths: int = PATHS) -> dict:
    """Расчёт по таймфрейму: сделки принятых сторон из итога подбора wfo
    (группа → {"grid", "sides", "folds"}, как DonchianBook.wfo) → факт и
    бутстреп на сетке риска → рекомендация."""
    tf_ms = E.TF_MS[tf]
    lev = float(E._cfg("DONCHIAN_MAX_LEVERAGE", 10.0))
    kill = float(E._cfg("DONCHIAN_LIVE_MAX_DRAWDOWN_PCT", 55.0)) / 100.0
    accepted, stale = [], []
    for g, rec in (wfo or {}).items():
        if (rec or {}).get("grid") != E.WFO_GRID_ID:
            stale.append(g)
            continue
        for sd, x in ((rec or {}).get("sides") or {}).items():
            if (x or {}).get("verdict") == "accept":
                accepted.append((g, sd))
    out = {"tf": tf, "max_leverage": lev, "kill_dd": kill, "risks_pct": [round(r * 100, 3) for r in RISKS],
           "criteria": {"dd_p95_max": DD_P95_MAX, "dd_p99_max": DD_P99_MAX},
           "stale_groups": stale, "risk_now_pct": E.risk_pct_for(tf),
           "accepted": [{"group": g, "side": sd, "selected_now": wfo[g]["sides"][sd].get("selected"),
                         "per_fold": [(pf.get("fold"), pf.get("selected")) for pf in
                                      wfo[g]["sides"][sd].get("per_fold") or []]} for g, sd in accepted]}
    if not accepted:
        return {**out, "rows": [], "recommended_risk_pct": None,
                "note": "у книги нет accept подбора с текущей сеткой — считать нечего"}
    oos, full, errors = [], [], {}
    want = sorted({g for g, _ in accepted})
    syms = [(g, s) for g in want for s in groups.get(g, [])]
    for idx, (g, sym) in enumerate(syms):
        if progress:
            progress(f"сделки {idx}/{len(syms)} {sym}")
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
        rec = wfo[g]
        bounds = [_ms(d) for d in rec.get("folds") or []]
        for sd in [s for gg, s in accepted if gg == g]:
            x = rec["sides"][sd]
            if len(bounds) >= 3:
                oos.extend(oos_trades(D, sd, x.get("per_fold"), bounds))
            if x.get("selected"):
                full.extend(full_trades(D, sd, x["selected"]))
        del D
        if forget:
            forget(sym)
    starts = [_ms(wfo[g]["folds"][1]) for g, _ in accepted if len(wfo[g].get("folds") or []) >= 3]
    if not oos or not starts:
        return {**out, "rows": [], "recommended_risk_pct": None, "errors": errors,
                "note": "нет сделок вне выборки у принятых сторон"}
    t0, t1 = min(starts), int(now_ms)
    if progress:
        progress(f"портфель и бутстреп: {len(oos)} сделок")
    act = actual(oos, RISKS, lev, t0, t1)
    boot = bootstrap(oos, t0, t1, BLOCK_DAYS.get(tf, 7), RISKS, lev, kill, paths=paths)
    full_t0 = min(t[0] for t in full) if full else t0
    act_full = actual(full, RISKS, lev, full_t0, t1) if full else {}
    rows = []
    for r in RISKS:
        f = act_full.get(r) or {}
        rows.append({"risk_pct": round(r * 100, 3), **act[r], "boot": (boot.get("by_risk") or {}).get(r),
                     "full": {k: f.get(k) for k in ("cagr", "max_dd", "mar", "skipped_margin_share")}})
    best = recommend(boot.get("by_risk") or {})
    recent = recent_block(oos, accepted, wfo, t1, tf, lev, kill, paths)
    return {**out, "rows": rows, "recommended_risk_pct": round(best * 100, 3) if best else None,
            "recent": recent,
            "oos": {"from": W._date(t0), "to": W._date(t1), "trades": len(oos),
                    "avg_r": round(sum(t[2] for t in oos) / len(oos), 4),
                    "symbols": len({t[4] for t in oos})},
            "full": {"from": W._date(full_t0), "to": W._date(t1), "trades": len(full)} if full else None,
            "bootstrap": {k: boot.get(k) for k in ("blocks", "block_days", "paths", "horizon_days", "seed",
                                                   "error")},
            "errors": errors}


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULTS: dict[str, dict] = {}
_LOCK = threading.Lock()


def running() -> bool:
    with _LOCK:
        return _STATE.get("status") == "running"


def _book_wfo(tf: str) -> dict:
    book = E.get_book(tf)
    with E._LOCK:
        return copy.deepcopy(book.wfo or {})


def _worker(tf: str) -> None:
    from services import candle_store, tp_reachability

    def progress(msg: str) -> None:
        with _LOCK:
            _STATE["progress"] = msg

    try:
        res = run(tf, _book_wfo(tf), tt._groups(), lambda s: tt._load(s, tf, W.DAYS[tf]),
                  lambda s: float(tp_reachability.round_trip_cost_pct(s)), int(time.time() * 1000),
                  progress=progress, forget=lambda s: candle_store.forget(s, tf), paths=PATHS)
        res["finished_at"] = time.time()
        with _LOCK:
            _RESULTS[tf] = res
            _STATE.update({"status": "done", "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "tf": None, "error": f"{tf}: {str(exc)[:500]}"})


def start_or_get(tf: str, refresh: bool = False) -> dict:
    tf = str(tf or "").strip().lower()
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    from services import donchian_probe as P

    with tt._LOCK:
        tt_busy = tt._STATE.get("status") == "running"
    wfo_busy, probe_busy = W.running(), P.running()
    with _LOCK:
        st = dict(_STATE)
        running_now = st.get("status") == "running"
        if running_now and st.get("tf") == tf:
            return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{tf}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        if not refresh and _RESULTS.get(tf):
            return {"status": "done", **_RESULTS[tf]}
        if running_now:
            return {"status": "busy", "running": "donchian-risk-sim", "running_tf": st.get("tf"),
                    "note": "одновременно идёт один расчёт риска — повтори после него"}
        for busy, name in ((wfo_busy, "donchian-wfo"), (probe_busy, "donchian-probe"),
                           (tt_busy, "donchian-tf-test")):
            if busy:
                return {"status": "busy", "running": name,
                        "note": f"идёт {name} — расчёт риска запустится после него (повтори запрос)"}
        _STATE.clear()
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(tf,), daemon=True).start()
    return {"status": "computing", "tf": tf, "progress": "0",
            "note": f"расчёт риска {tf}: сделки принятых сторон подбора, портфель и бутстреп {PATHS} "
                    f"траекторий — несколько минут, со скачиванием свечей дольше; опрашивай без refresh. "
                    f"Риск книг не меняется."}
