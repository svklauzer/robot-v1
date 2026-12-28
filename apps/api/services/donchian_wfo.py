"""Подбор настроек Дончиана под таймфрейм — walk-forward (#donchian-wfo-2026-12-16).

Запрос владельца 16.12 после видео про оптимизацию канала Дончиана во
Freqtrade: «оптимизировать настройки под каждый из используемых таймфреймов
от 5m до 1w». Вечером 16.12 — черновики владельца: ступенчатый трейлинг с
безубытком и активацией вместо трейлинга с первого бара, раздельный подбор
лонга и шорта, пороги вердикта по таймфрейму (donchian_universe.TF_THRESHOLDS).

Подобранные числа сами по себе ничего не доказывают: из 144 клеток на прошлом
лучше всех будет какая-нибудь всегда. Поэтому подбор устроен так, что его
результат проверяется на сделках, которых он не видел.

Задано ДО замера:
  — сетка (donchian_engine.WFO_GRID, 144 клетки на сторону): канал входа
    10/20/55; выход — канал 5/10/20 со стопом 2 ATR или ступенчатый трейлинг
    at10_15_15_08 / at10_20_20_10 / at15_25_25_12 (стоп 2 ATR, безубыток с
    запасом на издержки на +be R, трейлинг k ATR входа с +act R, сужение до
    tight с +3R, обратный пробой канала — разворот); фильтры на баре сигнала:
    EMA 50/200 по направлению, ADX(14) ≥ 20, Choppiness(14) < 40 — вкл/выкл.
    Механика сделки — donchian_tf_test.simulate_x (тест сверяет сделку в
    сделку): вход по открытию после закрытия за каналом, издержки круга,
    funding лонгу, на стороне одна сделка за раз;
  — стороны раздельно: у лонга и у шорта своя клетка, свой отбор, свой
    вердикт; книга торгует сторону её настройками;
  — история — donchian_tf_test.DAYS; от первой свечи группы до сейчас — 4
    равных фолда по календарю;
  — настройки стороны для фолда f (2-го, 3-го, 4-го) выбираются только по её
    сделкам, закрытым до начала фолда: наибольший средний R после издержек
    среди клеток с ≥ MIN_TRADES_SIDE сделками в группе; поровну — по имени;
  — проверка — только сделки фолдов 2–4 по настройкам, выбранным до них.
    Контроль — CONTROLS_PER_TRADE случайных входов той же стороны в том же
    фолде с теми же выходами на каждую сделку (16.12: один вход на сделку дал
    на D1 разброс среднего контроля ±0.2R — порядка порога; правило 07.12 в
    двух жеребьёвках получило accept и reject). Соседи — выбранная клетка с
    двумя другими каналами входа. Вердикт — donchian_universe.verdict с
    порогами таймфрейма;
  — группы base и ext — отдельно.

Вердикт отвечает «выбирает ли процедура настройки, которые работают дальше».
Выбор по всей истории (им торгует книга) — та же процедура на всех сделках
стороны; его средний R — в выборке и перевесом не является.

Опорные клетки REFS — фиксированные, вся история, тот же контроль (K входов
на сделку, по всей истории), вердикт по обеим сторонам и по каждой.

Итог пишется в книгу таймфрейма (DonchianBook.record_wfo, ячейки проверки
wfo_long / wfo_short). Книга торгует выбором, если таймфрейм в
DONCHIAN_WFO_APPLY: на бумаге — сразу, выше бумаги — только при accept
стороны (DonchianBook.params_for).

Прогон в фоне: проход 1 — все клетки по каждому символу, в память — число и
сумма R по дню выхода на сторону; проход 2 — свечи заново (с диска) и сделки
выбранных клеток вне выборки, контроль, соседи, опорные клетки.
"""
from __future__ import annotations

