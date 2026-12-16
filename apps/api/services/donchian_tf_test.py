"""Дончиан 20/10 на любом таймфрейме — проверка до денег (#donchian-universal-2026-12-10).

Вопрос: даёт ли то же правило перевес после издержек на W1, D1, H4, H1, M15,
M5 — и с фильтрами из таблицы владельца там, где таблица их советует.

Задано ДО замера и не подгоняется под результат:
  — правило: как в htf_trend_test (Дончиан 20/10 в барах таймфрейма, вход по
    открытию следующего бара, стоп 2 ATR(20), выход по каналу 10 против
    позиции, издержки круга, funding лонгу 0.03%/сут, шорту 0); контроль —
    случайный вход той же стороны с теми же выходами; соседи 10/5, 30/15, 55/20;
  — варианты (donchian_engine.VARIANTS_BY_TF): везде — без фильтра; H1/H4 —
    плюс EMA200 (лонг выше, шорт ниже) и ADX(14) ≥ 20; M5/M15 — плюс часы
    ликвидности 12–21 UTC. На D1 SMA200/ADX/объём отвергнуты 07.12;
  — история: W1/D1 до 3000 дней, H4 1500, H1 730, M15 240, M5 120 (молодая
    монета — сколько есть);
  — вердикт — правило donchian_universe (все условия), отдельно на группу
    символов base (исходные) и ext (расширение): ≥10 символов и ≥150 сделок;
    правило − контроль ≥ +0.20R в обеих половинах; средний R > 0 в обеих;
    ≥60% символов в плюсе; соседи выше контроля.

Фиксация прибыли и вход без подтверждения закрытием (#donchian-exits-2026-12-11,
запрос владельца 11.12: «логика, при которой фиксируется прибыль, возможно без
подтверждения пробоя»). Тоже ячейки, заданы до замера, числа одни на все ТФ:
  — выходы: tp2r (цель +2R целиком, иначе канал), half1r_be (половина на
    +1R, остаток — безубыток и канал), chandelier3 (трейлинг 3 ATR от
    экстремума вместо канала, пробой канала входа в обратную сторону —
    разворот, как в книге: позиция на символ одна; трейлинг на D1 07.12 был
    хуже канала);
  — вход intrabar: как у исходных «черепах» — цена прошла канал внутри бара,
    вход по уровню канала (по открытию, если открылись за ним), без ожидания
    закрытия; бар с пробоем в обе стороны пропускается. Бар входа тоже
    проверяется: экстремум в сторону сделки и закрытие — после входа, а
    противоположный край мог быть и до; спорный стоп считается сработавшим,
    как стоп и цель в одном баре. Книга пока так не входит — это проверка;
  — без фильтра; контроль — случайный вход с теми же выходами. Выход сам
    перевес не создаёт: на случайном входе любая схема выхода даёт около нуля
    до издержек (остановка мартингала), поэтому сравнение с контролем — то же.
Ячеек больше — выше шанс случайного accept; вердикт строгий (обе половины,
доля символов, соседи), а принятый вариант идёт в деньги только через ту же
книгу: dry_run и правило перехода.

Вердикт пишется в книгу таймфрейма вместе со списком символов, на которых
он измерен, и решает, какие ячейки (таймфрейм, группа, вариант) могут идти
в деньги (services/donchian_live.py): выше бумаги — только эти символы. Отбирать
из группы «лучшие символы» по этому же замеру нельзя — это подгонка. Чем
больше вариантов, тем выше шанс случайного accept: поэтому их три на
таймфрейм, заданы таблицей, а не перебором.
"""
from __future__ import annotations

from array import array
import random
import threading
import time
from datetime import datetime, timezone

from services import donchian_engine as E
from services import donchian_universe as U
from services import htf_trend_test as H

