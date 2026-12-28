"""Ревизия монет Дончиана (#donchian-coins-2026-12-28).

Запрос владельца 28.12: «проведём ревизию монет, выявим убыточные и стабильно
в плюсе». Отбор монет по тем же сделкам, по которым они выглядят хорошо, —
подгонка (вердикт 08.12: «вердикт — на всю группу; отбор победителей из неё
по тому же замеру — подгонка»). Поэтому ревизия отвечает на два вопроса, и
второй решает:

  1) какая монета как торговалась по всей истории ТФ клеткой, которой книга
     торгует сейчас (по группе и стороне: настройки подбора, где они
     применяются, иначе правило 07.12), против случайного входа той же
     стороны с теми же выходами в том же фолде; плюс по половинам и фолдам;
  2) помогает ли исключение монет ВПЕРЁД: в каждом фолде k ≥ 2 монеты
     отбираются только по сделкам фолдов < k, исход считается в фолде k.

Задано ДО прогона (28.12):
  — фолды — календарные по окну истории ТФ (donchian_wfo.fold_bounds от
    DAYS назад, FOLDS); к каждой сделке — CONTROLS_PER_TRADE случайных входов
    в её фолде;
  — категория монеты по всей истории (n ≥ MIN_N): stable_plus — средний R > 0
    и правило лучше контроля в обеих половинах её сделок; stable_minus —
    средний R < 0 и хуже контроля в обеих; иначе mixed; меньше MIN_N — few;
  — правило A «убрать убыточные»: в фолде k исключаются монеты, у которых до
    k не меньше MIN_PRIOR сделок, средний R < 0 и он хуже контроля;
    правило B «оставить только плюсовые»: остаются монеты с MIN_PRIOR+
    сделками, средним R > 0 и лучше контроля, остальные исключаются;
  — польза правила = −(сумма R исключённых сделок в фолде k), сумма по
    фолдам; фон — исключение того же числа монет наугад (RANDOM_DRAWS раз,
    seed SEED): доля случайных исключений с не меньшей пользой;
  — исключение монет обосновано, только если польза правила > 0 в
    большинстве фолдов k ≥ 2 и доля случайных с не меньшей пользой < 0.05.
    Иначе разница монет — шум, состав не меняется. 28.12 после первого
    прогона добавлено: и польза в сумме по фолдам > 0 (см. forward_test).

Первый прогон 28.12 (1d, 4h, 1h, 1w; 16 пар группа × сторона, 32 проверки):
у ячеек в деньгах исключение монет по прошлому в сумме теряло везде —
1d base long A −17.9R / B −770R, 4h base long A −19.2R / B −9.1R, 4h ext long
A −37.6R / B −87.9R, 1h base long A −27.5R / B −85.9R. Формально прошли 2
проверки из 32 (ожидаемо случайно ≈ 1.6): 4h base long B (в сумме −9.1R) и
бумажный 1h base short B (+35.1R).

Итог в книги НЕ пишется и торговлю не меняет. Отдельно — сделки самой книги
(вся сохранённая история) по монетам и режимам: что было с начала торговли;
это описание, а не основание для отбора — сделок на монету единицы.
Прогон в фоне, один за раз и не одновременно с подбором, пробой и
симуляцией риска.
"""
from __future__ import annotations

import random
import threading
import time

from services import donchian_engine as E
from services import donchian_tf_test as tt
from services import donchian_wfo as W
from services import htf_trend_test as H

MIN_N = 8
MIN_PRIOR = 5
RANDOM_DRAWS = 2000
SEED = 20261228
P_MAX = 0.05
SIDES = ("long", "short")


def cells_for(book) -> dict[str, dict[str, str]]:
    """Клетка, которой книга торгует сейчас: группа → сторона → ключ."""
    out: dict[str, dict[str, str]] = {}
    for g in ("base", "ext"):
        out[g] = {}
        for sd in SIDES:
            try:
                p = book.params_for(g, sd)
            except Exception:  # noqa: BLE001 — без подбора — правило 07.12
                p = None
            out[g][sd] = E.params_key(p) if p else W.REFS["rule_0712"]
    return out


def _avg(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 4) if vals else None


