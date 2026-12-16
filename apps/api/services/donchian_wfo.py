"""Подбор настроек Дончиана под таймфрейм — walk-forward (#donchian-wfo-2026-12-16).

Запрос владельца 16.12 после видео про оптимизацию канала Дончиана во
Freqtrade (канал, EMA, ADX, Choppiness, трейлинг k ATR; подбор на 8 месяцах
одной монеты, проверка на 4 следующих, итог — вместе с месяцами подбора):
«оптимизировать настройки под каждый из используемых таймфреймов от 5m до 1w».

Подобранные числа сами по себе ничего не доказывают: из 144 клеток на прошлом
лучше всех будет какая-нибудь всегда. Поэтому подбор устроен так, что его
результат можно проверить на сделках, которых он не видел.

Задано ДО замера и не подгоняется под результат:
  — сетка (donchian_engine.WFO_GRID): канал входа 10/20/55 (выход по каналу
    5/10/20); выход — канал со стопом 2 ATR(20) или трейлинг k ATR, k = 2, 3, 4
    (стоп k ATR от входа, k ATR от экстремума, пробой канала входа в обратную
    сторону — разворот); фильтры на баре сигнала: EMA 50/200 по направлению,
    ADX(14) ≥ 20, Choppiness(14) < 40 — каждый включён или нет. 144 клетки.
    Правило 07.12 (n20.channel без фильтров) и правило из видео
    (n20.trail3.ema50.adx20.chop40) — клетки сетки. Механика сделки —
    donchian_tf_test.simulate_x: вход по открытию после закрытия за каналом,
    издержки круга, funding лонгу, на стороне одна сделка за раз;
  — история — donchian_tf_test.DAYS; от первой свечи группы до сейчас делится
    по календарю на 4 равных фолда;
  — настройки для фолда f (2-го, 3-го, 4-го) выбираются только по сделкам,
    закрытым до его начала: сделка, открытая раньше и закрытая внутри фолда,
    в отбор не идёт. Выбор — наибольший средний R после издержек среди клеток
    с ≥ MIN_TRADES_SELECT сделками в группе символов; поровну — по имени;
  — проверка — только сделки фолдов 2–4 по настройкам, выбранным до них
    (вне выборки). Контроль — случайный вход той же стороны в том же фолде
    с теми же выходами; соседи — выбранные настройки с двумя другими каналами
    входа сетки; вердикт — правило donchian_universe (≥10 символов и ≥150
    сделок, правило − контроль ≥ +0.20R в обеих половинах, средний R > 0 в
    обеих, ≥60% символов в плюсе, соседи выше контроля);
  — группы base и ext — отдельно, как во всех проверках.

Вердикт отвечает на вопрос «выбирает ли процедура подбора настройки, которые
работают дальше» — а не «хороши ли выбранные сейчас числа». Выбор по всей
истории (selected, им торгует книга) — та же процедура на всех сделках; его
средний R — в выборке и перевесом не является.

Опорные клетки REFS — фиксированные, их никто не выбирал на наших данных:
считаются по всей истории с обычным вердиктом (контроль — случайный вход по
всей истории). Это ответ «работает ли правило из видео на наших монетах».

Подбор пишет итог в книгу таймфрейма (DonchianBook.record_wfo и ячейка
проверки "wfo"). Книга торгует выбранными настройками, если таймфрейм в
DONCHIAN_WFO_APPLY: на бумаге — сразу (это и есть проверка вперёд), выше
бумаги — только при accept и выходе, который умеет live
(DonchianBook.params_for). Больше ничего не меняет.

Прогон в фоне: проход 1 — все клетки по каждому символу, в память идут
только число и сумма R по дню выхода; проход 2 — свечи заново (с диска) и
сделки выбранных клеток вне выборки, контроль, соседи, опорные клетки.
"""
from __future__ import annotations

import bisect
import itertools
import random
import threading
import time
from array import array
from collections import deque
from datetime import datetime, timezone