import bisect
import itertools
import random
import statistics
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
SIDES = E.WFO_SIDES
FOLDS = E.WFO_FOLDS
MIN_TRADES_SIDE = 30
TOP_N = 10
ATR_N = tt.ATR_N
DAYS = tt.DAYS
DAY_MS = E.DAY_MS
REFS = {"rule_0712": "n20.channel.ema0.adx0.chop0", "video": "n20.trail3.ema50.adx20.chop40"}
# случайных входов контроля на сделку правила: на D1/W1 сделок мало, а R с
# «толстыми хвостами» — нужно много; на внутридневных сделок в десятки раз больше
CONTROLS_PER_TRADE = {"1w": 40, "1d": 40, "4h": 10, "1h": 5, "15m": 3, "5m": 2}


def combos() -> list[dict]:
    """Все клетки сетки в постоянном порядке."""
    return [{"n": n, "exit": ex, "ema": em, "adx": ax, "chop": ch}
            for n, ex, em, ax, ch in itertools.product(GRID["n"], GRID["exit"], GRID["ema"],
                                                       GRID["adx"], GRID["chop"])]


def neighbors_of(p: dict) -> list[dict]:
    """Те же настройки с двумя другими каналами входа сетки."""
    return [{**p, "n": n} for n in GRID["n"] if n != int(p["n"])]