def coin_trades(D: W.SymbolData, tf: str, side: str, key: str, bounds: list[int], k: int) -> list[dict]:
    """Сделки клетки по стороне за всю историю: фолд, R и средний R контроля —
    k случайных входов той же стороны с теми же выходами в том же фолде."""
    p = E.parse_params(key)
    if p is None:
        return []
    rnd = random.Random(f"{D.sym}:coins:{tf}:{side}:{key}")
    out = []
    ranges = []
    for f in range(len(bounds) - 1):
        t_to = bounds[f + 1] if f + 1 < len(bounds) - 1 else 2 ** 62
        ranges.append(D.bar_range(bounds[f], t_to))
    for i0, sd, r, _xj, _held in D.trades(p):
        if sd != side:
            continue
        f = next((j for j, (lo, hi) in enumerate(ranges) if lo <= i0 < hi), None)
        if f is None:
            continue
        lo, hi = ranges[f]
        ctrl = [r2 for _b, (r2, _x2, _h2) in D.controls(p, sd, rnd, lo, hi, k)]
        out.append({"ts": int(D.ts[i0]), "fold": f, "r": float(r),
                    "ctrl": sum(ctrl) / len(ctrl) if ctrl else None})
    return out


def coin_stats(trades: list[dict], folds: int) -> dict:
    """Монета по всей истории: средний R, контроль, разница, половины, фолды, категория."""
    n = len(trades)
    rs = [t["r"] for t in trades]
    cs = [t["ctrl"] for t in trades if t["ctrl"] is not None]
    half = n // 2
    halves = []
    for part in (trades[:half], trades[half:]):
        pr = [t["r"] for t in part]
        pc = [t["ctrl"] for t in part if t["ctrl"] is not None]
        a, c = _avg(pr), _avg(pc)
        halves.append({"n": len(part), "r": a, "edge": round(a - c, 4) if a is not None and c is not None else None})
    per_fold = []
    for f in range(folds):
        part = [t for t in trades if t["fold"] == f]
        per_fold.append({"n": len(part), "sum_r": round(sum(t["r"] for t in part), 3),
                         "r": _avg([t["r"] for t in part])})
    avg_r, ctrl_r = _avg(rs), _avg(cs)
    if n < MIN_N:
        cat = "few"
    elif all(h["r"] is not None and h["edge"] is not None and h["r"] > 0 and h["edge"] > 0 for h in halves):
        cat = "stable_plus"
    elif all(h["r"] is not None and h["edge"] is not None and h["r"] < 0 and h["edge"] < 0 for h in halves):
        cat = "stable_minus"
    else:
        cat = "mixed"
    return {"n": n, "avg_r": avg_r, "sum_r": round(sum(rs), 3), "control_r": ctrl_r,
            "edge": round(avg_r - ctrl_r, 4) if avg_r is not None and ctrl_r is not None else None,
            "win_share": round(sum(1 for r in rs if r > 0) / n, 3) if n else None,
            "halves": halves, "folds": per_fold, "category": cat}


def _prior(trades: list[dict], k: int) -> tuple[int, float | None, float | None]:
    prev = [t for t in trades if t["fold"] < k]
    rs = [t["r"] for t in prev]
    cs = [t["ctrl"] for t in prev if t["ctrl"] is not None]
    return len(prev), _avg(rs), _avg(cs)


def excluded_by(rule: str, trades: list[dict], k: int) -> bool:
    n, r, c = _prior(trades, k)
    if rule == "A":
        return n >= MIN_PRIOR and r is not None and c is not None and r < 0 and r < c
    if rule == "B":
        return not (n >= MIN_PRIOR and r is not None and c is not None and r > 0 and r > c)
    raise ValueError(rule)


def forward_test(by_coin: dict[str, list[dict]], folds: int, rule: str, *,
                 draws: int = RANDOM_DRAWS, seed: int = SEED) -> dict:
    """Польза правила вперёд и фон случайного исключения того же числа монет."""
    rnd = random.Random(f"{seed}:{rule}")
    per_fold = []
    total = 0.0
    excl_trades = 0
    rand_tot = [0.0] * max(0, draws)
    for k in range(1, folds):
        in_fold = {s: [t for t in ts if t["fold"] == k] for s, ts in by_coin.items()}
        active = [s for s, ts in in_fold.items() if ts]
        if not active:
            continue
        excl = [s for s in active if excluded_by(rule, by_coin[s], k)]
        gain = -sum(t["r"] for s in excl for t in in_fold[s])
        total += gain
        excl_trades += sum(len(in_fold[s]) for s in excl)
        per_fold.append({"fold": k, "coins": len(active), "excluded": sorted(excl),
                         "excluded_trades": sum(len(in_fold[s]) for s in excl), "gain_r": round(gain, 3)})
        m = len(excl)
        sums = {s: sum(t["r"] for t in in_fold[s]) for s in active}
        for d in range(draws):
            pick = rnd.sample(active, m) if m else []
            rand_tot[d] += -sum(sums[s] for s in pick)
    p = (sum(1 for x in rand_tot if x >= total - 1e-12) / draws) if draws and per_fold else None
    positive = sum(1 for f in per_fold if f["gain_r"] > 0)
    # (28.12, после первого прогона) польза в сумме обязана быть > 0: на 4h base long
    # правило B было в плюсе в 2 фолдах из 3 и лучше случайного (p 0.02), а в сумме
    # теряло 9.1R — «лучше случайного исключения» не значит «лучше, чем ничего не
    # исключать». Поправка только ужесточает правило.
    justified = (bool(per_fold) and total > 0 and positive * 2 > len(per_fold)
                 and p is not None and p < P_MAX)
    return {"rule": rule, "gain_r": round(total, 3), "excluded_trades": excl_trades,
            "folds_positive": f"{positive}/{len(per_fold)}", "p_random": None if p is None else round(p, 4),
            "justified": justified, "per_fold": per_fold}