from services import donchian_engine as E
from services import donchian_tf_test as tt
from services import donchian_universe as U
from services import htf_trend_test as H

GRID = E.WFO_GRID
FOLDS = E.WFO_FOLDS
MIN_TRADES_SELECT = 50
TOP_N = 10
ATR_N = tt.ATR_N
DAYS = tt.DAYS
DAY_MS = E.DAY_MS
REFS = {"rule_0712": "n20.channel.ema0.adx0.chop0", "video": "n20.trail3.ema50.adx20.chop40"}


def combos() -> list[dict]:
    """Все клетки сетки в постоянном порядке."""
    return [{"n": n, "exit": ex, "ema": em, "adx": ax, "chop": ch}
            for n, ex, em, ax, ch in itertools.product(GRID["n"], GRID["exit"], GRID["ema"],
                                                       GRID["adx"], GRID["chop"])]


def neighbors_of(p: dict) -> list[dict]:
    """Те же настройки с двумя другими каналами входа сетки."""
    return [{**p, "n": n} for n in GRID["n"] if n != int(p["n"])]


def rolling_extreme(vals: list[float], n: int, take_max: bool) -> list[float | None]:
    """Максимум (минимум) vals[i−n:i] — окно ПРОШЛЫХ n баров, как у канала в
    htf_trend_test.donchian_signals; None, пока окна нет. O(len)."""
    out: list[float | None] = [None] * len(vals)
    dq: deque = deque()
    for i, v in enumerate(vals):
        if i >= n:
            while dq[0] < i - n:
                dq.popleft()
            out[i] = vals[dq[0]]
        if take_max:
            while dq and vals[dq[-1]] <= v:
                dq.pop()
        else:
            while dq and vals[dq[-1]] >= v:
                dq.pop()
        dq.append(i)
    return out


