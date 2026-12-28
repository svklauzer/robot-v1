"""Кросс-секционный моментум на свопах OKX (#xs-momentum-2026-12-28).

Теория (разбор 28.12 после похорон каскада): монеты, которые последние недели
росли сильнее остальных, и дальше в среднем обгоняют отстающих. Это ставка не
на рынок, а на разницу между монетами: в портфеле поровну лонгов лидеров и
шортов аутсайдеров, общий ход рынка вычитается.

Правило и вердикт заданы ДО первого прогона (28.12) и под результат не
меняются:
  — вселенная — все символы книг Дончиана (base + ext, состав на 28.12),
    дневные свечи OKX за DAYS дней; монета участвует с MIN_AGE_DAYS-го дня
    своей истории и только при полном окне сигнала без пропусков;
  — сигнал дня t — доходность монеты за L дней до закрытия дня t; основное
    L = PRIMARY_L (три недели, как у фактора CMOM), последний день не
    пропускается;
  — портфель дня t: верхняя треть монет по сигналу — в лонг, нижняя треть —
    в шорт, доли равные, по 0.5 номинала на ногу (валовая экспозиция 1,
    нейтральность по долларам). Портфель держится HOLD_DAYS дней, новый
    формируется каждый день, в книге одновременно семь портфелей по 1/7 —
    так нет произвольного «дня ребалансировки». В день, когда монет меньше
    MIN_COINS, портфель не формируется (его 1/7 — в деньгах);
  — издержки: каждая сделка — половина круга издержек монеты
    (trade_costs.round_trip_cost_pct: тейкер + проскальзывание), оборот — по
    целевым весам (дрейф внутри недели не учитывается); funding: лонг-нога
    платит FUNDING_PER_DAY_PCT в день, шорт-ноге не засчитывается ничего —
    как в бэктестах Дончиана;
  — контроль: те же дни, те же монеты и размеры ног, но монеты ранжируются по
    синтетической доходности за L дней: бета монеты × настоящий ход рынка +
    случайный остаток с её разбросом. У ног та же инерция и та же сортировка
    по бете, что у правила, а собственная история монеты случайна
    (RANDOM_DRAWS книг, seed SEED); p — доля контрольных книг со средней
    валовой доходностью не ниже, чем у правила. Тайминг рынка через бету этим
    не засчитывается в моментум монет.

Вердикт «accept», только если выполнены все четыре условия:
  1. данных достаточно: ≥ MIN_DAYS дней оценки (окно общее для всех L);
  2. перевес не случаен: p < P_MAX;
  3. после издержек и funding средняя доходность > 0 за всё окно и в обеих
     половинах;
  4. не артефакт параметра: валовая доходность > 0 у соседей L из NEIGHBORS, и
     walk-forward (L из GRID выбирается по прошлым фолдам, исход — в следующем;
     FOLDS календарных фолдов) после издержек > 0 в сумме по фолдам 2…FOLDS.
Нет первого — «insufficient», иначе «reject». Значимый обратный эффект
(p_reversal < P_MAX) отмечается, но торговать его можно только после
отдельной проверки вперёд: такая гипотеза родилась бы из этого же замера.

Что дальше. accept — книга моментума на бумаге (вперёд, без денег); решение о
деньгах — владельца после проверки вперёд. reject — теория закрыта, в систему
ничего не добавляется.

Ограничения: вселенная — сегодняшние живые свопы (умершие монеты в историю не
попали — смещение выживших); funding — допущение, а не история ставок; бета к
рынку, альфа, вклад ног и монет — для сведения, в вердикт не входят.

Только замер: в книги не пишется, торговлю не меняет. Прогон в фоне, один за
раз и не одновременно с подбором, пробой, ревизией монет и симуляцией риска.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone

import numpy as np

DAY_MS = 86_400_000
DAYS = 3000.0                 # окно истории, как у подбора D1 на 28.12
PRIMARY_L = 21
NEIGHBORS = (7, 14, 28)
GRID = (7, 14, 21, 28)
HOLD_DAYS = 7
MIN_AGE_DAYS = 60
MIN_COINS = 9
MIN_DAYS = 700
FOLDS = 4                     # как у подбора Дончиана на 28.12
RANDOM_DRAWS = 2000
SEED = 20261228
P_MAX = 0.05
FUNDING_PER_DAY_PCT = 0.03    # как в бэктестах Дончиана (htf_trend_test) на 28.12


def rule() -> dict:
    return {"primary_l": PRIMARY_L, "neighbors": list(NEIGHBORS), "grid": list(GRID), "hold_days": HOLD_DAYS,
            "min_age_days": MIN_AGE_DAYS, "min_coins": MIN_COINS, "min_days": MIN_DAYS, "folds": FOLDS,
            "random_draws": RANDOM_DRAWS, "seed": SEED, "p_max": P_MAX,
            "funding_per_day_pct_long": FUNDING_PER_DAY_PCT, "days": DAYS,
            "legs": "верхняя и нижняя треть, равные доли, по 0.5 номинала на ногу",
            "control": "ранжирование по синтетической истории монет: бета × настоящий рынок + случайный остаток"}


def _date(day: int) -> str:
    return datetime.fromtimestamp(day * DAY_MS / 1000, tz=timezone.utc).date().isoformat()


def matrix(series: dict[str, list]) -> tuple[list[str], int, np.ndarray]:
    """{символ: [(ts, close), …]} → (символы по алфавиту, номер первого дня,
    C[N, D] — закрытия по дням, NaN — свечи нет)."""
    syms = sorted(s for s, rows in series.items() if rows)
    if not syms:
        return [], 0, np.zeros((0, 0))
    days = [int(ts) // DAY_MS for s in syms for ts, _ in series[s]]
    day0, day1 = min(days), max(days)
    C = np.full((len(syms), day1 - day0 + 1), np.nan)
    for i, s in enumerate(syms):
        for ts, close in series[s]:
            if close and close > 0:
                C[i, int(ts) // DAY_MS - day0] = float(close)
    return syms, day0, C


def daily_returns(C: np.ndarray) -> np.ndarray:
    """R[:, d] = C[:, d] / C[:, d−1] − 1; нет одной из свечей — 0 (позиция стоит)."""
    R = np.zeros_like(C)
    if C.shape[1] > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            R[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
    R[~np.isfinite(R)] = 0.0
    return R


def formations(C: np.ndarray, L: int, *, min_age: int = MIN_AGE_DAYS,
               min_coins: int = MIN_COINS) -> tuple[np.ndarray, list, np.ndarray]:
    """Портфели по дням формирования: wf[t] — веса портфеля, сформированного по
    закрытию дня t (только данные ≤ t); elig[t] — индексы монет в отборе (None —
    портфеля нет); n_leg[t] — монет в ноге. Ничья по сигналу — по алфавиту."""
    N, D = C.shape
    fin = np.isfinite(C)
    first = np.where(fin.any(axis=1), fin.argmax(axis=1), D)
    run = np.zeros(N, dtype=np.int64)
    wf = np.zeros((D, N))
    elig: list = [None] * D
    n_leg = np.zeros(D, dtype=np.int64)
    for t in range(D):
        run = np.where(fin[:, t], run + 1, 0)
        if t < L:
            continue
        idx = np.flatnonzero((run >= L + 1) & (t - first >= min_age))
        if len(idx) < min_coins:
            continue
        s = C[idx, t] / C[idx, t - L] - 1.0
        n = len(idx) // 3
        longs = idx[np.lexsort((idx, -s))[:n]]
        shorts = idx[np.lexsort((idx, s))[:n]]
        wf[t, longs] = 0.5 / n
        wf[t, shorts] = -0.5 / n
        elig[t] = idx
        n_leg[t] = n
    return wf, elig, n_leg


def holdings(wf: np.ndarray, hold: int = HOLD_DAYS) -> np.ndarray:
    """W[d] — веса книги в день d: среднее портфелей, сформированных в дни
    d−hold … d−1 (портфель дня t начинает зарабатывать с дня t+1)."""
    D, N = wf.shape
    cs = np.zeros((D + 1, N))
    np.cumsum(wf, axis=0, out=cs[1:])
    lo = np.clip(np.arange(D) - hold, 0, None)
    return (cs[np.arange(D)] - cs[lo]) / hold


def daily_series(W: np.ndarray, R: np.ndarray, cost_side: np.ndarray, *,
                 funding_day: float = FUNDING_PER_DAY_PCT / 100.0) -> dict[str, np.ndarray]:
    """Доли валовой экспозиции по дням: валовая, издержки оборота, funding, итог."""
    gross = np.einsum("dn,nd->d", W, R)
    dW = np.abs(np.diff(W, axis=0, prepend=np.zeros((1, W.shape[1]))))
    cost = dW @ cost_side
    funding = funding_day * np.clip(W, 0, None).sum(axis=1)
    return {"gross": gross, "cost": cost, "funding": funding, "net": gross - cost - funding,
            "turnover": dW.sum(axis=1), "long_exposure": np.clip(W, 0, None).sum(axis=1)}


def _pct(x: float, k: float = 1.0) -> float:
    return round(float(x) * k * 100.0, 4)


def brief(s: dict[str, np.ndarray], sl) -> dict:
    """Сводка по отрезку дней: средние за неделю (% валовой экспозиции)."""
    net, gross = s["net"][sl], s["gross"][sl]
    if len(net) == 0:
        return {"days": 0}
    sd = float(net.std())
    curve = np.cumsum(net)
    dd = float((np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:] - curve).max())
    return {"days": int(len(net)),
            "gross_week_pct": _pct(gross.mean(), 7), "cost_week_pct": _pct(s["cost"][sl].mean(), 7),
            "funding_week_pct": _pct(s["funding"][sl].mean(), 7), "net_week_pct": _pct(net.mean(), 7),
            "net_annual_pct": _pct(net.mean(), 365), "net_total_pct": _pct(net.sum()),
            "sharpe": round(float(net.mean()) / sd * math.sqrt(365.0), 3) if sd > 0 else None,
            "max_drawdown_pct": _pct(dd), "turnover_week": round(float(s["turnover"][sl].mean()) * 7, 4)}


def factor_model(C: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Рынок и монеты для контроля: m[d] — средняя лог-доходность монет дня d
    (у кого есть свеча), бета монеты к m и разброс её остатка — по всей истории
    монеты (это не торговое правило, будущее тут допустимо)."""
    N, D = C.shape
    lr = np.full((N, D), np.nan)
    if D > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            lr[:, 1:] = np.log(C[:, 1:] / C[:, :-1])
    lr[~np.isfinite(lr)] = np.nan
    fin = np.isfinite(lr)
    cnt = fin.sum(axis=0)
    m = np.where(cnt > 0, np.nansum(lr, axis=0) / np.maximum(cnt, 1), 0.0)
    beta, resid_sd = np.zeros(N), np.zeros(N)
    for i in range(N):
        mask = fin[i]
        if mask.sum() < 3:
            continue
        x, y = m[mask], lr[i, mask]
        vx = float(x.var())
        beta[i] = float(((x - x.mean()) * (y - y.mean())).mean()) / vx if vx > 0 else 0.0
        resid_sd[i] = float((y - y.mean() - beta[i] * (x - x.mean())).std())
    return beta, resid_sd, m


