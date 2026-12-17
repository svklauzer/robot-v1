"""Сетка v2 — фьючерсная сетка по образцу OKX (#grid-v2-2026-12-05).

Модель — ячейки. Диапазон [lower, upper] делится на N ячеек уровнями
(арифметически или геометрически). Каждая ячейка [a, b] несёт одинаковое
количество контракта q и работает сама по себе:

  • лонг-ячейка: свободна → покупка лимитом на a; держит → продажа на b;
  • шорт-ячейка: свободна → продажа лимитом на b; держит → покупка на a.

Каждый полный круг приносит q·(b − a) минус две maker-комиссии. Режимы:

  • neutral — ячейки ниже цены старта лонговые, выше — шортовые, позиции на
    старте нет (как «Нейтральная» сетка OKX);
  • long — все ячейки лонговые; ячейки выше цены старта покупаются по рынку
    сразу (позиция на старте), ждут продажи на своём b;
  • short — зеркально: ячейки ниже цены старта продаются по рынку на старте.

Выход за край: цена касается stop_lower/stop_upper → закрыть всё по рынку
(taker + проскальзывание), бот останавливается. Плечо: q считается от
investment × leverage; ликвидация — когда капитал (вложение + реализовано +
нереализовано) падает до поддерживающей маржи.

Свечи: путь внутри свечи неизвестен; берётся стандартное приближение —
зелёная: open → low → high → close, красная: open → high → low → close.
Внутри одного отрезка ячейка исполняется не больше одного раза за проход.
Модуль чистый: без БД и биржи; данные приходят снаружи.

Правки 17.12 (#grid-v2-hardening-2026-12-17):
  • объём ячейки — по худшему случаю: сумма цен, по которым ячейки наберут
    позицию (a у лонга, b у шорта, цена старта у набранных сразу), умноженная
    на q, равна investment × leverage. Прежнее «среднее центров» в шорт-сетке
    при широком диапазоне требовало больше маржи, чем вложено (на 1.5× ширине
    — около 20%), а в лонг-сетке недоиспользовало её;
  • уровни и объём могут прийти уже округлёнными к шагу цены и лоту биржи
    (level_prices, cell_qty) — их считает движок по данным площадки;
  • фондирование: settle_funding списывает ставку с чистой позиции в момент
    расчёта (ставка > 0 — платит лонг), run() — на границах 8 ч по времени свечей;
  • разрыв между закрытием прошлой свечи и открытием новой проходится как
    отрезок: уровни внутри исполняются, а стоп, перепрыгнутый разрывом,
    закрывает позицию по цене открытия, а не по уровню стопа.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass


# ── спецификация и уровни ────────────────────────────────────────────────────

@dataclass
class GridSpec:
    lower: float
    upper: float
    grids: int
    mode: str = "neutral"            # neutral | long | short
    spacing: str = "geometric"       # arithmetic | geometric
    investment: float = 100.0        # USDT маржи
    leverage: float = 3.0
    stop_lower: float | None = None  # касание → закрыть всё
    stop_upper: float | None = None
    maker_fee: float = 0.0002
    taker_fee: float = 0.0005
    slippage: float = 0.0002         # доля цены на рыночном закрытии
    maint_margin: float = 0.005      # поддерживающая маржа, доля номинала
    # (#grid-v2-hardening-2026-12-17) Уровни, уже округлённые к шагу цены
    # площадки, и объём ячейки, округлённый вниз к её лоту. None — считать.
    level_prices: list[float] | None = None
    cell_qty: float | None = None

    def validate(self) -> None:
        if not (self.lower > 0 and self.upper > self.lower):
            raise ValueError("lower/upper")
        if self.grids < 2:
            raise ValueError("grids >= 2")
        if self.mode not in ("neutral", "long", "short"):
            raise ValueError("mode")
        if self.spacing not in ("arithmetic", "geometric"):
            raise ValueError("spacing")
        if self.investment <= 0 or self.leverage <= 0:
            raise ValueError("investment/leverage")
        if self.level_prices is not None:
            lv = [float(x) for x in self.level_prices]
            if len(lv) < 3 or any(b <= a for a, b in zip(lv, lv[1:])) or lv[0] <= 0:
                raise ValueError("level_prices")
        if self.cell_qty is not None and not float(self.cell_qty) > 0:
            raise ValueError("cell_qty")


def levels(spec: GridSpec) -> list[float]:
    if spec.level_prices is not None:
        return [float(x) for x in spec.level_prices]
    n = int(spec.grids)
    if spec.spacing == "arithmetic":
        step = (spec.upper - spec.lower) / n
        lv = [spec.lower + i * step for i in range(n + 1)]
    else:
        r = (spec.upper / spec.lower) ** (1.0 / n)
        lv = [spec.lower * r ** i for i in range(n + 1)]
    # края — ровно границы диапазона: lower·r^n в float бывает 150.00000000000003,
    # и верхняя ячейка не исполнялась при касании ровно upper
    lv[0], lv[-1] = float(spec.lower), float(spec.upper)
    return lv


def step_pct(spec: GridSpec) -> float:
    """Шаг сетки в % (для геометрической — точный, для арифм. — у нижнего края)."""
    lv = levels(spec)
    return (lv[1] / lv[0] - 1.0) * 100.0


def profit_per_grid_pct(spec: GridSpec) -> float:
    """Чистый доход одного круга ячейки в % от её номинала (как в OKX)."""
    return step_pct(spec) - 2 * spec.maker_fee * 100.0


def min_step_pct(spec: GridSpec) -> float:
    """Самый узкий шаг ячейки в %: после округления уровней ячейки неравны,
    и окупать две maker-комиссии обязана самая узкая."""
    lv = levels(spec)
    return min((b / a - 1.0) * 100.0 for a, b in zip(lv, lv[1:]))


def _cell_side(spec: GridSpec, a: float, b: float, price: float) -> str:
    if spec.mode == "long":
        return "long"
    if spec.mode == "short":
        return "short"
    return "long" if b <= price else "short" if a >= price else (
        "long" if price - a >= b - price else "short")


def entry_prices(spec: GridSpec, price: float) -> list[float]:
    """Цена, по которой каждая ячейка наберёт позицию: a у лонга, b у шорта,
    цена старта у ячеек, набранных сразу (лонг-сетка — выше цены, шорт — ниже)."""
    lv = levels(spec)
    out = []
    for a, b in zip(lv, lv[1:]):
        side = _cell_side(spec, a, b, price)
        if spec.mode == "long" and a >= price:
            out.append(price)
        elif spec.mode == "short" and b <= price:
            out.append(price)
        else:
            out.append(a if side == "long" else b)
    return out


def worst_qty(spec: GridSpec, price: float) -> float:
    """Объём ячейки, при котором номинал всех ячеек по ценам их входа ровно
    равен investment × leverage: маржа не превышает вложения ни в каком
    состоянии сетки, и в лонг-сетке бюджет не простаивает."""
    total = sum(entry_prices(spec, price))
    return spec.investment * spec.leverage / total if total > 0 else 0.0


# ── состояние бота ───────────────────────────────────────────────────────────

@dataclass
class Cell:
    a: float
    b: float
    side: str                # long | short
    qty: float
    holding: bool = False
    entry: float = 0.0       # цена, по которой ячейка набрала позицию
    opened_tick: int = -1    # свеча, в которой ячейка набрала позицию


@dataclass
class GridState:
    spec: GridSpec
    cells: list[Cell]
    start_price: float
    realized: float = 0.0          # чистый реализованный (включая комиссии)
    grid_profit: float = 0.0       # доход полных кругов ячеек
    fees: float = 0.0
    round_trips: int = 0
    fills: int = 0
    stopped: str | None = None     # stop_lower | stop_upper | liquidated | None
    stop_price: float | None = None
    peak_equity: float = 0.0
    max_drawdown: float = 0.0
    last_price: float = 0.0
    bars: int = 0
    tick: int = 0            # номер текущей свечи для run_bar
    funding: float = 0.0     # фондирование: плюс — заплачено, минус — получено

    # позиция в контрактах (+лонг / −шорт) и её стоимость
    def position(self) -> float:
        return sum(c.qty if c.side == "long" else -c.qty for c in self.cells if c.holding)

    def unrealized(self, price: float) -> float:
        u = 0.0
        for c in self.cells:
            if c.holding:
                u += (price - c.entry) * c.qty if c.side == "long" else (c.entry - price) * c.qty
        return u

    def equity(self, price: float) -> float:
        return self.spec.investment + self.realized + self.unrealized(price)

    def summary(self, price: float | None = None) -> dict:
        p = self.last_price if price is None else price
        return {
            "start_price": self.start_price, "last_price": p,
            "realized": round(self.realized, 6), "grid_profit": round(self.grid_profit, 6),
            "unrealized": round(self.unrealized(p), 6), "fees": round(self.fees, 6),
            "equity": round(self.equity(p), 6),
            "return_pct": round((self.equity(p) / self.spec.investment - 1.0) * 100.0, 4),
            "funding": round(self.funding, 6),
            "round_trips": self.round_trips, "fills": self.fills,
            "position_qty": round(self.position(), 10),
            "max_drawdown_pct": round(self.max_drawdown * 100.0, 4),
            "stopped": self.stopped, "stop_price": self.stop_price,
        }


def start(spec: GridSpec, price: float) -> GridState:
    """Создать сетку на цене старта; для long/short — набрать стартовую позицию."""
    spec.validate()
    lv = levels(spec)
    n = len(lv) - 1
    # одинаковое количество на ячейку; номинал по ценам входа = investment·leverage
    qty = float(spec.cell_qty) if spec.cell_qty is not None else worst_qty(spec, price)
    cells: list[Cell] = []
    st = GridState(spec=spec, cells=cells, start_price=price, last_price=price)
    for i in range(n):
        a, b = lv[i], lv[i + 1]
        side = _cell_side(spec, a, b, price)
        c = Cell(a=a, b=b, side=side, qty=qty)
        # стартовая позиция: лонг-сетка держит ячейки выше цены, шорт — ниже
        if spec.mode == "long" and a >= price:
            c.holding, c.entry = True, price
        elif spec.mode == "short" and b <= price:
            c.holding, c.entry = True, price
        cells.append(c)
    opened = [c for c in cells if c.holding]
    if opened:
        cost = sum(c.qty for c in opened) * price * (spec.taker_fee + spec.slippage)
        st.realized -= cost
        st.fees += cost
        st.fills += len(opened)
    st.peak_equity = st.equity(price)
    return st


# ── прохождение цены ─────────────────────────────────────────────────────────

def _fill(st: GridState, c: Cell, price: float, *, opening: bool) -> None:
    fee = c.qty * price * st.spec.maker_fee
    st.realized -= fee
    st.fees += fee
    st.fills += 1
    if opening:
        c.holding, c.entry, c.opened_tick = True, price, st.tick
        return
    pnl = (price - c.entry) * c.qty if c.side == "long" else (c.entry - price) * c.qty
    st.realized += pnl
    # доход круга: полный шаг ячейки; стартовая позиция дала (b − цена старта)
    st.grid_profit += pnl
    st.round_trips += 1
    c.holding, c.entry = False, 0.0


def _move(st: GridState, p0: float, p1: float) -> None:
    """Цена прошла отрезок p0 → p1: исполнить ордера в порядке касания."""
    # Порядок внутри свечи неизвестен: ячейка, набравшая позицию в этой свече,
    # закрывается не раньше следующей — иначе путь свечи «дарит» круги.
    if p1 < p0:      # вниз: покупки на a (лонг открыть, шорт закрыть)
        hits = [c for c in st.cells if p1 <= c.a <= p0 and (
            (c.side == "long" and not c.holding)
            or (c.side == "short" and c.holding and c.opened_tick < st.tick))]
        for c in sorted(hits, key=lambda c: -c.a):
            _fill(st, c, c.a, opening=(c.side == "long"))
    elif p1 > p0:    # вверх: продажи на b (лонг закрыть, шорт открыть)
        hits = [c for c in st.cells if p0 <= c.b <= p1 and (
            (c.side == "long" and c.holding and c.opened_tick < st.tick)
            or (c.side == "short" and not c.holding))]
        for c in sorted(hits, key=lambda c: c.b):
            _fill(st, c, c.b, opening=(c.side == "short"))


def settle_funding(st: GridState, price: float, rate_pct: float) -> float:
    """Расчёт фондирования по чистой позиции: ставка в % за период; при ставке
    > 0 лонг платит, шорт получает. Возвращает списанное (плюс — расход)."""
    if st.stopped or not rate_pct:
        return 0.0
    amount = st.position() * price * float(rate_pct) / 100.0
    st.realized -= amount
    st.funding += amount
    return amount


FUNDING_PERIOD_MS = 8 * 3_600_000


def settlements_between(prev_ts: int | None, ts: int, period_ms: int = FUNDING_PERIOD_MS) -> int:
    """Сколько расчётов (k·период от 00:00 UTC) попало в (prev_ts, ts]."""
    if prev_ts is None or ts <= prev_ts or period_ms <= 0:
        return 0
    return int(ts // period_ms - prev_ts // period_ms)


def _close_all(st: GridState, price: float, reason: str) -> None:
    sp = st.spec
    for c in st.cells:
        if c.holding:
            exit_px = price * (1 - sp.slippage) if c.side == "long" else price * (1 + sp.slippage)
            pnl = (exit_px - c.entry) * c.qty if c.side == "long" else (c.entry - exit_px) * c.qty
            fee = c.qty * price * sp.taker_fee
            st.realized += pnl - fee
            st.fees += fee
            st.fills += 1
            c.holding, c.entry = False, 0.0
    st.stopped, st.stop_price = reason, price


def _check_risk(st: GridState, price: float) -> bool:
    sp = st.spec
    if sp.stop_lower is not None and price <= sp.stop_lower:
        _close_all(st, sp.stop_lower, "stop_lower")
        return True
    if sp.stop_upper is not None and price >= sp.stop_upper:
        _close_all(st, sp.stop_upper, "stop_upper")
        return True
    notional = abs(st.position()) * price
    if notional > 0 and st.equity(price) <= notional * sp.maint_margin:
        _close_all(st, price, "liquidated")
        st.realized = -sp.investment       # изолированная маржа: потеряно всё вложение
        return True
    return False


def _path(o: float, h: float, lo: float, c: float) -> list[float]:
    return [o, lo, h, c] if c >= o else [o, h, lo, c]


def _risk_points(st: GridState, p0: float, p1: float) -> list[float]:
    """Точки риска внутри отрезка: стопы, если отрезок их пересекает."""
    sp, pts = st.spec, []
    for s in (sp.stop_lower, sp.stop_upper):
        if s is not None and min(p0, p1) <= s <= max(p0, p1):
            pts.append(s)
    return sorted(pts, key=lambda x: abs(x - p0))


def _gap(st: GridState, p0: float, p1: float) -> bool:
    """Разрыв p0 → p1 между свечами. Уровни внутри исполняются; стоп, через
    который цена перепрыгнула, закрывает всё по цене после разрыва — по уровню
    стопа там исполниться было нечем. True — бот остановлен."""
    sp = st.spec
    lo, hi = min(p0, p1), max(p0, p1)
    for s, reason in ((sp.stop_lower, "stop_lower"), (sp.stop_upper, "stop_upper")):
        if s is not None and lo < s < hi:
            _move(st, p0, s)
            _close_all(st, p1, reason)
            st.last_price = p1
            return True
    _move(st, p0, p1)
    if _check_risk(st, p1):
        st.last_price = p1
        return True
    return False


def run_bar(st: GridState, o: float, h: float, lo: float, c: float) -> None:
    """Прогнать одну свечу. После стопа бот стоит."""
    if st.stopped:
        return
    st.tick += 1
    if st.last_price > 0 and o != st.last_price and _gap(st, st.last_price, o):
        return
    pts = _path(o, h, lo, c)
    for p0, p1 in zip(pts, pts[1:]):
        cur = p0
        for s in _risk_points(st, p0, p1):
            _move(st, cur, s)
            cur = s
            if _check_risk(st, s):
                st.last_price = s
                return
        _move(st, cur, p1)
        # ликвидация проверяется на экстремумах отрезка
        if _check_risk(st, p1):
            st.last_price = p1
            return
    st.last_price = c
    eq = st.equity(c)
    st.peak_equity = max(st.peak_equity, eq)
    if st.peak_equity > 0:
        st.max_drawdown = max(st.max_drawdown, 1.0 - eq / st.peak_equity)


def run(spec: GridSpec, candles: list, *, funding_rate_pct: float = 0.0) -> GridState:
    """Сетка от открытия первой свечи до конца данных или до стопа. Фондирование —
    на каждом расчёте (00/08/16 UTC) между временем старта и открытием свечи."""
    if not candles:
        raise ValueError("no candles")
    st = start(spec, float(candles[0][1]))
    prev_ts = int(candles[0][0])
    for cd in candles:
        ts = int(cd[0])
        if funding_rate_pct:
            for _ in range(settlements_between(prev_ts, ts)):
                settle_funding(st, float(cd[1]), funding_rate_pct)
        prev_ts = ts
        st.bars += 1
        run_bar(st, float(cd[1]), float(cd[2]), float(cd[3]), float(cd[4]))
        if st.stopped:
            break
    return st


def spec_dict(spec: GridSpec) -> dict:
    d = asdict(spec)
    d["step_pct"] = round(step_pct(spec), 4)
    d["min_step_pct"] = round(min_step_pct(spec), 4)
    d["profit_per_grid_pct"] = round(profit_per_grid_pct(spec), 4)
    return d


def spec_from_dict(d: dict) -> GridSpec:
    """GridSpec из сохранённого словаря: лишние ключи (step_pct …) отбрасываются,
    отсутствующие у старых ботов поля берут значения по умолчанию."""
    return GridSpec(**{k: d[k] for k in GridSpec.__dataclass_fields__ if k in d})


# ── авто-параметры (как «AI-параметры» OKX, но без подглядывания вперёд) ─────

def atr_pct(candles: list, period: int = 14) -> float:
    """Средний истинный диапазон в % от цены по последним свечам."""
    if len(candles) < 2:
        return 0.0
    trs = []
    for prev, cur in zip(candles[:-1], candles[1:]):
        h, lo, pc = float(cur[2]), float(cur[3]), float(prev[4])
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)) / max(pc, 1e-12))
    tail = trs[-period:] if period else trs
    return sum(tail) / len(tail) * 100.0


def auto_spec(history: list, *, price: float, mode: str = "neutral", investment: float = 100.0,
              leverage: float = 3.0, range_quantile: float = 0.1, min_step_pct: float = 0.25,
              max_grids: int = 60, stop_buffer: float = 0.5, maker_fee: float = 0.0002,
              taker_fee: float = 0.0005) -> GridSpec | None:
    """Диапазон и шаг по ПРОШЛОМУ окну свечей `history`.

    Диапазон — квантили закрытий окна (range_quantile … 1 − range_quantile),
    расширенные так, чтобы цена старта была внутри. Шаг — не меньше
    min_step_pct и не меньше 4 maker-комиссий (иначе круг кормит биржу), и не
    меньше половины типичной 5m-свечи (ATR), чтобы сетка не исполнялась шумом
    внутри одного бара. Стопы — за краями на stop_buffer ширины ячейки…
    точнее, на stop_buffer доли ширины диапазона.
    """
    closes = sorted(float(c[4]) for c in history if float(c[4]) > 0)
    if len(closes) < 50 or price <= 0:
        return None
    k = max(0, min(len(closes) - 1, int(len(closes) * range_quantile)))
    lower, upper = closes[k], closes[len(closes) - 1 - k]
    lower, upper = min(lower, price * 0.995), max(upper, price * 1.005)
    width_pct = (upper / lower - 1.0) * 100.0
    step = max(min_step_pct, 4 * maker_fee * 100.0, 0.5 * atr_pct(history))
    grids = int(max(2, min(max_grids, math.floor(width_pct / step))))
    span = upper - lower
    spec = GridSpec(lower=lower, upper=upper, grids=grids, mode=mode, spacing="geometric",
                    investment=investment, leverage=leverage,
                    stop_lower=lower - stop_buffer * span, stop_upper=upper + stop_buffer * span,
                    maker_fee=maker_fee, taker_fee=taker_fee)
    if spec.stop_lower is not None and spec.stop_lower <= 0:
        spec.stop_lower = lower * 0.5
    return spec


# ── walk-forward: подбор на прошлом, прогон на следующем ─────────────────────

def walk_forward(candles: list, *, bar_minutes: int = 5, fit_hours: float = 168.0,
                 run_hours: float = 48.0, mode: str = "neutral", leverage: float = 3.0,
                 investment: float = 100.0, cooldown_hours: float = 4.0,
                 funding_rate_pct: float = 0.0, **auto_kw) -> dict:
    """Последовательные сетки: каждая подбирается по fit_hours свечей до старта,
    живёт до стопа или run_hours, после стопа — пауза cooldown_hours.

    Возвращает список сеток с результатом в % вложения и итог. Ни один
    параметр не берётся из отрезка, на котором сетка торгует.
    """
    per_h = 60 // bar_minutes
    fit_n, run_n, cool_n = int(fit_hours * per_h), int(run_hours * per_h), int(cooldown_hours * per_h)
    i, out = fit_n, []
    while i + 12 < len(candles):
        hist = candles[i - fit_n:i]
        price = float(candles[i][1])
        spec = auto_spec(hist, price=price, mode=mode, investment=investment, leverage=leverage, **auto_kw)
        if spec is None:
            i += run_n
            continue
        seg = candles[i:i + run_n]
        st = run(spec, seg, funding_rate_pct=funding_rate_pct)
        stopped_early = st.stopped is not None
        if not stopped_early:  # горизонт кончился — закрыть по рынку, как перезапуск сетки
            _close_all(st, float(seg[-1][4]), "horizon")
        out.append({"start_ts": int(candles[i][0]), "bars": st.bars,
                    "underlying_pct": round((st.stop_price / price - 1.0) * 100.0, 4),
                    "spec": spec_dict(spec), **st.summary(st.stop_price)})
        i += st.bars + (cool_n if stopped_early else 0)
    rets = [g["return_pct"] for g in out]
    h = len(rets) // 2
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
    total = 1.0
    for r in rets:
        total *= 1.0 + r / 100.0
    reasons: dict[str, int] = {}
    for g in out:
        reasons[g["stopped"] or "horizon"] = reasons.get(g["stopped"] or "horizon", 0) + 1
    def fit(sel):
        """Результат сетки = альфа + бета × ход цены за её жизнь (МНК).

        Альфа — доход при нулевом ходе цены: заработок самой сетки. Бета —
        ставка на направление; её плюс в падающем рынке — не перевес сетки."""
        if len(sel) < 3:
            return None
        xs = [g["underlying_pct"] for g in sel]
        ys = [g["return_pct"] for g in sel]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        vx = sum((x - mx) ** 2 for x in xs)
        beta = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / vx if vx > 0 else 0.0
        alpha = my - beta * mx
        res = [y - alpha - beta * x for x, y in zip(xs, ys)]
        se = math.sqrt(sum(e * e for e in res) / max(1, len(res) - 2) / len(res))
        return {"alpha_pct": round(alpha, 4), "alpha_se": round(se, 4), "beta": round(beta, 4),
                "mean_underlying_pct": round(mx, 4)}

    return {
        "mode": mode, "leverage": leverage, "grids_run": len(out),
        "funding_rate_pct": funding_rate_pct,
        "funding_total": round(sum(float(g.get("funding") or 0.0) for g in out), 6),
        "alpha_beta": fit(out), "alpha_beta_halves": [fit(out[:h]), fit(out[h:])],
        "mean_return_pct": m(rets), "mean_return_pct_halves": [m(rets[:h]), m(rets[h:])],
        "compounded_return_pct": round((total - 1.0) * 100.0, 4),
        "worst_grid_pct": round(min(rets), 4) if rets else None,
        "best_grid_pct": round(max(rets), 4) if rets else None,
        "ended_by": reasons,
        "round_trips": sum(g["round_trips"] for g in out),
        "grids": out,
    }


# ── устойчивость параметров: выбор на одном, проверка на другом ─────────────

ROBUSTNESS_GRID = [dict(min_step_pct=st, range_quantile=rq, stop_buffer=sb)
                   for st in (0.25, 0.5, 1.0) for rq in (0.05, 0.15, 0.3) for sb in (0.25, 0.5, 1.0)]


def robustness(candles_by_symbol: dict, *, select_symbols: list, holdout_symbols: list,
               mode: str = "neutral", leverage: float = 1.0, bar_minutes: int = 5,
               fit_hours: float = 168.0, run_hours: float = 48.0, **fees) -> dict:
    """Заранее заданная сетка из 27 наборов параметров. Лучший набор (по альфе)
    выбирается ТОЛЬКО на первой половине времени select_symbols; потом его альфа
    меряется на второй половине тех же символов и на holdout_symbols целиком.
    Плюс ранговая связь «первая половина → вторая» по всем 27 наборам: около
    нуля — выбор параметров ловит шум.
    """
    fit_n = int(fit_hours * 60 // bar_minutes)

    def halves(cs):
        mid = len(cs) // 2
        return cs[:mid], cs[max(0, mid - fit_n):]

    def alpha(cs, params):
        rep = walk_forward(cs, mode=mode, leverage=leverage, bar_minutes=bar_minutes,
                           fit_hours=fit_hours, run_hours=run_hours, **params, **fees)
        ab = rep.get("alpha_beta") or {}
        return ab.get("alpha_pct"), rep.get("mean_return_pct"), rep.get("grids_run")

    rows = []
    for params in ROBUSTNESS_GRID:
        first, second = [], []
        for sym in select_symbols:
            a, b = halves(candles_by_symbol[sym])
            first.append(alpha(a, params)[0])
            second.append(alpha(b, params)[0])
        f = [x for x in first if x is not None]
        sc = [x for x in second if x is not None]
        rows.append({"params": params, "alpha_first": round(sum(f) / len(f), 4) if f else None,
                     "alpha_second": round(sum(sc) / len(sc), 4) if sc else None})
    ok = [r for r in rows if r["alpha_first"] is not None and r["alpha_second"] is not None]

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        rk = [0] * len(v)
        for pos, i in enumerate(order):
            rk[i] = pos
        return rk
    rho = None
    if len(ok) >= 5:
        r1, r2 = ranks([r["alpha_first"] for r in ok]), ranks([r["alpha_second"] for r in ok])
        n = len(ok)
        rho = round(1 - 6 * sum((a - b) ** 2 for a, b in zip(r1, r2)) / (n * (n * n - 1)), 3)
    best = max(ok, key=lambda r: r["alpha_first"]) if ok else None
    hold = {}
    if best:
        for sym in holdout_symbols:
            a, m, n = alpha(candles_by_symbol[sym], best["params"])
            hold[sym] = {"alpha_pct": a, "mean_return_pct": m, "grids_run": n}
    return {"mode": mode, "leverage": leverage, "configs": len(rows),
            "best_on_first_half": best, "holdout": hold,
            "rank_corr_first_vs_second": rho,
            "configs_positive_both_halves": sum(1 for r in ok if r["alpha_first"] > 0 and r["alpha_second"] > 0),
            "all": rows}