class SymbolData:
    """Свечи символа и всё, что подбор считает по ним. Сделка с одного сигнала
    одинакова во всех клетках с тем же каналом и выходом — считается один раз."""

    def __init__(self, sym: str, cs: list, tf: str, cost: float):
        from services.vol_trend_test import atr

        self.sym, self.tf, self.cs, self.cost = sym, tf, cs, float(cost)
        self.L = len(cs)
        self.ts = [int(b[0]) for b in cs]
        self.o = [float(b[1]) for b in cs]
        self.h = [float(b[2]) for b in cs]
        self.l = [float(b[3]) for b in cs]
        self.c = [float(b[4]) for b in cs]
        self.bar_days = E.TF_MS[tf] / DAY_MS
        self.max_bars = int(H.MAX_HOLD_DAYS / self.bar_days)
        self.atr = atr(cs, ATR_N)
        self._hi: dict = {}
        self._lo: dict = {}
        self._sigs: dict = {}
        self._rev: dict = {}
        self._flags: dict = {}
        self._pass: dict = {}
        self._sim: dict = {}
        self._ind: dict | None = None

    # ── каналы и сигналы ────────────────────────────────────────────────────
    def hi(self, n: int) -> list:
        if n not in self._hi:
            self._hi[n] = rolling_extreme(self.h, n, True)
        return self._hi[n]

    def lo(self, n: int) -> list:
        if n not in self._lo:
            self._lo[n] = rolling_extreme(self.l, n, False)
        return self._lo[n]

    def signals(self, n: int) -> list[tuple[int, str]]:
        """(бар входа, сторона) — ровно htf_trend_test.donchian_signals."""
        s = self._sigs.get(n)
        if s is None:
            hi, lo, c = self.hi(n), self.lo(n), self.c
            s = []
            for i in range(n, self.L - 1):
                if c[i] > hi[i]:
                    s.append((i + 1, "long"))
                elif c[i] < lo[i]:
                    s.append((i + 1, "short"))
            self._sigs[n] = s
        return s

    def reverse(self, n: int) -> dict[str, set]:
        """Сторона позиции → бары, на закрытии которых пробит канал входа в
        обратную сторону (у трейлинга это выход и разворот)."""
        r = self._rev.get(n)
        if r is None:
            r = {"long": set(), "short": set()}
            for i0, sd in self.signals(n):
                r["short" if sd == "long" else "long"].add(i0 - 1)
            self._rev[n] = r
        return r

    # ── фильтры ─────────────────────────────────────────────────────────────
    def indicators(self) -> dict:
        if self._ind is None:
            from services.donchian_portfolio import adx
            from services.vol_trend_test import ema

            ind = {"close": self.c, "adx": adx(self.cs, E.ADX_N), "chop": E.chop(self.cs, E.CHOP_N)}
            for e in GRID["ema"]:
                if e:
                    ind[f"ema{e}"] = ema(self.c, e)
            self._ind = ind
        return self._ind

    def passes(self, p: dict) -> list[bool] | None:
        """Фильтры клетки по сигналам её канала — donchian_engine.params_pass на
        баре сигнала, как в книге. None — клетка без фильтров."""
        n = int(p["n"])
        active = tuple((k, int(p[k])) for k in ("ema", "adx", "chop") if p.get(k))
        if not active:
            return None
        key = (n,) + active
        got = self._pass.get(key)
        if got is None:
            sigs = self.signals(n)
            ind = self.indicators()
            parts = []
            for k, v in active:
                fk = (n, k, v)
                f = self._flags.get(fk)
                if f is None:
                    f = self._flags[fk] = [E.params_pass({k: v}, ind, i0 - 1, sd) for i0, sd in sigs]
                parts.append(f)
            got = self._pass[key] = [all(x) for x in zip(*parts)]
        return got

    # ── сделки ──────────────────────────────────────────────────────────────
    def sim(self, n: int, exit_kind: str, i0: int, side: str) -> tuple | None:
        key = (n, exit_kind, i0, side)
        if key not in self._sim:
            self._sim[key] = self._simulate(n, exit_kind, i0, side)
        return self._sim[key]

    def _simulate(self, n: int, exit_kind: str, i0: int, side: str) -> tuple | None:
        """(R, бар выхода, дней) входа по открытию бара i0 — та же механика,
        что donchian_tf_test.simulate_x для channel и трейлинга (тест сверяет
        сделку в сделку), только на готовых массивах: прогон M5 — миллионы баров."""
        if i0 < 1 or i0 >= self.L:
            return None
        a = self.atr[i0 - 1]
        if not a:
            return None
        k = E.trail_mult(exit_kind)
        stop_dist = (k if k is not None else H.STOP_ATR) * a
        entry = self.o[i0]
        if entry <= 0 or stop_dist <= 0:
            return None
        is_long = side == "long"
        sign = 1.0 if is_long else -1.0
        risk_pct = stop_dist / entry * 100
        stop = entry - sign * stop_dist
        extreme = entry
        end = min(i0 + self.max_bars, self.L)
        o, h, l, c = self.o, self.h, self.l, self.c
        rev = lvl = None
        m = 0
        if k is not None:
            rev = self.reverse(n)[side]
        else:
            m = E.exit_n_of(n)
            lvl = self.lo(m) if is_long else self.hi(m)
        exit_px = None
        exit_j = -1
        pending = False
        for j in range(i0, end):
            if pending:                                   # выход по сигналу прошлого бара — на открытии
                exit_px, exit_j = o[j], j
                break
            if is_long:
                if l[j] <= stop:
                    exit_px, exit_j = (o[j] if o[j] < stop else stop), j
                    break
            elif h[j] >= stop:
                exit_px, exit_j = (o[j] if o[j] > stop else stop), j
                break
            if rev is not None:
                if is_long:
                    if h[j] > extreme:
                        extreme = h[j]
                elif l[j] < extreme:
                    extreme = l[j]
                trail = extreme - sign * k * a
                if (trail > stop) if is_long else (trail < stop):
                    stop = trail
                if j in rev:
                    pending = True
            elif j >= m and ((c[j] < lvl[j]) if is_long else (c[j] > lvl[j])):
                pending = True
        if exit_px is None:
            exit_j = end - 1
            if exit_j < i0 + 1:
                return None
            exit_px = c[exit_j]
        move = (exit_px - entry) * sign / entry * 100
        funding = H.FUNDING_PER_DAY_PCT * (exit_j - i0 + 1) * self.bar_days if is_long else 0.0
        return ((move - self.cost - funding) / risk_pct, exit_j, (exit_j - i0 + 1) * self.bar_days)

    def trades(self, p: dict) -> list[tuple]:
        """Сделки клетки: (бар входа, сторона, R, бар выхода, дней). Как
        donchian_tf_test.symbol_trades: на стороне одна сделка за раз."""
        n, ex = int(p["n"]), str(p["exit"])
        ok = self.passes(p)
        busy = {"long": -1, "short": -1}
        out = []
        for idx, (i0, side) in enumerate(self.signals(n)):
            if i0 <= busy[side] or (ok is not None and not ok[idx]):
                continue
            res = self.sim(n, ex, i0, side)
            if res is None:
                continue
            busy[side] = res[1]
            out.append((i0, side, res[0], res[1], res[2]))
        return out

    def control(self, p: dict, side: str, rnd: random.Random, lo_i: int, hi_i: int) -> tuple | None:
        """Случайный вход той же стороны на баре из [lo_i, hi_i) с теми же
        выходами (как контроль donchian_tf_test, но в своём фолде)."""
        lo_i = max(lo_i, ATR_N + 2)
        hi_i = min(hi_i, self.L - 2)
        if hi_i <= lo_i:
            return None
        k = rnd.randrange(lo_i, hi_i)
        res = self.sim(int(p["n"]), str(p["exit"]), k, side)
        return (k, res) if res else None

    def bar_range(self, t_from: int, t_to: int) -> tuple[int, int]:
        """Индексы баров с началом в [t_from, t_to)."""
        return bisect.bisect_left(self.ts, t_from), bisect.bisect_left(self.ts, t_to)