class _Acc:
    """Сделки ячейки компактно (≈34 байта на сделку): прогон H1/M5 держит
    миллионы сделок на все ячейки, словари в память сервиса не помещаются.
    Словари собираются по одной ячейке на время подсчёта."""
    __slots__ = ("sym", "side", "kind", "ts", "r", "held")

    def __init__(self):
        self.sym: list[str] = []
        self.side = bytearray()
        self.kind = bytearray()
        self.ts = array("q")
        self.r = array("d")
        self.held = array("d")

    def add(self, trades: list[dict]) -> "_Acc":
        for t in trades:
            self.sym.append(t["sym"])
            self.side.append(1 if t["side"] == "long" else 0)
            self.kind.append(1 if t["kind"] == "rule" else 0)
            self.ts.append(int(t["ts"]))
            self.r.append(float(t["r"]))
            self.held.append(float(t["held_days"]))
        return self

    def __len__(self) -> int:
        return len(self.r)

    def dicts(self) -> list[dict]:
        return [{"sym": s, "side": "long" if sd else "short", "exit": "channel",
                 "kind": "rule" if k else "control", "ts": ts,
                 "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year, "r": r, "held_days": h}
                for s, sd, k, ts, r, h in zip(self.sym, self.side, self.kind, self.ts, self.r, self.held)]


DAYS = {"1w": 3000.0, "1d": 3000.0, "4h": 1500.0, "1h": 730.0, "15m": 240.0, "5m": 120.0}
PARAMS = [H.SYSTEMS["donchian"]["primary"]] + list(H.SYSTEMS["donchian"]["neighbors"])
ATR_N = H.SYSTEMS["donchian"]["atr_n"]
ENTRIES = ("close", "intrabar")


def cells_for(tf: str) -> list[tuple[str, str, str, str]]:
    """(имя ячейки, фильтр, вход, выход): фильтры таблицы с правилом 07.12 и
    все сочетания входа и выхода без фильтра."""
    out = [(E.cell_key(v), v, "close", "channel") for v in E.VARIANTS_BY_TF[tf]]
    for entry in ENTRIES:
        for ex in E.EXITS:
            if entry == "close" and ex == "channel":
                continue
            out.append((E.cell_key("none", entry, ex), "none", entry, ex))
    return out


def intrabar_signals(cs: list, n: int) -> list[tuple[int, str, float]]:
    """(бар входа, сторона, цена): цена прошла канал n прошлых баров внутри
    бара i — вход по уровню канала или по открытию, если открылись за ним."""
    out = []
    for i in range(n, len(cs) - 1):
        hi = max(float(c[2]) for c in cs[i - n:i])
        lo = min(float(c[3]) for c in cs[i - n:i])
        o, h, l = float(cs[i][1]), float(cs[i][2]), float(cs[i][3])
        up, dn = h > hi, l < lo
        if up and dn:
            continue                      # пробой в обе стороны — порядок неизвестен
        if up:
            out.append((i, "long", max(o, hi)))
        elif dn:
            out.append((i, "short", min(o, lo)))
    return out


def simulate_x(cs: list, i_entry: int, side: str, *, entry: float, stop_dist: float, atr_abs: float,
               exit_kind: str, chan, cost_pct: float, bar_days: float) -> dict | None:
    """R сделки с выходом exit_kind. Вход по цене entry на баре i_entry, стоп
    и выходы проверяются с него же. chan(j, side) — сигнал выйти по открытию
    следующего бара: канал выхода, у трейлинга — пробой в обратную сторону.
    channel и chandelier3 без разворота повторяют htf_trend_test.simulate
    (channel / trail) сделка в сделку. В одном баре стоп и цель — первым
    считается стоп. Трейлинг k ATR — у chandelier3 (k = 3) и у выходов
    trailK сетки подбора (#donchian-wfo-2026-12-16)."""
    is_long = side == "long"
    sign = 1.0 if is_long else -1.0
    if entry <= 0 or stop_dist <= 0:
        return None
    risk_pct = stop_dist / entry * 100
    stop = entry - sign * stop_dist
    tp = entry + sign * E.TP_R * stop_dist if exit_kind == "tp2r" else None
    p1 = entry + sign * E.PARTIAL_R * stop_dist if exit_kind == "half1r_be" else None
    extreme = entry
    k_trail = E.trail_mult(exit_kind)
    max_bars = int(H.MAX_HOLD_DAYS / bar_days)
    j0 = i_entry
    legs: list[tuple[float, float, int]] = []          # (доля, цена выхода, бар)
    open_share = 1.0
    pending = False
    for j in range(j0, min(i_entry + max_bars, len(cs))):
        o, h, l, c = (float(x) for x in cs[j][1:5])
        if pending:                                     # выход по сигналу прошлого бара — на открытии
            legs.append((open_share, o, j))
            open_share = 0.0
            break
        if (l <= stop) if is_long else (h >= stop):
            legs.append((open_share, min(o, stop) if is_long else max(o, stop), j))
            open_share = 0.0
            break
        if tp is not None and ((h >= tp) if is_long else (l <= tp)):
            legs.append((open_share, max(o, tp) if is_long else min(o, tp), j))
            open_share = 0.0
            break
        if p1 is not None and ((h >= p1) if is_long else (l <= p1)):
            legs.append((E.PARTIAL_SHARE, max(o, p1) if is_long else min(o, p1), j))
            open_share = 1.0 - E.PARTIAL_SHARE
            p1 = None
            stop = entry                                # безубыток — со следующего бара
        if k_trail is not None:
            extreme = max(extreme, h) if is_long else min(extreme, l)
            trail = extreme - sign * k_trail * atr_abs
            stop = max(stop, trail) if is_long else min(stop, trail)
        if chan(j, side):
            pending = True
    if open_share > 0:
        j_exit = min(i_entry + max_bars, len(cs)) - 1
        if j_exit < j0 + 1 and not legs:
            return None
        legs.append((open_share, float(cs[j_exit][4]), j_exit))
    move = sum(sh * (px - entry) * sign / entry * 100 for sh, px, _ in legs)
    funding = (sum(sh * H.FUNDING_PER_DAY_PCT * (j - i_entry + 1) * bar_days for sh, _, j in legs)
               if is_long else 0.0)
    exit_j = max(j for _, _, j in legs)
    return {"r": (move - cost_pct - funding) / risk_pct, "exit_j": exit_j,
            "held_days": (exit_j - i_entry + 1) * bar_days}


def _seed(sym: str, tf: str, variant: str, params: tuple) -> str:
    # D1 без фильтра — тот же сид, что у htf_trend_test: контроль совпадает
    # с замером 07.12 сделка в сделку. variant — имя ячейки (у прежних
    # ячеек — имя фильтра, сиды прежние).
    if tf == "1d" and variant == "none":
        return f"{sym}:donchian:{params}"
    return f"{sym}:donchian:{tf}:{variant}:{params}"


def symbol_trades(sym: str, cs: list, params: tuple, *, tf: str, variant: str, cost: float,
                  with_control: bool = True, entry: str = "close", exit_kind: str = "channel",
                  cache: dict | None = None) -> list[dict]:
    """Сделки правила и контроля по символу для ячейки (фильтр, вход, выход)."""
    from services.vol_trend_test import atr

    cache = {} if cache is None else cache
    tf_ms = E.TF_MS[tf]
    bar_days = tf_ms / E.DAY_MS
    a = cache.get("atr")
    if a is None:
        a = cache["atr"] = atr(cs, ATR_N)
    key_sig = ("sig", entry, params[0])
    sigs = cache.get(key_sig)
    if sigs is None:
        if entry == "intrabar":
            sigs = intrabar_signals(cs, params[0])
        else:
            sigs = [(i0, sd, float(cs[i0][1])) for i0, sd in H.donchian_signals(cs, params[0]) if i0 < len(cs)]
        cache[key_sig] = sigs
    if variant != "none":
        ind = cache.get(("ind", variant))
        if ind is None:
            ind = cache[("ind", variant)] = E.variant_indicators(cs, variant)
        # сигнальный бар: у входа по закрытию — предыдущий, у intrabar — сам бар входа
        sigs = [x for x in sigs if E.variant_pass(variant, ind, cs, x[0] - 1 if entry == "close" else x[0],
                                                   x[1], tf_ms, cost_pct=cost)]
    if E.trail_mult(exit_kind) is not None:
        # канал не выход; пробой канала входа в обратную сторону — разворот
        chan = cache.get(("rev", params[0]))
        if chan is None:
            opp: dict = {"long": set(), "short": set()}
            for i0, sd in H.donchian_signals(cs, params[0]):
                opp[sd].add(i0 - 1)              # бар закрытия за каналом
            chan = cache[("rev", params[0])] = (
                lambda j, side, _o=opp: j in _o["short" if side == "long" else "long"])
    else:
        chan = cache.get(("chan", params[1]))
        if chan is None:
            chan = cache[("chan", params[1])] = H._channel_exit_fn("donchian", cs, params[1])
    rnd = random.Random(_seed(sym, tf, cell_key_of(variant, entry, exit_kind), params))
    trades: list[dict] = []
    busy_until = {"long": -1, "short": -1}
    for i0, side, px in sigs:
        atr_i = a[i0 - 1] if i0 >= 1 else None
        if i0 <= busy_until[side] or i0 >= len(cs) or not atr_i:
            continue
        res = simulate_x(cs, i0, side, entry=px, stop_dist=H.STOP_ATR * atr_i, atr_abs=atr_i,
                         exit_kind=exit_kind, chan=chan, cost_pct=cost, bar_days=bar_days)
        if res is None:
            continue
        busy_until[side] = res["exit_j"]
        ts = int(cs[i0][0])
        # ключ exit — для сводки htf_trend_test (её читает вердикт); выход ячейки — в её имени
        trades.append({"sym": sym, "side": side, "exit": "channel", "kind": "rule", "ts": ts,
                       "year": datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year, **res})
        if with_control:
            lo = max(ATR_N + 2, 1)
            if len(cs) - 2 <= lo:
                continue
            k = rnd.randrange(lo, len(cs) - 2)
            if a[k - 1]:
                e2 = float(cs[k][1])
                r2 = simulate_x(cs, k, side, entry=e2, stop_dist=H.STOP_ATR * a[k - 1], atr_abs=a[k - 1],
                                exit_kind=exit_kind, chan=chan, cost_pct=cost, bar_days=bar_days)
                if r2:
                    t2 = int(cs[k][0])
                    trades.append({"sym": sym, "side": side, "exit": "channel", "kind": "control", "ts": t2,
                                   "year": datetime.fromtimestamp(t2 / 1000, tz=timezone.utc).year, **r2})
    return trades


def cell_key_of(variant: str, entry: str, exit_kind: str) -> str:
    return E.cell_key(variant, entry, exit_kind)


def _rows(x) -> list[dict]:
    return x.dicts() if isinstance(x, _Acc) else (x or [])


def cell_result(acc: dict, spans: dict, tf: str) -> dict:
    """Сводка ячейки в формате htf_trend_test._result — его читает вердикт.
    acc: параметры → список сделок или _Acc (словари — по одному набору
    параметров за раз)."""
    prim = PARAMS[0]
    nb = {}
    for p in PARAMS[1:]:
        s = H.summarize(_rows(acc.get(p)), detail=False)
        nb["/".join(map(str, p))] = {k: {"rule": v["rule"].get("avg_r"), "control": v["control"].get("avg_r"),
                                         "n": v["rule"].get("n")} for k, v in s.items()}
    return {"system": "donchian", "tf": tf, "primary": "/".join(map(str, prim)),
            "groups": H.summarize(_rows(acc.get(prim))), "neighbors": nb, "data_span": spans}


def evaluate(data: dict[str, list], *, tf: str, cost_fn, groups: dict[str, list[str]]) -> dict:
    """Чистая функция: вердикты по (группа, вариант) на готовых свечах."""
    out: dict = {}
    for key, variant, entry, exit_kind in cells_for(tf):
        for group, syms in groups.items():
            acc = {p: [] for p in PARAMS}
            spans = {}
            for sym in syms:
                cs = data.get(sym) or []
                if not cs:
                    continue
                spans[sym] = H._span(cs)
                for p in PARAMS:
                    acc[p] += symbol_trades(sym, cs, p, tf=tf, variant=variant, cost=float(cost_fn(sym)),
                                            entry=entry, exit_kind=exit_kind)
            res = cell_result(acc, spans, tf)
            out.setdefault(group, {})[key] = {"verdict": U.verdict(res), "summary": _brief(res)}
    return out


def _brief(res: dict) -> dict:
    """Короткая сводка для ответа: основное правило по сторонам и половинам."""
    g = res.get("groups") or {}
    out = {}
    for key in ("both.channel", "long.channel", "short.channel"):
        v = g.get(key) or {}
        out[key] = {"rule": v.get("rule"), "control": v.get("control"), "halves": v.get("halves"),
                    "rule_minus_control_halves": v.get("rule_minus_control_halves"),
                    "symbols_positive": v.get("symbols_positive"), "by_year": v.get("by_year"),
                    "curve": v.get("curve")}
    out["neighbors"] = res.get("neighbors")
    out["symbols"] = len(res.get("data_span") or {})
    return out


def _row(group: str, key: str, verdict: dict, res: dict) -> dict:
    """Строка сводной таблицы: ячейка, вердикт, правило и контроль, половины."""
    both = (res.get("groups") or {}).get("both.channel") or {}
    checks = verdict.get("checks") or {}
    return {"group": group, "cell": key, "verdict": verdict.get("verdict"),
            "n": (both.get("rule") or {}).get("n"), "rule_r": (both.get("rule") or {}).get("avg_r"),
            "control_r": (both.get("control") or {}).get("avg_r"),
            "rule_halves": checks.get("rule_halves"), "edge_halves": checks.get("rule_minus_control_halves"),
            "symbols_positive": checks.get("symbols_positive"),
            "max_drawdown_r": (both.get("curve") or {}).get("max_drawdown_r")}


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULTS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _groups() -> dict[str, list[str]]:
    base = E._base_symbols()
    ext = [s for s in E._split(getattr(E.settings, "DONCHIAN_EXTRA_SYMBOLS", "")) if s not in base]
    return {"base": base, "ext": ext}


def _load(sym: str, tf: str, days: float) -> list:
    """История символа. Монета моложе окна: первая страница биржи пустая и
    пейджер стоит — окно сокращается на 20%, пока не дойдёт до истории; как в
    htf_trend_test/donchian_universe — до 120 дней (у M15/M5 окно и так
    короче). (#tf-test-young-coins-2026-12-10) Прежде сжатие останавливалось
    на 30% окна (900 дней у D1), и монеты моложе — HYPE, PI, ZEC, CHIP, ENA —
    выпадали из замера с «0 баров»."""
    from services import candle_store

    bars_per_day = E.DAY_MS / E.TF_MS[tf]
    d, cs = days, []
    floor = min(120.0, days * 0.3)
    while d >= floor:
        need = d * bars_per_day
        cs = candle_store.get(sym, tf=tf, days=d, max_pages=int(need / 100) + 20)
        if len(cs) >= need * 0.5:
            break
        candle_store.forget(sym, tf)       # монета моложе окна — укорачиваем
        d *= 0.8
    return cs


def _worker(tf: str) -> None:
    from services import candle_store, tp_reachability

    groups = _groups()
    cost_fn = lambda s: float(tp_reachability.round_trip_cost_pct(s))  # noqa: E731
    try:
        acc: dict = {}        # (группа, ячейка, параметры) → сделки (_Acc)
        spans: dict = {}
        errors: dict = {}
        syms = [(g, s) for g, ss in groups.items() for s in ss]
        for idx, (group, sym) in enumerate(syms):
            with _LOCK:
                _STATE["progress"] = f"{idx}/{len(syms)} {sym}"
            try:
                cs = _load(sym, tf, DAYS[tf])
            except Exception as exc:  # noqa: BLE001
                errors[sym] = str(exc)[:200]
                continue
            if len(cs) < 150:
                errors[sym] = f"мало истории: {len(cs)} баров {tf}"
                candle_store.forget(sym, tf)
                continue
            spans.setdefault(group, {})[sym] = H._span(cs)
            cost = cost_fn(sym)
            cache: dict = {}
            for key, variant, entry, exit_kind in cells_for(tf):
                for p in PARAMS:
                    acc.setdefault((group, key, p), _Acc()).add(
                        symbol_trades(sym, cs, p, tf=tf, variant=variant, cost=cost, entry=entry,
                                      exit_kind=exit_kind, cache=cache))
            candle_store.forget(sym, tf)   # память: держим сделки, а не свечи
        verdicts: dict = {}
        table: list[dict] = []
        for group in groups:
            for key, _variant, _entry, _exit in cells_for(tf):
                cell = {p: acc.get((group, key, p)) for p in PARAMS}
                res = cell_result(cell, spans.get(group, {}), tf)
                v = U.verdict(res)
                covered = sorted(spans.get(group, {}))
                verdicts.setdefault(group, {})[key] = {"verdict": v, "summary": _brief(res),
                                                       "symbols": covered}
                table.append(_row(group, key, v, res))
                try:
                    E.get_book(tf).record_validation(group, key, v, symbols=covered)
                except Exception as exc:  # noqa: BLE001
                    errors[f"record:{group}:{key}"] = str(exc)[:200]
        result = {"tf": tf, "table": table, "rule": E.rule_params(), "days": DAYS[tf], "verdicts": verdicts,
                  "errors": errors,
                  "verdict_rule": {"min_symbols": U.MIN_SYMBOLS, "min_trades": U.MIN_TRADES,
                                   "min_edge_r": U.MIN_EDGE_R, "min_positive_share": U.MIN_POSITIVE_SHARE},
                  "variants": [c[0] for c in cells_for(tf)], "finished_at": time.time()}
        with _LOCK:
            _RESULTS[tf] = result
            _STATE.update({"status": "done", "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "tf": None, "error": f"{tf}: {str(exc)[:500]}"})


def _stored(tf: str) -> dict | None:
    """Вердикты из книги (переживают рестарт), если прогона в памяти нет."""
    try:
        book = E.get_book(tf)
    except Exception:  # noqa: BLE001
        return None
    if not book.validation:
        return None
    return {"tf": tf, "stored": True, "validation": book.validation,
            "note": "вердикты из книги; refresh=true — пересчитать"}


def _compact(res: dict) -> dict:
    keep = ("status", "tf", "table", "errors", "finished_at", "stored", "note", "progress", "elapsed_sec",
            "running_tf", "error")
    out = {k: res[k] for k in keep if k in res}
    if "validation" in res and "table" not in res:
        out["table"] = [{"group": g, "cell": k, "verdict": (v or {}).get("verdict"),
                         "rule_halves": ((v or {}).get("checks") or {}).get("rule_halves"),
                         "edge_halves": ((v or {}).get("checks") or {}).get("rule_minus_control_halves"),
                         "symbols_positive": ((v or {}).get("checks") or {}).get("symbols_positive")}
                        for g, by in (res.get("validation") or {}).items() for k, v in (by or {}).items()]
    return out


def start_or_get(tf: str, refresh: bool = False, compact: bool = False) -> dict:
    res = _start_or_get(tf, refresh)
    return _compact(res) if compact else res


def _start_or_get(tf: str, refresh: bool = False) -> dict:
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            if st.get("tf") == tf:
                return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                        "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
            return {"status": "busy", "running_tf": st.get("tf"), "progress": st.get("progress"),
                    "note": "одновременно считается один таймфрейм — повтори после него"}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{tf}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        res = _RESULTS.get(tf)
        if res and not refresh:
            return {"status": "done", **res}
        if not refresh:
            stored = _stored(tf)
            if stored:
                return {"status": "done", **stored}
        from services import donchian_wfo

        if donchian_wfo.running():
            # (#donchian-wfo-2026-12-16) подбор и проверка не идут одновременно: память и CPU сервиса
            return {"status": "busy", "running": "donchian-wfo", "running_tf": donchian_wfo._STATE.get("tf"),
                    "note": "идёт подбор donchian-wfo — проверка запустится после него (повтори запрос)"}
        _STATE.clear()
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(tf,), daemon=True).start()
    # 11.12: ячеек стало 8–10 вместо 1–3 (выходы, intrabar, costcap)
    hint = {"1w": "минуты", "1d": "3–6 минут", "4h": "~15–30 минут", "1h": "~30–60 минут",
            "15m": "~45–75 минут", "5m": "~60–120 минут"}[tf]
    return {"status": "computing", "tf": tf, "progress": "0",
            "note": f"качается история {tf} по {sum(len(v) for v in _groups().values())} символам — {hint}; "
                    f"опрашивай без refresh"}