def control_means(elig: list, n_leg: np.ndarray, R: np.ndarray, factor: tuple, L: int,
                  start: int, end: int, *, hold: int = HOLD_DAYS, draws: int = RANDOM_DRAWS,
                  seed: int = SEED, progress=None) -> np.ndarray:
    """Средняя валовая доходность в день [start, end] у draws книг-контролей.

    В каждый день формирования те же монеты и те же размеры ног, но монеты
    ранжируются не по своей доходности за L дней, а по сумме L синтетических
    приращений: бета монеты × настоящий ход рынка + случайный остаток с её
    разбросом (factor_model). У контроля та же инерция ног, что у правила (окна
    сигнала перекрываются), те же «крайние» монеты и та же сортировка по бете
    после хода рынка; случайна только собственная история монеты — то, о чём
    теория. Поэтому заработок на тайминге рынка через бету есть и у контроля,
    и моментумом монет не считается.

    Почему не проще (проверено на шуме 28.12): раскладка по ногам наугад каждый
    день перемешивает ноги, и разброс её средней в разы уже, чем у правила без
    перевеса; ранжирование по чистому шуму не повторяет сортировку по бете, и
    на рынке с трендами правило «обгоняло» такой контроль без всякого моментума
    монет."""
    rng = np.random.default_rng(seed)
    beta, resid_sd, mkt = factor
    N = R.shape[0]
    rows = np.arange(draws)[:, None]
    ring: list = [None] * hold
    wsum = np.zeros((draws, N))
    total = np.zeros(draws)
    inc = np.zeros((L, draws, N))
    S = np.zeros((draws, N))
    t_from = max(0, start - hold)
    for t in range(max(0, t_from - L), end):
        new = rng.standard_normal((draws, N)) * resid_sd + beta * mkt[t]
        k = t % L
        S += new - inc[k]
        inc[k] = new
        if t < t_from:
            continue
        slot = t % hold
        if ring[slot] is not None:
            wsum -= ring[slot]
            ring[slot] = None
        idx = elig[t]
        if idx is not None:
            m, n = len(idx), int(n_leg[t])
            order = np.argsort(S[:, idx], axis=1)
            w = np.zeros((draws, N))
            w[rows, idx[order[:, m - n:]]] = 0.5 / n
            w[rows, idx[order[:, :n]]] = -0.5 / n
            wsum += w
            ring[slot] = w
        d = t + 1
        if d >= start:
            total += (wsum @ R[:, d]) / hold
        if progress and (t - t_from) % 250 == 0:
            progress(f"контроль {max(0, t - t_from)}/{end - t_from}")
    return total / max(1, end - start + 1)