# ── отбор ───────────────────────────────────────────────────────────────────

def _midnight(ms: int) -> int:
    return int(ms) // DAY_MS * DAY_MS


class DayAgg:
    """Сделки клетки по дню выхода: число и сумма R. Индекс — первая полночь
    не раньше конца бара выхода, поэтому «закрыта до полуночи B» считается точно."""

    __slots__ = ("t0", "n", "s")

    def __init__(self, t0_ms: int, days: int):
        self.t0 = _midnight(t0_ms)
        self.n = array("l", [0]) * days
        self.s = array("d", [0.0]) * days

    def _idx(self, ms: int) -> int:
        d = -((self.t0 - int(ms)) // DAY_MS)            # ceil: первая полночь ≥ ms
        return min(max(d, 0), len(self.n) - 1)

    def add(self, exit_end_ms: int, r: float) -> None:
        d = self._idx(exit_end_ms)
        self.n[d] += 1
        self.s[d] += r

    def upto(self, b_ms: int | None) -> tuple[int, float]:
        """Сделки, закрытые не позже полуночи b_ms (None — все)."""
        last = len(self.n) - 1 if b_ms is None else min((_midnight(b_ms) - self.t0) // DAY_MS, len(self.n) - 1)
        if last < 0:
            return 0, 0.0
        return sum(self.n[:last + 1]), sum(self.s[:last + 1])


def select(aggs: dict[str, DayAgg], b_ms: int | None, min_trades: int = MIN_TRADES_SELECT) -> dict | None:
    """Клетка с наибольшим средним R по сделкам, закрытым до b_ms (None — по
    всем), среди клеток с ≥ min_trades сделками; поровну — по имени."""
    best = None
    for key in sorted(aggs):
        n, s = aggs[key].upto(b_ms)
        if n < min_trades:
            continue
        avg = s / n
        if best is None or avg > best["avg_r"]:
            best = {"key": key, "n": n, "avg_r": avg}
    if best:
        best["avg_r"] = round(best["avg_r"], 4)
    return best


def top(aggs: dict[str, DayAgg], k: int = TOP_N, min_trades: int = MIN_TRADES_SELECT) -> list[dict]:
    rows = []
    for key in sorted(aggs):
        n, s = aggs[key].upto(None)
        if n >= min_trades:
            rows.append({"cell": key, "n": n, "avg_r": round(s / n, 4)})
    rows.sort(key=lambda r: (-r["avg_r"], r["cell"]))
    return rows[:k]


def fold_bounds(first_ts: int, now_ms: int, folds: int = FOLDS) -> list[int]:
    """Границы фолдов по календарю (полночи): [B0, B1, …, B_folds]."""
    b0 = _midnight(first_ts)
    end = _midnight(now_ms) + DAY_MS
    step = max(1, (end - b0) // DAY_MS // folds)
    return [b0 + f * step * DAY_MS for f in range(folds)] + [end]


def _date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


def _trade(sym: str, side: str, kind: str, ts: int, r: float, held: float) -> dict:
    return {"sym": sym, "side": side, "exit": "channel", "kind": kind, "ts": int(ts), "r": float(r), "held_days": held}


def oos_trades(D: SymbolData, tf: str, plan: dict[int, str | None], bounds: list[int]) -> dict[str, list[dict]]:
    """Сделки вне выборки по символу: для фолда f — клетка, выбранная до него,
    её соседи по каналу входа; к каждой сделке правила — контроль в том же фолде."""
    out: dict[str, list[dict]] = {}
    for f, key in sorted(plan.items()):
        p = E.parse_params(key) if key else None
        if p is None:
            continue
        t_from, t_to = bounds[f], (bounds[f + 1] if f + 1 < len(bounds) - 1 else 2 ** 62)
        lo_i, hi_i = D.bar_range(t_from, t_to)
        roles = [("sel", p)] + [(f"n_alt{j + 1}", q) for j, q in enumerate(neighbors_of(p))]
        for role, q in roles:
            rows = out.setdefault(role, [])
            rnd = random.Random(f"{D.sym}:wfo:{tf}:{E.params_key(q)}:{f}")
            for i0, side, r, _xj, held in D.trades(q):
                if not (lo_i <= i0 < hi_i):
                    continue
                rows.append({**_trade(D.sym, side, "rule", D.ts[i0], r, held), "fold": f})
                ctrl = D.control(q, side, rnd, lo_i, hi_i)
                if ctrl:
                    k, (r2, _x2, h2) = ctrl
                    rows.append({**_trade(D.sym, side, "control", D.ts[k], r2, h2), "fold": f})
    return out


def ref_trades(D: SymbolData, tf: str, key: str) -> dict[str, list[dict]]:
    """Фиксированная клетка по всей истории: сделки, контроль, соседи."""
    p = E.parse_params(key)
    out: dict[str, list[dict]] = {}
    for role, q in [("main", p)] + [(f"n{q['n']}", q) for q in neighbors_of(p)]:
        rows = out.setdefault(role, [])
        rnd = random.Random(f"{D.sym}:wfo-ref:{tf}:{E.params_key(q)}")
        for i0, side, r, _xj, held in D.trades(q):
            rows.append(_trade(D.sym, side, "rule", D.ts[i0], r, held))
            ctrl = D.control(q, side, rnd, 0, D.L)
            if ctrl:
                k, (r2, _x2, h2) = ctrl
                rows.append(_trade(D.sym, side, "control", D.ts[k], r2, h2))
    return out


def _neighbors_block(rows_by_role: dict) -> dict:
    nb = {}
    for role, rows in rows_by_role.items():
        s = H.summarize(tt._rows(rows), detail=False)
        nb[role] = {k: {"rule": v["rule"].get("avg_r"), "control": v["control"].get("avg_r"),
                        "n": v["rule"].get("n")} for k, v in s.items()}
    return nb


def _avg(v: list[float]) -> float | None:
    return round(sum(v) / len(v), 4) if v else None


def evaluate(data: dict[str, list], *, tf: str, cost_fn, groups: dict[str, list[str]],
             now_ms: int | None = None) -> dict:
    """Чистая функция (для тестов и прогона): подбор и проверка на готовых свечах."""
    now_ms = int(now_ms or time.time() * 1000)

    def load(sym):
        return data.get(sym) or []

    return _run(tf, groups, load, cost_fn, now_ms)


def _run(tf: str, groups: dict[str, list[str]], load, cost_fn, now_ms: int, progress=None,
         forget=None, load_wide=None) -> dict:
    """Два прохода по символам. load_wide — загрузка с запасом в начале окна
    для прохода 2: окно «последние N дней» за время прохода 1 сдвигается, а
    свечи прохода 2 должны совпасть со свечами прохода 1."""
    tf_ms = E.TF_MS[tf]
    load_wide = load_wide or load
    t0 = now_ms - int(DAYS[tf] * DAY_MS) - 2 * DAY_MS
    ndays = int(DAYS[tf]) + 20
    keys = [E.params_key(p) for p in combos()]
    aggs = {g: {k: DayAgg(t0, ndays) for k in keys} for g in groups}
    first_ts: dict = {g: {} for g in groups}
    last_ts: dict = {}
    n_bars: dict = {}
    spans: dict = {g: {} for g in groups}
    errors: dict = {}
    syms = [(g, s) for g, ss in groups.items() for s in ss]
    # проход 1: все клетки, в память — число и сумма R по дню выхода
    for idx, (group, sym) in enumerate(syms):
        if progress:
            progress(f"подбор {idx}/{len(syms)} {sym}")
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
        D = SymbolData(sym, cs, tf, float(cost_fn(sym)))
        first_ts[group][sym], last_ts[sym], n_bars[sym] = D.ts[0], D.ts[-1], D.L
        spans[group][sym] = H._span(cs)
        ag = aggs[group]
        for p in combos():
            a = ag[E.params_key(p)]
            for _i0, _side, r, xj, _held in D.trades(p):
                a.add(D.ts[xj] + tf_ms, r)
        del D
        if forget:
            forget(sym)
    # отбор: для фолда f — по сделкам, закрытым до его начала
    plans: dict = {}
    for group in groups:
        if not first_ts[group]:
            continue
        bounds = fold_bounds(min(first_ts[group].values()), now_ms)
        per = {f: select(aggs[group], bounds[f]) for f in range(1, FOLDS)}
        plans[group] = {"bounds": bounds, "per": per, "now": select(aggs[group], None),
                        "top": top(aggs[group])}
    # проход 2: сделки вне выборки, контроль, соседи, опорные клетки
    oos: dict = {g: {} for g in plans}
    refs: dict = {g: {name: {} for name in REFS} for g in plans}
    for idx, (group, sym) in enumerate(syms):
        if group not in plans or sym not in last_ts:
            continue
        if progress:
            progress(f"проверка {idx}/{len(syms)} {sym}")
        try:
            cs = [b for b in load_wide(sym) if first_ts[group][sym] <= int(b[0]) <= last_ts[sym]]
        except Exception as exc:  # noqa: BLE001
            errors[sym] = str(exc)[:200]
            continue
        if len(cs) != n_bars[sym]:
            errors[f"pass2:{sym}"] = f"свечей {len(cs)} вместо {n_bars[sym]} (история изменилась между проходами)"
        if len(cs) < 150:
            continue
        D = SymbolData(sym, cs, tf, float(cost_fn(sym)))
        plan = {f: (sel or {}).get("key") for f, sel in plans[group]["per"].items()}
        for role, rows in oos_trades(D, tf, plan, plans[group]["bounds"]).items():
            oos[group].setdefault(role, tt._Acc()).add(rows)
            if role == "sel":
                fold_stats = oos[group].setdefault("_folds", {})
                for t in rows:
                    fs = fold_stats.setdefault(t["fold"], {"rule": [], "control": []})
                    fs[t["kind"]].append(t["r"])
        for name, key in REFS.items():
            for role, rows in ref_trades(D, tf, key).items():
                refs[group][name].setdefault(role, tt._Acc()).add(rows)
        del D
        if forget:
            forget(sym)
    # итог по группам
    out: dict = {}
    for group, pl in plans.items():
        bounds = pl["bounds"]
        oos_syms = {s: v for s, v in spans[group].items() if last_ts.get(s, 0) >= bounds[1]}
        acc = oos[group]
        res = {"system": "donchian-wfo", "tf": tf, "primary": "selected",
               "groups": H.summarize(tt._rows(acc.get("sel"))),
               "neighbors": _neighbors_block({r: acc[r] for r in acc if r.startswith("n_alt")}),
               "data_span": oos_syms}
        v = U.verdict(res)
        both = res["groups"].get("both.channel") or {}
        folds_stat = acc.get("_folds") or {}
        per_fold = []
        for f in range(1, FOLDS):
            sel = pl["per"].get(f)
            fs = folds_stat.get(f) or {"rule": [], "control": []}
            per_fold.append({"fold": f + 1, "from": _date(bounds[f]),
                             "to": _date(bounds[f + 1]) if f + 1 < len(bounds) else None,
                             "selected": (sel or {}).get("key"),
                             "in_sample": {"n": (sel or {}).get("n"), "avg_r": (sel or {}).get("avg_r")},
                             "oos": {"n": len(fs["rule"]), "avg_r": _avg(fs["rule"]),
                                     "control_avg_r": _avg(fs["control"])}})
        ref_out = {}
        for name, key in REFS.items():
            racc = refs[group][name]
            rres = {"system": "donchian-wfo-ref", "tf": tf, "primary": key,
                    "groups": H.summarize(tt._rows(racc.get("main"))),
                    "neighbors": _neighbors_block({r: racc[r] for r in racc if r != "main"}),
                    "data_span": spans[group]}
            rb = rres["groups"].get("both.channel") or {}
            ref_out[name] = {"cell": key, "verdict": U.verdict(rres),
                             "n": (rb.get("rule") or {}).get("n"), "rule_r": (rb.get("rule") or {}).get("avg_r"),
                             "control_r": (rb.get("control") or {}).get("avg_r"),
                             "summary": tt._brief(rres)}
        now = pl["now"] or {}
        out[group] = {
            "verdict": v.get("verdict"), "checks": v.get("checks"), "note": v.get("note"),
            "oos": {"n": (both.get("rule") or {}).get("n"), "rule_r": (both.get("rule") or {}).get("avg_r"),
                    "control_r": (both.get("control") or {}).get("avg_r")},
            "summary": tt._brief(res),
            "selected": now.get("key"),
            "selected_in_sample": {"n": now.get("n"), "avg_r": now.get("avg_r")} if now else None,
            "per_fold": per_fold, "top": pl["top"], "refs": ref_out,
            "folds": [_date(b) for b in bounds], "symbols": sorted(oos_syms),
        }
    return {"tf": tf, "groups": out, "errors": errors,
            "grid": E.WFO_GRID_ID, "min_trades_select": MIN_TRADES_SELECT}


def table(res: dict) -> list[dict]:
    """Строки сводной таблицы по группам."""
    rows = []
    for group, g in (res.get("groups") or {}).items():
        oos = g.get("oos") or {}
        checks = g.get("checks") or {}
        rows.append({
            "group": group, "verdict": g.get("verdict"), "selected_now": g.get("selected"),
            "selected_in_sample_r": (g.get("selected_in_sample") or {}).get("avg_r"),
            "oos_n": oos.get("n"), "oos_rule_r": oos.get("rule_r"), "oos_control_r": oos.get("control_r"),
            "rule_halves": checks.get("rule_halves"), "edge_halves": checks.get("rule_minus_control_halves"),
            "symbols_positive": checks.get("symbols_positive"),
            "per_fold": " → ".join(str(f.get("selected") or "—") for f in g.get("per_fold") or []),
            **{f"ref_{name}": ((g.get("refs") or {}).get(name) or {}).get("verdict", {}).get("verdict")
               for name in REFS},
        })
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
        groups = tt._groups()
        margin = max(1.0, 2 * E.TF_MS[tf] / DAY_MS)
        res = _run(tf, groups, lambda s: tt._load(s, tf, DAYS[tf]),
                   lambda s: float(tp_reachability.round_trip_cost_pct(s)),
                   int(time.time() * 1000), progress=progress,
                   forget=lambda s: candle_store.forget(s, tf),
                   load_wide=lambda s: tt._load(s, tf, DAYS[tf] + margin))
        book = E.get_book(tf)
        for group, g in res["groups"].items():
            try:
                book.record_wfo(group, g)
                book.record_validation(group, "wfo", {"verdict": g.get("verdict"), "checks": g.get("checks")},
                                       symbols=g.get("symbols"))
            except Exception as exc:  # noqa: BLE001
                res["errors"][f"record:{group}"] = str(exc)[:200]
        res.update({"table": table(res), "applied": book.wfo_applied(),
                    "params_now": {g: (E.params_key(book.params_for(g)) if book.params_for(g) else None)
                                   for g in ("base", "ext")},
                    "days": DAYS[tf], "finished_at": time.time()})
        with _LOCK:
            _RESULTS[tf] = res
            _STATE.update({"status": "done", "tf": None, "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "tf": None, "error": f"{tf}: {str(exc)[:500]}"})


def _stored(tf: str) -> dict | None:
    try:
        book = E.get_book(tf)
    except Exception:  # noqa: BLE001
        return None
    if not book.wfo:
        return None
    res = {"tf": tf, "groups": book.wfo, "stored": True, "applied": book.wfo_applied(),
           "params_now": {g: (E.params_key(book.params_for(g)) if book.params_for(g) else None)
                          for g in ("base", "ext")},
           "note": "итог подбора из книги; refresh=true — пересчитать"}
    res["table"] = table(res)
    return res


def _compact(res: dict) -> dict:
    keep = ("status", "tf", "table", "errors", "finished_at", "stored", "note", "progress", "elapsed_sec",
            "running_tf", "error", "applied", "params_now", "grid")
    out = {k: res[k] for k in keep if k in res}
    if res.get("groups"):
        out["per_fold"] = {g: v.get("per_fold") for g, v in res["groups"].items()}
    return out


def start_or_get(tf: str, refresh: bool = False, compact: bool = False) -> dict:
    res = _start_or_get(tf, refresh)
    return _compact(res) if compact else res


def _start_or_get(tf: str, refresh: bool = False) -> dict:
    if tf not in E.TF_MS:
        return {"status": "error", "error": f"таймфрейм {tf!r}: один из {list(E.TIMEFRAMES)}"}
    with tt._LOCK:
        tt_busy = tt._STATE.get("status") == "running"
        tt_tf = tt._STATE.get("tf")
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            if st.get("tf") == tf:
                return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                        "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
            return {"status": "busy", "running_tf": st.get("tf"), "progress": st.get("progress"),
                    "note": "одновременно идёт один подбор — повтори после него"}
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
        if tt_busy:
            return {"status": "busy", "running_tf": tt_tf, "running": "donchian-tf-test",
                    "note": "идёт проверка donchian-tf-test — подбор запустится после неё (повтори запрос)"}
        _STATE.clear()
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(tf,), daemon=True).start()
    # счёт — минуты; почти всё время — загрузка свечей (после деплоя кеш пуст,
    # после donchian-tf-test того же ТФ — уже на диске)
    hint = {"1w": "~2–5 минут", "1d": "~3–6 минут", "4h": "~15–30 минут", "1h": "~30–60 минут",
            "15m": "~45–75 минут", "5m": "~60–120 минут"}[tf]
    return {"status": "computing", "tf": tf, "progress": "0",
            "note": f"подбор {tf}: 144 клетки × {sum(len(v) for v in tt._groups().values())} символов, "
                    f"два прохода — до {hint} со скачиванием свечей, минуты — если свечи уже в кеше; "
                    f"опрашивай без refresh"}