def parse_late_tighten(exit_kind) -> dict | None:
    """(#donchian-late-tighten-2026-12-28) Выходы только для пробы: выход по
    каналу, а когда лучший ход сделки дошёл до trigger_r — выход теснее.
      cxTT_MM — канал выхода сжимается до MM баров (не шире своего):
                cx30_08 — с +3.0R канал 8;
      caTT_KK — к каналу добавляется трейлинг KK/10 ATR входа от экстремума:
                ca30_10 — с +3.0R стоп 1.0 ATR.
    TT — порог в R ×10. Книги такие выходы не торгуют: donchian_engine.
    parse_params, exit_for и live_exit_ok их не принимают."""
    k = str(exit_kind or "")
    if k[:2] not in ("cx", "ca"):
        return None
    parts = k[2:].split("_")
    if len(parts) != 2 or not all(x.isdigit() for x in parts):
        return None
    trig, val = int(parts[0]) / 10.0, int(parts[1])
    if trig <= 0 or val <= 0:
        return None
    if k.startswith("cx"):
        return {"trigger_r": trig, "exit_n": val}
    return {"trigger_r": trig, "trail_k": val / 10.0}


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

    def __init__(self, sym: str, cs: list, tf: str, cost: float, keep_diag: bool = False):
        from services.indicators import atr

        self.sym, self.tf, self.cs, self.cost = sym, tf, cs, float(cost)
        # (#donchian-probe-2026-12-17) разбор сделок (причина выхода, издержки,
        # лучший ход) — только для пробы: подбору память под него не нужна
        self.keep_diag = bool(keep_diag)
        self._diag: dict = {}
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
            from services.indicators import ema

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
            if self.keep_diag:
                d: dict = {}
                self._sim[key] = self._simulate(n, exit_kind, i0, side, d)
                if d:
                    self._diag[key] = d
            else:
                self._sim[key] = self._simulate(n, exit_kind, i0, side)
        return self._sim[key]

    def diag(self, n: int, exit_kind: str, i0: int, side: str) -> dict | None:
        """Разбор сделки (при keep_diag): причина выхода — stop (исходный стоп),
        be (стоп в безубытке), trail (трейлинг), reverse (обратный пробой
        канала входа), channel (канал выхода), tight (сжатый канал выхода у
        пробы cx…), time (предел удержания); издержки круга и funding в R;
        лучший ход в R до бара выхода (бар выхода стопом не в счёт: порядок цен
        внутри бара неизвестен). (#donchian-late-tighten-2026-12-28) Лучший ход
        теперь и у выхода по каналу: он нужен, чтобы видеть, сколько сделка
        отдала от пика."""
        return self._diag.get((n, exit_kind, i0, side))

    def _simulate(self, n: int, exit_kind: str, i0: int, side: str, diag: dict | None = None) -> tuple | None:
        """(R, бар выхода, дней) входа по открытию бара i0 — механика
        donchian_tf_test.simulate_x для канала и трейлинга k ATR (тест сверяет
        сделку в сделку) и ступенчатый трейлинг книги (DonchianBook._step_atrail)
        по барам; на готовых массивах — прогон M5 это миллионы баров. diag —
        словарь для разбора сделки (см. diag)."""
        if i0 < 1 or i0 >= self.L:
            return None
        a = self.atr[i0 - 1]
        if not a:
            return None
        at = E.parse_atrail(exit_kind)
        k = E.trail_mult(exit_kind) if at is None else None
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
        rev = lvl = lvl2 = None
        m = m2 = 0
        lt = parse_late_tighten(exit_kind) if at is None and k is None else None
        if at is not None or k is not None:
            rev = self.reverse(n)[side]
        else:
            m = E.exit_n_of(n)
            lvl = self.lo(m) if is_long else self.hi(m)
            if lt is not None and "exit_n" in lt:
                m2 = min(m, int(lt["exit_n"]))
                lvl2 = self.lo(m2) if is_long else self.hi(m2)
        track = lt is not None or diag is not None        # лучший ход у канала — для пробы и сжатия
        tight = False
        pend = None
        be_r = at["be_r"] if at else 0.0
        be_done = False
        exit_px = None
        exit_j = -1
        pending = False
        why = "stop"                                      # чем стоит стоп: исходный / безубыток / трейлинг
        reason = None
        for j in range(i0, end):
            if pending:                                   # выход по сигналу прошлого бара — на открытии
                exit_px, exit_j = o[j], j
                reason = pend or ("reverse" if rev is not None else "channel")
                break
            if is_long:
                if l[j] <= stop:
                    exit_px, exit_j = (o[j] if o[j] < stop else stop), j
                    reason = why
                    break
            elif h[j] >= stop:
                exit_px, exit_j = (o[j] if o[j] > stop else stop), j
                reason = why
                break
            if at is not None:
                if is_long:
                    if h[j] > extreme:
                        extreme = h[j]
                elif l[j] < extreme:
                    extreme = l[j]
                max_r = (extreme - entry) * sign / stop_dist
                if be_r > 0 and not be_done and max_r >= be_r:
                    be = entry + sign * entry * self.cost / 100.0
                    if (be > stop) if is_long else (be < stop):
                        stop = be
                        why = "be"
                    be_done = True
                if max_r >= at["act_r"]:
                    kk = at["tight_k"] if max_r >= at["tight_r"] else at["k"]
                    tr = extreme - sign * kk * a
                    if (tr > stop) if is_long else (tr < stop):
                        stop = tr
                        why = "trail"
                if j in rev:
                    pending = True
            elif rev is not None:
                if is_long:
                    if h[j] > extreme:
                        extreme = h[j]
                elif l[j] < extreme:
                    extreme = l[j]
                trail = extreme - sign * k * a
                if (trail > stop) if is_long else (trail < stop):
                    stop = trail
                    why = "trail"
                if j in rev:
                    pending = True
            else:
                if track:
                    if is_long:
                        if h[j] > extreme:
                            extreme = h[j]
                    elif l[j] < extreme:
                        extreme = l[j]
                if lt is not None:
                    if not tight and (extreme - entry) * sign / stop_dist >= lt["trigger_r"]:
                        tight = True
                    if tight and "trail_k" in lt:
                        tr = extreme - sign * lt["trail_k"] * a
                        if (tr > stop) if is_long else (tr < stop):
                            stop = tr
                            why = "trail"
                if tight and lvl2 is not None:
                    if j >= m2 and ((c[j] < lvl2[j]) if is_long else (c[j] > lvl2[j])):
                        pending, pend = True, "tight"
                elif j >= m and ((c[j] < lvl[j]) if is_long else (c[j] > lvl[j])):
                    pending = True
        if exit_px is None:
            exit_j = end - 1
            if exit_j < i0 + 1:
                return None
            exit_px = c[exit_j]
            reason = "time"
        move = (exit_px - entry) * sign / entry * 100
        funding = H.FUNDING_PER_DAY_PCT * (exit_j - i0 + 1) * self.bar_days if is_long else 0.0
        if diag is not None:
            diag.update({"reason": reason, "cost_r": self.cost / risk_pct, "funding_r": funding / risk_pct,
                         "mfe_r": (extreme - entry) * sign / stop_dist,
                         "risk_pct": risk_pct, "entry": entry})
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

    def controls(self, p: dict, side: str, rnd: random.Random, lo_i: int, hi_i: int, k: int = 1) -> list:
        """k случайных входов той же стороны на барах из [lo_i, hi_i) с теми же
        выходами: [(бар, (R, бар выхода, дней)), …]."""
        lo_i = max(lo_i, ATR_N + 2)
        hi_i = min(hi_i, self.L - 2)
        if hi_i <= lo_i:
            return []
        n, ex = int(p["n"]), str(p["exit"])
        out = []
        for _ in range(max(1, int(k))):
            b = rnd.randrange(lo_i, hi_i)
            res = self.sim(n, ex, b, side)
            if res:
                out.append((b, res))
        return out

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