def book_by_coin(history: list[dict]) -> dict:
    """Сделки книги по монетам и режимам — описание с начала торговли."""
    out: dict = {}
    for h in history:
        if h.get("r") is None:
            continue
        sym = h.get("symbol")
        row = out.setdefault(sym, {"n": 0, "sum_r": 0.0, "pnl_usdt": 0.0, "by_mode": {}, "reasons": {}})
        row["n"] += 1
        row["sum_r"] += float(h["r"])
        row["pnl_usdt"] += float(h.get("pnl_usdt") or 0.0)
        m = row["by_mode"].setdefault(str(h.get("mode") or "paper"), {"n": 0, "sum_r": 0.0, "pnl_usdt": 0.0})
        m["n"] += 1
        m["sum_r"] += float(h["r"])
        m["pnl_usdt"] += float(h.get("pnl_usdt") or 0.0)
        why = str(h.get("reason") or "?")
        row["reasons"][why] = row["reasons"].get(why, 0) + 1
    for row in out.values():
        row["sum_r"] = round(row["sum_r"], 3)
        row["avg_r"] = round(row["sum_r"] / row["n"], 3)
        row["pnl_usdt"] = round(row["pnl_usdt"], 4)
        for m in row["by_mode"].values():
            m["sum_r"] = round(m["sum_r"], 3)
            m["pnl_usdt"] = round(m["pnl_usdt"], 4)
    return dict(sorted(out.items(), key=lambda kv: kv[1]["sum_r"]))


def coins_run(tf: str, groups: dict[str, list[str]], cells: dict[str, dict[str, str]], load, cost_fn,
              now_ms: int, progress=None, forget=None) -> dict:
    """Один проход по монетам: свечи → сделки клетки книги по сторонам с
    контролем → статистика монет и проверка исключения вперёд. Фолды —
    календарные по окну истории ТФ (DAYS), как у подбора. Чистая функция от
    load/cost_fn (тесты гоняют её на готовых свечах)."""
    tf_ms = E.TF_MS[tf]
    k = max(1, int(W.CONTROLS_PER_TRADE.get(tf, 1)))
    folds = int(W.FOLDS)
    bounds = W.fold_bounds(now_ms - int(W.DAYS[tf] * W.DAY_MS), now_ms, folds)
    errors: dict = {}
    costs: dict = {}
    trades: dict = {g: {sd: {} for sd in SIDES} for g in groups}
    spans: dict = {g: {} for g in groups}
    syms = [(g, s) for g, ss in groups.items() for s in ss]
    for idx, (group, sym) in enumerate(syms):
        if progress:
            progress(f"монеты {idx}/{len(syms)} {sym}")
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
        cost = float(cost_fn(sym))
        costs[sym] = round(cost, 4)
        spans[group][sym] = H._span(cs)
        D = W.SymbolData(sym, cs, tf, cost)
        for sd in SIDES:
            trades[group][sd][sym] = coin_trades(D, tf, sd, cells[group][sd], bounds, k)
        del D
        if forget:
            forget(sym)
    out_groups: dict = {}
    for group in groups:
        if not spans[group]:
            continue
        sides_out = {}
        for sd in SIDES:
            by_coin = trades[group][sd]
            stats = {s: coin_stats(ts, folds) for s, ts in by_coin.items()}
            cats: dict = {}
            for s, x in stats.items():
                cats.setdefault(x["category"], []).append(s)
            all_r = [t["r"] for ts in by_coin.values() for t in ts]
            sides_out[sd] = {"cell": cells[group][sd], "trades": len(all_r), "avg_r": _avg(all_r),
                             "coins": dict(sorted(stats.items(), key=lambda kv: (kv[1]["avg_r"] is None,
                                                                                 kv[1]["avg_r"] or 0.0))),
                             "categories": {c: sorted(v) for c, v in sorted(cats.items())},
                             "forward": {r: forward_test(by_coin, folds, r) for r in ("A", "B")}}
        out_groups[group] = {"symbols": sorted(spans[group]), "spans": spans[group], "sides": sides_out}
    return {"tf": tf, "bounds": [W._date(b) for b in bounds], "groups": out_groups, "errors": errors,
            "costs_pct": costs, "controls_per_trade": k, "folds": folds, "days": W.DAYS[tf],
            "rule": {"min_n": MIN_N, "min_prior": MIN_PRIOR, "random_draws": RANDOM_DRAWS, "seed": SEED,
                     "p_max": P_MAX}}