def t_hac(x: np.ndarray, lag: int) -> float | None:
    """t-статистика среднего с поправкой Ньюи–Уэста на автокорреляцию (для сведения)."""
    n = len(x)
    if n < 3:
        return None
    e = x - x.mean()
    v = float(e @ e) / n
    for k in range(1, min(lag, n - 1) + 1):
        v += 2.0 * (1.0 - k / (lag + 1.0)) * float(e[k:] @ e[:-k]) / n
    return round(float(x.mean()) / math.sqrt(v / n), 3) if v > 0 else None


def verdict(*, days: int, p: float | None, net_week: float | None, halves_net: list,
            neighbors_gross: dict, wfo_net: float | None, p_reversal: float | None = None) -> dict:
    """Заранее заданный вердикт (см. докстринг модуля)."""
    c1 = days >= MIN_DAYS
    c2 = p is not None and p < P_MAX
    c3 = (net_week is not None and net_week > 0 and len(halves_net) == 2
          and all(h is not None and h > 0 for h in halves_net))
    c4 = (len(neighbors_gross) == len(NEIGHBORS)
          and all(v is not None and v > 0 for v in neighbors_gross.values())
          and wfo_net is not None and wfo_net > 0)
    if not c1:
        v = "insufficient"
    else:
        v = "accept" if (c2 and c3 and c4) else "reject"
    return {"verdict": v,
            "conditions": {"1_data": c1, "2_not_random": c2, "3_net_positive_both_halves": c3,
                           "4_neighbors_and_walk_forward": c4},
            "reversal": bool(p_reversal is not None and p_reversal < P_MAX)}