def select(aggs: dict[str, DayAgg], b_ms: int | None, min_trades: int = MIN_TRADES_SIDE) -> dict | None:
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


def top(aggs: dict[str, DayAgg], k: int = TOP_N, min_trades: int = MIN_TRADES_SIDE) -> list[dict]:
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


def _year(ms: int) -> int:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).year


def _trade(sym: str, side: str, kind: str, ts: int, r: float, held: float) -> dict:
    return {"sym": sym, "side": side, "exit": "channel", "kind": kind, "ts": int(ts), "r": float(r),
            "held_days": held, "year": _year(ts)}


# ── контроль: много случайных входов на сделку, компактно ──────────────────

class Ctrl:
    """Случайные входы контроля (CONTROLS_PER_TRADE на сделку): массивы, а не
    словари — на внутридневных ТФ их сотни тысяч."""

    __slots__ = ("ts", "r", "side", "held")

    def __init__(self):
        self.ts = array("q")
        self.r = array("d")
        self.side = bytearray()
        self.held = array("d")

    def add(self, ts: int, r: float, side: str, held: float) -> None:
        self.ts.append(int(ts))
        self.r.append(float(r))
        self.side.append(1 if side == "long" else 0)
        self.held.append(float(held))

    def __len__(self) -> int:
        return len(self.r)

    def subset(self, side: str) -> "Ctrl":
        flag = 1 if side == "long" else 0
        out = Ctrl()
        for i in range(len(self.r)):
            if self.side[i] == flag:
                out.ts.append(self.ts[i])
                out.r.append(self.r[i])
                out.side.append(flag)
                out.held.append(self.held[i])
        return out