def coins_evaluate(data: dict[str, list], *, tf: str, cost_fn, groups: dict[str, list[str]],
                   cells: dict[str, dict[str, str]], now_ms: int | None = None) -> dict:
    """Ревизия на готовых свечах (тесты)."""
    return coins_run(tf, groups, cells, lambda s: data.get(s) or [], cost_fn, int(now_ms or time.time() * 1000))


def table(res: dict) -> list[dict]:
    """Строки сводки: группа × сторона × монета."""
    rows = []
    for group, g in (res.get("groups") or {}).items():
        for sd, x in ((g or {}).get("sides") or {}).items():
            for sym, c in (x.get("coins") or {}).items():
                rows.append({"group": group, "side": sd, "symbol": sym, "category": c.get("category"),
                             "n": c.get("n"), "avg_r": c.get("avg_r"), "control_r": c.get("control_r"),
                             "edge": c.get("edge"), "halves": [h.get("r") for h in c.get("halves") or []],
                             "cost_pct": (res.get("costs_pct") or {}).get(sym)})
    return rows


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULTS: dict[str, dict] = {}
_LOCK = threading.Lock()


def running() -> bool:
    with _LOCK:
        return _STATE.get("status") == "running"


def _worker(tf: str) -> None:
    from services import candle_store, tp_reachability

    def progress(msg: str) -> None:
        with _LOCK:
            _STATE["progress"] = msg

    try:
        book = E.get_book(tf)
        cells = cells_for(book)
        res = coins_run(tf, tt._groups(), cells, lambda s: tt._load(s, tf, W.DAYS[tf]),
                        lambda s: float(tp_reachability.round_trip_cost_pct(s)), int(time.time() * 1000),
                        progress=progress, forget=lambda s: candle_store.forget(s, tf))
        with E._LOCK:
            history = list(book.history)
        arch = E.archive(tf)                 # вся история, если архив длиннее памяти
        if arch is not None and len(arch) >= len(history):
            history = arch
        res.update({"table": table(res), "book": {"trades": len(history), "by_coin": book_by_coin(history)},
                    "finished_at": time.time()})
        with _LOCK:
            _RESULTS[tf] = res
            _STATE.update({"status": "done", "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "tf": None, "error": f"{tf}: {str(exc)[:500]}"})


def _busy_other() -> dict | None:
    from services import donchian_probe as P
    from services import donchian_risk_sim as RS

    with tt._LOCK:
        if tt._STATE.get("status") == "running":
            return {"running": "donchian-tf-test", "running_tf": tt._STATE.get("tf")}
    if W.running():
        return {"running": "donchian-wfo"}
    if P.running():
        return {"running": "donchian-probe"}
    if RS.running():
        return {"running": "donchian-risk-sim"}
    return None


def start_or_get(tf: str, refresh: bool = False) -> dict:
    tf = str(tf or "").strip().lower()
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    other = _busy_other()
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            if st.get("tf") == tf:
                return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                        "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
            return {"status": "busy", "running": "donchian-coins", "running_tf": st.get("tf"),
                    "progress": st.get("progress"), "note": "одновременно идёт одна ревизия — повтори после неё"}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{tf}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        if not refresh and _RESULTS.get(tf):
            return {"status": "done", **_RESULTS[tf]}
        if other:
            return {"status": "busy", **other, "note": "ревизия запустится после него (повтори запрос)"}
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "старт",
                       "error": None})
    threading.Thread(target=_worker, args=(tf,), name=f"donchian-coins-{tf}", daemon=True).start()
    return {"status": "started", "tf": tf}