def evaluate(series: dict[str, list], costs_pct: dict[str, float], *, draws: int = RANDOM_DRAWS,
             progress=None) -> dict:
    """Замер по закрытиям {символ: [(ts, close)]} и кругу издержек монеты в %."""
    syms, day0, C = matrix(series)
    if not syms:
        return {"rule": rule(), "error": "нет данных"}
    R = daily_returns(C)
    cost_side = np.array([float(costs_pct.get(s, 0.0)) / 100.0 / 2.0 for s in syms])
    D = C.shape[1]

    built = {}
    for L in GRID:
        wf, elig, n_leg = formations(C, L)
        formed = [t for t in range(D) if elig[t] is not None]
        built[L] = {"wf": wf, "elig": elig, "n_leg": n_leg, "t0": formed[0] if formed else None}
    if any(b["t0"] is None for b in built.values()):
        return {"rule": rule(), "error": "ни одного дня с нужным числом монет",
                "universe": {"symbols": syms}}
    start = max(b["t0"] for b in built.values()) + HOLD_DAYS
    end = D - 1
    if start > end:
        return {"rule": rule(), "error": "окно оценки пустое", "universe": {"symbols": syms}}
    ev = slice(start, end + 1)
    n_ev = end - start + 1

    series_by_l = {}
    W_by_l = {}
    for L in GRID:
        W = holdings(built[L]["wf"])
        W_by_l[L] = W
        series_by_l[L] = daily_series(W, R, cost_side)

    P = series_by_l[PRIMARY_L]
    half = start + n_ev // 2
    halves = [brief(P, slice(start, half)), brief(P, slice(half, end + 1))]
    folds_idx = [np.asarray(a) + start for a in np.array_split(np.arange(n_ev), FOLDS)]

    # walk-forward: L по прошлым фолдам (лучшая средняя после издержек), исход — в следующем
    wfo_rows, oos = [], []
    for k in range(1, FOLDS):
        prior = np.concatenate(folds_idx[:k])
        means = {L: float(series_by_l[L]["net"][prior].mean()) for L in GRID}
        best = max(GRID, key=lambda L: (means[L], -GRID.index(L)))
        f = folds_idx[k]
        net_f = series_by_l[best]["net"][f]
        oos.append(net_f)
        wfo_rows.append({"fold": k + 1, "from": _date(day0 + int(f[0])), "to": _date(day0 + int(f[-1])),
                         "chosen_l": best, "in_sample_net_week_pct": {str(L): _pct(means[L], 7) for L in GRID},
                         "oos_net_week_pct": _pct(net_f.mean(), 7),
                         "primary_net_week_pct": _pct(P["net"][f].mean(), 7)})
    oos_all = np.concatenate(oos)
    wfo = {"folds": wfo_rows, "oos_days": int(len(oos_all)), "oos_net_week_pct": _pct(oos_all.mean(), 7)}

    # контроль: ранжирование по синтетической истории монет (рынок настоящий, остаток случайный)
    b = built[PRIMARY_L]
    factor = factor_model(C)
    rand = control_means(b["elig"], b["n_leg"], R, factor, PRIMARY_L, start, end, draws=draws,
                         progress=progress)
    g_mean = float(P["gross"][ev].mean())
    p = (1 + int((rand >= g_mean - 1e-15).sum())) / (1 + draws)
    p_rev = (1 + int((rand <= g_mean + 1e-15).sum())) / (1 + draws)
    control = {"draws": draws, "p": round(p, 4), "p_reversal": round(p_rev, 4),
               "rule_gross_week_pct": _pct(g_mean, 7), "control_mean_week_pct": _pct(rand.mean(), 7),
               "edge_vs_control_week_pct": _pct(g_mean - float(rand.mean()), 7),
               "control_sd_week_pct": _pct(rand.std(), 7),
               "control_p95_week_pct": _pct(np.quantile(rand, 0.95), 7),
               "control_p05_week_pct": _pct(np.quantile(rand, 0.05), 7),
               "t_hac_gross": t_hac(P["gross"][ev], PRIMARY_L + HOLD_DAYS)}

    # для сведения: рынок (равные доли монет в отборе), бета, альфа, вклад ног и монет
    W = W_by_l[PRIMARY_L]
    M = np.zeros(D)
    for d in range(1, D):
        idx = b["elig"][d - 1]
        if idx is not None:
            M[d] = float(R[idx, d].mean())
    net_ev, m_ev = P["net"][ev], M[ev]
    var_m = float(m_ev.var())
    beta = float(np.cov(net_ev, m_ev, bias=True)[0, 1]) / var_m if var_m > 0 else None
    alpha_day = float(net_ev.mean()) - (beta or 0.0) * float(m_ev.mean())
    pos, neg = np.clip(W, 0, None), np.clip(W, None, 0)
    long_ex = np.einsum("dn,nd->d", pos, R) - pos.sum(axis=1) * M
    short_ex = np.einsum("dn,nd->d", neg, R) - neg.sum(axis=1) * M
    long_exp = float(P["long_exposure"][ev].mean())
    pre_funding = float((P["gross"][ev] - P["cost"][ev]).mean())
    breakeven = pre_funding / long_exp * 100.0 if long_exp > 0 else None

    contrib = np.einsum("dn,nd->n", W[ev], R[:, ev])
    total_g = float(contrib.sum())
    formed = [t for t in range(max(0, start - HOLD_DAYS), end) if b["elig"][t] is not None]
    sel = np.zeros((D, len(syms)), dtype=bool)
    for t in formed:
        sel[t, b["elig"][t]] = True
    wf_f, sel_f = b["wf"][formed], sel[formed]
    nf = max(1, len(formed))
    coins = []
    for i, s in enumerate(syms):
        coins.append({"symbol": s, "gross_contrib_pct": _pct(contrib[i]),
                      "share_of_gross": round(float(contrib[i]) / total_g, 3) if total_g else None,
                      "days_in_selection": int(sel_f[:, i].sum()),
                      "long_share": round(float((wf_f[:, i] > 0).sum()) / nf, 3),
                      "short_share": round(float((wf_f[:, i] < 0).sum()) / nf, 3)})
    coins.sort(key=lambda r: -r["gross_contrib_pct"])

    years: dict[int, list[int]] = {}
    for d in range(start, end + 1):
        years.setdefault(int(_date(day0 + d)[:4]), []).append(d)
    by_year = [{"year": y, **brief(P, np.asarray(ds))} for y, ds in sorted(years.items())]

    curve_net, curve_gross = np.cumsum(P["net"][ev]), np.cumsum(P["gross"][ev])
    pts = list(range(0, n_ev, 7)) + ([n_ev - 1] if (n_ev - 1) % 7 else [])
    curve = [{"date": _date(day0 + start + j), "net_pct": _pct(curve_net[j]), "gross_pct": _pct(curve_gross[j])}
             for j in pts]

    counts = [len(b["elig"][t]) for t in formed]
    primary = {**brief(P, ev), "halves": halves,
               "folds": [{"fold": k + 1, "from": _date(day0 + int(f[0])), "to": _date(day0 + int(f[-1])),
                          **brief(P, f)} for k, f in enumerate(folds_idx)],
               "by_year": by_year, "control": control,
               "market": {"beta": round(beta, 3) if beta is not None else None,
                          "alpha_annual_pct": _pct(alpha_day, 365),
                          "market_week_pct": _pct(m_ev.mean(), 7)},
               "legs": {"long_excess_week_pct": _pct(long_ex[ev].mean(), 7),
                        "short_excess_week_pct": _pct(short_ex[ev].mean(), 7),
                        "long_exposure_avg": round(long_exp, 4)},
               "breakeven_funding_per_day_pct": round(breakeven, 4) if breakeven is not None else None}
    grid = {str(L): brief(series_by_l[L], ev) for L in GRID}
    neighbors_gross = {str(L): grid[str(L)]["gross_week_pct"] for L in NEIGHBORS}
    vd = verdict(days=n_ev, p=p, net_week=primary["net_week_pct"],
                 halves_net=[h.get("net_week_pct") for h in halves], neighbors_gross=neighbors_gross,
                 wfo_net=wfo["oos_net_week_pct"], p_reversal=p_rev)
    return {"rule": rule(),
            "universe": {"symbols": syms, "first_day": {s: _date(day0 + int(np.isfinite(C[i]).argmax()))
                                                        for i, s in enumerate(syms)}},
            "window": {"from": _date(day0 + start), "to": _date(day0 + end), "days": n_ev,
                       "weeks": round(n_ev / 7.0, 1), "coins_min": min(counts), "coins_max": max(counts),
                       "coins_avg": round(sum(counts) / len(counts), 1)},
            "primary": primary, "grid": grid, "neighbors_gross_week_pct": neighbors_gross, "wfo": wfo,
            "coins": coins, "curve": curve, "verdict": vd}