def _vstats(vals: list[float], helds: list[float]) -> dict:
    """htf_trend_test._stats по спискам чисел."""
    if not vals:
        return {"n": 0}
    n = len(vals)
    tot = sum(vals)
    srt = sorted(vals)
    return {"n": n, "avg_r": round(tot / n, 3), "median_r": round(statistics.median(srt), 3),
            "win_share": round(sum(1 for x in vals if x > 0) / n, 3),
            "best_10pct_share_of_total": round(sum(srt[-max(1, n // 10):]) / tot, 2) if tot > 0 else None,
            "avg_hold_days": round(sum(helds) / n, 1)}


def summarize_rc(rule: list[dict], ctrl: Ctrl) -> dict:
    """Как htf_trend_test.summarize (ключи *.channel — их читают вердикт и
    _brief), но контроль — массивы Ctrl. При одном входе на сделку совпадает с
    summarize сделка в сделку (тест)."""
    out = {}
    for side in ("long", "short", "both"):
        rows = [t for t in rule if side == "both" or t["side"] == side]
        flag = None if side == "both" else (1 if side == "long" else 0)
        idx = range(len(ctrl)) if flag is None else [i for i in range(len(ctrl)) if ctrl.side[i] == flag]
        cv = [ctrl.r[i] for i in idx]
        ch = [ctrl.held[i] for i in idx]
        ct = [ctrl.ts[i] for i in idx]
        g = {"rule": H._stats(rows), "control": _vstats(cv, ch)}
        if rows:
            tss = sorted(t["ts"] for t in rows)
            cut = tss[len(tss) // 2]
            g["halves"] = [H._stats([t for t in rows if t["ts"] < cut]), H._stats([t for t in rows if t["ts"] >= cut])]
            lo = [i for i, t in enumerate(ct) if t < cut]
            hi = [i for i, t in enumerate(ct) if t >= cut]
            chv = [_vstats([cv[i] for i in lo], [ch[i] for i in lo]), _vstats([cv[i] for i in hi], [ch[i] for i in hi])]
            g["control_halves"] = chv
            g["rule_minus_control_halves"] = [
                round(a["avg_r"] - b["avg_r"], 3) if a.get("avg_r") is not None and b.get("avg_r") is not None
                else None for a, b in zip(g["halves"], chv)]
            years: dict = {}
            for v, t in zip(cv, ct):
                years.setdefault(_year(t), []).append(v)
            g["control_by_year"] = {y: H._avg(vs) for y, vs in sorted(years.items())}
            g["by_year"] = {y: H._avg([t["r"] for t in rows if t["year"] == y]) for y in sorted({t["year"] for t in rows})}
            by_sym = {s: H._avg([t["r"] for t in rows if t["sym"] == s]) for s in sorted({t["sym"] for t in rows})}
            g["by_symbol"] = by_sym
            g["symbols_positive"] = f"{sum(1 for x in by_sym.values() if (x or 0) > 0)}/{len(by_sym)}"
            g["curve"] = H._curve(rows)
        out[f"{side}.channel"] = g
    return out


def neighbor_block(rule: list[dict], ctrl: Ctrl) -> dict:
    s = summarize_rc(rule, ctrl)
    return {k: {"rule": v["rule"].get("avg_r"), "control": v["control"].get("avg_r"), "n": v["rule"].get("n")}
            for k, v in s.items()}


# ── сделки вне выборки и опорные клетки ────────────────────────────────────

def _slot() -> dict:
    return {"rule": tt._Acc(), "ctrl": Ctrl(), "folds": {}}


def oos_side(D: SymbolData, tf: str, side: str, plan: dict[int, str | None], bounds: list[int], k: int,
             store: dict) -> None:
    """Вне выборки по стороне: для фолда f — клетка стороны, выбранная до него,
    и её соседи по каналу; к каждой сделке — k случайных входов той же стороны в
    том же фолде. store: роль → {"rule": _Acc, "ctrl": Ctrl, "folds": {f: суммы}}."""
    for f, key in sorted(plan.items()):
        p = E.parse_params(key) if key else None
        if p is None:
            continue
        t_from, t_to = bounds[f], (bounds[f + 1] if f + 1 < len(bounds) - 1 else 2 ** 62)
        lo_i, hi_i = D.bar_range(t_from, t_to)
        roles = [("sel", p)] + [(f"n_alt{j + 1}", q) for j, q in enumerate(neighbors_of(p))]
        for role, q in roles:
            st = store.setdefault(role, _slot())
            rnd = random.Random(f"{D.sym}:wfo:{tf}:{side}:{E.params_key(q)}:{f}")
            rows = []
            for i0, sd, r, _xj, held in D.trades(q):
                if sd != side or not (lo_i <= i0 < hi_i):
                    continue
                rows.append(_trade(D.sym, sd, "rule", D.ts[i0], r, held))
                fs = st["folds"].setdefault(f, {"n": 0, "sum": 0.0, "cn": 0, "csum": 0.0})
                fs["n"] += 1
                fs["sum"] += r
                for b, (r2, _x2, h2) in D.controls(q, sd, rnd, lo_i, hi_i, k):
                    st["ctrl"].add(D.ts[b], r2, sd, h2)
                    fs["cn"] += 1
                    fs["csum"] += r2
            st["rule"].add(rows)


def ref_into(D: SymbolData, tf: str, key: str, k: int, store: dict) -> None:
    """Фиксированная клетка по всей истории: сделки обеих сторон, k случайных
    входов на сделку по всей истории, соседи по каналу."""
    p = E.parse_params(key)
    for role, q in [("main", p)] + [(f"n{q['n']}", q) for q in neighbors_of(p)]:
        st = store.setdefault(role, _slot())
        rnd = random.Random(f"{D.sym}:wfo-ref:{tf}:{E.params_key(q)}")
        rows = []
        for i0, sd, r, _xj, held in D.trades(q):
            rows.append(_trade(D.sym, sd, "rule", D.ts[i0], r, held))
            for b, (r2, _x2, h2) in D.controls(q, sd, rnd, 0, D.L, k):
                st["ctrl"].add(D.ts[b], r2, sd, h2)
        st["rule"].add(rows)


def _avg(n: int, s: float) -> float | None:
    return round(s / n, 4) if n else None


def _side_result(tf: str, side: str, st: dict, oos_syms: dict) -> dict:
    sel = st.get("sel") or _slot()
    res = {"system": "donchian-wfo", "tf": tf, "side": side, "primary": "selected",
           "groups": summarize_rc(tt._rows(sel["rule"]), sel["ctrl"]),
           "neighbors": {r: neighbor_block(tt._rows(x["rule"]), x["ctrl"])
                         for r, x in sorted(st.items()) if r.startswith("n_alt")},
           "data_span": oos_syms}
    return res


def _ref_result(tf: str, key: str, racc: dict, spans: dict, which: str) -> dict:
    def part(slot):
        rows = tt._rows(slot["rule"])
        if which == "both":
            return rows, slot["ctrl"]
        return [t for t in rows if t["side"] == which], slot["ctrl"].subset(which)

    main = racc.get("main") or _slot()
    rows, ctrl = part(main)
    nbs = {}
    for role, slot in sorted(racc.items()):
        if role == "main":
            continue
        nrows, nctrl = part(slot)
        nbs[role] = neighbor_block(nrows, nctrl)
    return {"system": "donchian-wfo-ref", "tf": tf, "primary": key, "groups": summarize_rc(rows, ctrl),
            "neighbors": nbs, "data_span": spans}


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
    k_ctrl = int(CONTROLS_PER_TRADE.get(tf, 1))
    t0 = now_ms - int(DAYS[tf] * DAY_MS) - 2 * DAY_MS
    ndays = int(DAYS[tf]) + 20
    keys = [E.params_key(p) for p in combos()]
    aggs = {g: {sd: {k: DayAgg(t0, ndays) for k in keys} for sd in SIDES} for g in groups}
    first_ts: dict = {g: {} for g in groups}
    last_ts: dict = {}
    n_bars: dict = {}
    spans: dict = {g: {} for g in groups}
    errors: dict = {}
    syms = [(g, s) for g, ss in groups.items() for s in ss]
    # проход 1: все клетки, в память — число и сумма R по дню выхода, по сторонам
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
            key = E.params_key(p)
            a_l, a_s = ag["long"][key], ag["short"][key]
            for _i0, side, r, xj, _held in D.trades(p):
                (a_l if side == "long" else a_s).add(D.ts[xj] + tf_ms, r)
        del D
        if forget:
            forget(sym)
    # отбор по сторонам: для фолда f — по сделкам стороны, закрытым до его начала
    plans: dict = {}
    for group in groups:
        if not first_ts[group]:
            continue
        bounds = fold_bounds(min(first_ts[group].values()), now_ms)
        plans[group] = {
            "bounds": bounds,
            "per": {sd: {f: select(aggs[group][sd], bounds[f], MIN_TRADES_SIDE) for f in range(1, FOLDS)}
                    for sd in SIDES},
            "now": {sd: select(aggs[group][sd], None, MIN_TRADES_SIDE) for sd in SIDES},
            "top": {sd: top(aggs[group][sd], min_trades=MIN_TRADES_SIDE) for sd in SIDES},
        }
    del aggs
    # проход 2: сделки вне выборки, контроль, соседи, опорные клетки
    oos: dict = {g: {sd: {} for sd in SIDES} for g in plans}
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
        for sd in SIDES:
            plan = {f: (sel or {}).get("key") for f, sel in plans[group]["per"][sd].items()}
            oos_side(D, tf, sd, plan, plans[group]["bounds"], k_ctrl, oos[group][sd])
        for name, key in REFS.items():
            ref_into(D, tf, key, k_ctrl, refs[group][name])
        del D
        if forget:
            forget(sym)
    # итог по группам и сторонам
    out: dict = {}
    for group, pl in plans.items():
        bounds = pl["bounds"]
        oos_syms = {s: v for s, v in spans[group].items() if last_ts.get(s, 0) >= bounds[1]}
        sides_out = {}
        for sd in SIDES:
            st = oos[group][sd]
            res = _side_result(tf, sd, st, oos_syms)
            v = U.verdict(res)
            both = res["groups"].get("both.channel") or {}
            folds = (st.get("sel") or {}).get("folds") or {}
            per_fold = []
            for f in range(1, FOLDS):
                sel = pl["per"][sd].get(f)
                fs = folds.get(f) or {"n": 0, "sum": 0.0, "cn": 0, "csum": 0.0}
                per_fold.append({"fold": f + 1, "from": _date(bounds[f]),
                                 "to": _date(bounds[f + 1]) if f + 1 < len(bounds) else None,
                                 "selected": (sel or {}).get("key"),
                                 "in_sample": {"n": (sel or {}).get("n"), "avg_r": (sel or {}).get("avg_r")},
                                 "oos": {"n": fs["n"], "avg_r": _avg(fs["n"], fs["sum"]),
                                         "control_avg_r": _avg(fs["cn"], fs["csum"])}})
            now = pl["now"][sd] or {}
            sides_out[sd] = {
                "verdict": v.get("verdict"), "checks": v.get("checks"), "note": v.get("note"),
                "oos": {"n": (both.get("rule") or {}).get("n"), "rule_r": (both.get("rule") or {}).get("avg_r"),
                        "control_r": (both.get("control") or {}).get("avg_r")},
                "summary": tt._brief(res),
                "selected": now.get("key"),
                "selected_in_sample": {"n": now.get("n"), "avg_r": now.get("avg_r")} if now else None,
                "per_fold": per_fold, "top": pl["top"][sd],
            }
        ref_out = {}
        for name, key in REFS.items():
            ref_out[name] = {"cell": key}
            for which in ("both",) + SIDES:
                rres = _ref_result(tf, key, refs[group][name], spans[group], which)
                rb = rres["groups"].get("both.channel") or {}
                ref_out[name][which] = {"verdict": U.verdict(rres), "n": (rb.get("rule") or {}).get("n"),
                                        "rule_r": (rb.get("rule") or {}).get("avg_r"),
                                        "control_r": (rb.get("control") or {}).get("avg_r"),
                                        "summary": tt._brief(rres)}
        out[group] = {"sides": sides_out, "refs": ref_out, "folds": [_date(b) for b in bounds],
                      "symbols": sorted(oos_syms), "controls_per_trade": k_ctrl}
    return {"tf": tf, "groups": out, "errors": errors, "grid": E.WFO_GRID_ID,
            "min_trades_side": MIN_TRADES_SIDE, "controls_per_trade": k_ctrl, "thresholds": U.thresholds(tf)}


def table(res: dict) -> list[dict]:
    """Строки сводной таблицы: группа × сторона."""
    rows = []
    for group, g in (res.get("groups") or {}).items():
        for sd, x in ((g or {}).get("sides") or {}).items():
            x = x or {}
            oos = x.get("oos") or {}
            checks = x.get("checks") or {}
            refs = (g or {}).get("refs") or {}
            rows.append({
                "group": group, "side": sd, "verdict": x.get("verdict"), "selected_now": x.get("selected"),
                "selected_in_sample_r": (x.get("selected_in_sample") or {}).get("avg_r"),
                "oos_n": oos.get("n"), "oos_rule_r": oos.get("rule_r"), "oos_control_r": oos.get("control_r"),
                "rule_halves": checks.get("rule_halves"), "edge_halves": checks.get("rule_minus_control_halves"),
                "symbols_positive": checks.get("symbols_positive"),
                "per_fold": " → ".join(str(f.get("selected") or "—") for f in x.get("per_fold") or []),
                **{f"ref_{name}": (((refs.get(name) or {}).get(sd) or {}).get("verdict") or {}).get("verdict")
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


def _params_now(book) -> dict:
    return {g: {sd: (E.params_key(book.params_for(g, sd)) if book.params_for(g, sd) else None) for sd in SIDES}
            for g in ("base", "ext")}


def _worker(tf: str) -> None:
    from services import candle_store, trade_costs

    def progress(msg: str) -> None:
        with _LOCK:
            _STATE["progress"] = msg

    try:
        groups = tt._groups()
        margin = max(1.0, 2 * E.TF_MS[tf] / DAY_MS)
        res = _run(tf, groups, lambda s: tt._load(s, tf, DAYS[tf]),
                   lambda s: float(trade_costs.round_trip_cost_pct(s)),
                   int(time.time() * 1000), progress=progress,
                   forget=lambda s: candle_store.forget(s, tf),
                   load_wide=lambda s: tt._load(s, tf, DAYS[tf] + margin))
        book = E.get_book(tf)
        for group, g in res["groups"].items():
            try:
                book.record_wfo(group, g)
                for sd, x in (g.get("sides") or {}).items():
                    book.record_validation(group, f"wfo_{sd}", {"verdict": x.get("verdict"), "checks": x.get("checks")},
                                           symbols=g.get("symbols"))
            except Exception as exc:  # noqa: BLE001
                res["errors"][f"record:{group}"] = str(exc)[:200]
        res.update({"table": table(res), "applied": book.wfo_applied(), "params_now": _params_now(book),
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
           "params_now": _params_now(book), "note": "итог подбора из книги; refresh=true — пересчитать"}
    res["table"] = table(res)
    return res


def _compact(res: dict) -> dict:
    keep = ("status", "tf", "table", "errors", "finished_at", "stored", "note", "progress", "elapsed_sec",
            "running_tf", "running", "error", "applied", "params_now", "grid", "controls_per_trade", "thresholds")
    out = {k: res[k] for k in keep if k in res}
    if res.get("groups"):
        out["per_fold"] = {g: {sd: (x or {}).get("per_fold") for sd, x in ((v or {}).get("sides") or {}).items()}
                           for g, v in res["groups"].items()}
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
    from services import donchian_probe as P
    from services import donchian_risk_sim as RS

    probe_busy = P.running()
    risk_busy = RS.running()
    with _LOCK:
        st = dict(_STATE)
        running_now = st.get("status") == "running"
        if running_now and st.get("tf") == tf:
            return {"status": "computing", "tf": tf, "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        if st.get("status") == "error" and not refresh and str(st.get("error") or "").startswith(f"{tf}:"):
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        if not refresh:
            # готовый итог отдаём и пока считается другой таймфрейм
            res = _RESULTS.get(tf)
            if res:
                return {"status": "done", **res}
            stored = _stored(tf)
            if stored:
                return {"status": "done", **stored}
        if running_now:
            return {"status": "busy", "running_tf": st.get("tf"), "progress": st.get("progress"),
                    "note": "одновременно идёт один подбор — повтори после него"}
        if tt_busy:
            return {"status": "busy", "running_tf": tt_tf, "running": "donchian-tf-test",
                    "note": "идёт проверка donchian-tf-test — подбор запустится после неё (повтори запрос)"}
        if probe_busy:
            return {"status": "busy", "running": "donchian-probe",
                    "note": "идёт проба donchian-probe — подбор запустится после неё (повтори запрос)"}
        if risk_busy:
            return {"status": "busy", "running": "donchian-risk-sim",
                    "note": "идёт расчёт риска donchian-risk-sim — подбор запустится после него (повтори запрос)"}
        _STATE.clear()
        _STATE.update({"status": "running", "tf": tf, "started_at": time.time(), "progress": "0"})
    threading.Thread(target=_worker, args=(tf,), daemon=True).start()
    # счёт — минуты; почти всё время — загрузка свечей (после деплоя кеш пуст)
    hint = {"1w": "~2–5 минут", "1d": "~3–6 минут", "4h": "~15–30 минут", "1h": "~30–60 минут",
            "15m": "~45–75 минут", "5m": "~60–120 минут"}[tf]
    return {"status": "computing", "tf": tf, "progress": "0",
            "note": f"подбор {tf}: 144 клетки × 2 стороны × {sum(len(v) for v in tt._groups().values())} символов, "
                    f"два прохода — до {hint} со скачиванием свечей, минуты — если свечи уже в кеше; "
                    f"опрашивай без refresh"}