# ── фоновый прогон ──────────────────────────────────────────────────────────

_STATE: dict = {"status": "idle"}
_RESULT: dict = {}
_LOCK = threading.Lock()


def running() -> bool:
    with _LOCK:
        return _STATE.get("status") == "running"


def universe() -> list[str]:
    from services import donchian_tf_test as tt

    g = tt._groups()
    out: list[str] = []
    for s in list(g.get("base") or []) + list(g.get("ext") or []):
        if s not in out:
            out.append(s)
    return out


def _worker() -> None:
    from services import candle_store, trade_costs
    from services import donchian_tf_test as tt

    def progress(msg: str) -> None:
        with _LOCK:
            _STATE["progress"] = msg

    try:
        syms = universe()
        series: dict[str, list] = {}
        costs: dict[str, float] = {}
        missing: dict[str, str] = {}
        for i, s in enumerate(syms, 1):
            progress(f"свечи {i}/{len(syms)} {s}")
            try:
                cs = tt._load(s, "1d", DAYS)
            except Exception as exc:  # noqa: BLE001 — монеты нет на бирже и т.п.
                missing[s] = str(exc)[:200]
                continue
            finally:
                candle_store.forget(s, "1d")
            if not cs:
                missing[s] = "0 баров"
                continue
            series[s] = [(int(c[0]), float(c[4])) for c in cs]
            costs[s] = float(trade_costs.round_trip_cost_pct(s))
        progress("расчёт")
        res = evaluate(series, costs, progress=progress)
        res.setdefault("universe", {})["missing"] = missing
        res["universe"]["round_trip_cost_pct"] = {s: round(v, 4) for s, v in costs.items()}
        res["finished_at"] = time.time()
        with _LOCK:
            _RESULT.clear()
            _RESULT.update(res)
            _STATE.update({"status": "done", "finished_at": time.time(), "progress": None})
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update({"status": "error", "error": str(exc)[:500], "progress": None})


def _busy_other() -> dict | None:
    from services import donchian_coins as DC
    from services import donchian_probe as P
    from services import donchian_risk_sim as RS
    from services import donchian_tf_test as tt
    from services import donchian_wfo as W

    with tt._LOCK:
        if tt._STATE.get("status") == "running":
            return {"running": "donchian-tf-test", "running_tf": tt._STATE.get("tf")}
    if W.running():
        return {"running": "donchian-wfo"}
    if P.running():
        return {"running": "donchian-probe"}
    if RS.running():
        return {"running": "donchian-risk-sim"}
    if DC.running():
        return {"running": "donchian-coins"}
    return None


def start_or_get(refresh: bool = False) -> dict:
    other = _busy_other()
    with _LOCK:
        st = dict(_STATE)
        if st.get("status") == "running":
            return {"status": "computing", "progress": st.get("progress"),
                    "elapsed_sec": round(time.time() - float(st.get("started_at") or time.time()))}
        if st.get("status") == "error" and not refresh:
            _STATE["status"] = "idle"
            return {"status": "error", "error": st.get("error"), "note": "повтори запрос — перезапуск"}
        if not refresh and _RESULT:
            return {"status": "done", **_RESULT}
        if other:
            return {"status": "busy", **other, "note": "замер запустится после него (повтори запрос)"}
        _STATE.update({"status": "running", "started_at": time.time(), "progress": "старт", "error": None})
    threading.Thread(target=_worker, name="xs-momentum", daemon=True).start()
    return {"status": "started"}
