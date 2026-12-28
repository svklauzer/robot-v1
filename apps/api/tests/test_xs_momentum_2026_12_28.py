"""(#xs-momentum-2026-12-28) Кросс-секционный моментум: портфели дня, книга из
семи перекрывающихся портфелей, издержки и funding, контроль с той же инерцией
ног, walk-forward по L и заранее заданный вердикт.

Тесты проверяют процедуру, а не «выгодность» чисел; пороги вердикта берутся из
модуля и числами здесь не дублируются."""
from __future__ import annotations

import ast
from pathlib import Path

import numpy as np

from services import xs_momentum as X

DAY = X.DAY_MS
T0 = 18_000 * DAY


def _series(C: np.ndarray) -> dict:
    out = {}
    for i in range(C.shape[0]):
        out[f"C{i:02d}/USDT"] = [(T0 + d * DAY, float(C[i, d])) for d in range(C.shape[1])
                                 if np.isfinite(C[i, d])]
    return out


def _walks(seed: int, n: int = 24, days: int = 1500, drift: float = 0.0, young: int = 8) -> np.ndarray:
    """Случайные блуждания; drift > 0 — снос держится по 60 дней (есть моментум)."""
    rng = np.random.default_rng(seed)
    C = np.full((n, days), np.nan)
    for i in range(n):
        st = 0 if i >= young else int(rng.integers(0, days // 2))
        mu = np.repeat(rng.normal(0, 0.003, days // 60 + 1) * drift, 60)[:days]
        r = mu + rng.normal(0, 0.02 + 0.03 * rng.random(), days)
        C[i, st:] = 100 * np.exp(np.cumsum(r))[st:]
    return C


def test_portfolio_takes_top_and_bottom_third_with_equal_dollar_legs():
    n, days, L = 10, X.MIN_AGE_DAYS + 40, 5
    C = np.ones((n, days))
    for i in range(n):
        C[i] = np.linspace(100, 100 * (1 + 0.01 * i), days)      # монета i растёт быстрее i−1
    wf, elig, n_leg = X.formations(C, L)
    t = days - 1
    assert n_leg[t] == n // 3
    assert set(np.flatnonzero(wf[t] > 0)) == {9, 8, 7}
    assert set(np.flatnonzero(wf[t] < 0)) == {0, 1, 2}
    assert abs(wf[t][wf[t] > 0].sum() - 0.5) < 1e-12 and abs(wf[t][wf[t] < 0].sum() + 0.5) < 1e-12
    assert abs(wf[t].sum()) < 1e-12


def test_no_portfolio_with_too_few_coins_or_young_coins():
    days, L = X.MIN_AGE_DAYS + 50, 7
    C = np.ones((X.MIN_COINS, days)) * 100.0
    C[0, :30] = np.nan                                  # молодая монета
    wf, elig, _ = X.formations(C, L)
    t_young_ok = 30 + X.MIN_AGE_DAYS
    assert all(elig[t] is None for t in range(t_young_ok))          # без неё монет меньше минимума
    assert elig[t_young_ok] is not None and len(elig[t_young_ok]) == X.MIN_COINS
    C[1, t_young_ok + 3] = np.nan                       # пропуск свечи — монета выбывает на окно L
    wf, elig, _ = X.formations(C, L)
    assert all(elig[t] is None for t in range(t_young_ok + 3, t_young_ok + 3 + L + 1))
    assert elig[t_young_ok + 3 + L + 1] is not None


def test_book_holds_each_portfolio_for_hold_days_from_the_next_day():
    D, N, t = 40, 3, 10
    wf = np.zeros((D, N))
    wf[t] = [0.5, 0.0, -0.5]
    W = X.holdings(wf)
    assert np.all(W[: t + 1] == 0)
    for d in range(t + 1, t + 1 + X.HOLD_DAYS):
        assert np.allclose(W[d], wf[t] / X.HOLD_DAYS)
    assert np.all(W[t + 1 + X.HOLD_DAYS:] == 0)


def test_costs_charge_turnover_and_long_leg_funding():
    W = np.array([[0.0, 0.0], [0.5, -0.5], [0.5, -0.5], [0.0, 0.0]])
    R = np.array([[0.0, 0.02, 0.01, 0.0], [0.0, -0.01, 0.03, 0.0]])
    cost_side = np.array([0.001, 0.002])
    s = X.daily_series(W, R, cost_side, funding_day=0.0003)
    assert np.allclose(s["gross"], [0.0, 0.5 * 0.02 + 0.5 * 0.01, 0.5 * 0.01 - 0.5 * 0.03, 0.0])
    assert np.allclose(s["cost"], [0.0, 0.5 * 0.001 + 0.5 * 0.002, 0.0, 0.5 * 0.001 + 0.5 * 0.002])
    assert np.allclose(s["funding"], [0.0, 0.5 * 0.0003, 0.5 * 0.0003, 0.0])
    assert np.allclose(s["net"], s["gross"] - s["cost"] - s["funding"])


def test_series_up_to_a_day_do_not_depend_on_later_closes():
    C = _walks(3, n=15, days=400, young=0)
    R = X.daily_returns(C)
    W = X.holdings(X.formations(C, X.PRIMARY_L)[0])
    s = X.daily_series(W, R, np.full(C.shape[0], 0.0006))
    cut = 300
    C2 = C.copy()
    C2[:, cut + 1:] *= np.exp(np.random.default_rng(9).normal(0, 0.3, C2[:, cut + 1:].shape))
    R2 = X.daily_returns(C2)
    W2 = X.holdings(X.formations(C2, X.PRIMARY_L)[0])
    s2 = X.daily_series(W2, R2, np.full(C.shape[0], 0.0006))
    assert np.allclose(W[: cut + 1], W2[: cut + 1])
    for k in ("gross", "cost", "funding", "net"):
        assert np.allclose(s[k][: cut + 1], s2[k][: cut + 1])


def _market_walks(seed: int, n: int = 18, days: int = 900) -> np.ndarray:
    """Общий рынок с трендами по 90 дней и разные беты, своего моментума у монет нет:
    правило зарабатывает только на сортировке по бете после хода рынка."""
    rng = np.random.default_rng(seed)
    m = rng.normal(0, 0.035, days) + np.repeat(rng.normal(0, 0.005, days // 90 + 1), 90)[:days]
    C = np.empty((n, days))
    for i in range(n):
        r = (0.5 + 1.2 * rng.random()) * m + rng.normal(0, 0.015 + 0.025 * rng.random(), days)
        C[i] = 100 * np.exp(np.cumsum(r))
    return C


def test_control_spread_matches_rule_spread_without_edge():
    """Без своего моментума у монет средняя правила минус средняя контроля
    разбросана так же, как средние контроля, — иначе p занижен. (Раскладка по
    ногам наугад каждый день давала разброс в разы уже; ранжирование по чистому
    шуму не повторяло сортировку по бете.)"""
    diffs, control_sd = [], []
    for seed in range(8):
        C = _market_walks(100 + seed)
        R = X.daily_returns(C)
        wf, elig, n_leg = X.formations(C, X.PRIMARY_L)
        formed = [t for t in range(C.shape[1]) if elig[t] is not None]
        start, end = formed[0] + X.HOLD_DAYS, C.shape[1] - 1
        g = X.daily_series(X.holdings(wf), R, np.zeros(C.shape[0]))["gross"][start:end + 1]
        ctrl = X.control_means(elig, n_leg, R, X.factor_model(C), X.PRIMARY_L, start, end, draws=150, seed=seed)
        diffs.append(float(g.mean()) - float(ctrl.mean()))
        control_sd.append(float(ctrl.std()))
    ratio = float(np.std(diffs)) / float(np.mean(control_sd))
    assert 0.4 < ratio < 2.5


def test_factor_model_recovers_beta():
    rng = np.random.default_rng(4)
    m = rng.normal(0, 0.03, 3000)
    C = np.vstack([100 * np.exp(np.cumsum(b * m + rng.normal(0, 0.02, 3000))) for b in (0.5, 1.0, 1.5)])
    beta, resid_sd, mkt = X.factor_model(C)
    assert np.allclose(beta / beta.mean(), [0.5, 1.0, 1.5], atol=0.08)
    assert np.all(resid_sd > 0) and mkt.shape == (3000,)


def test_strong_momentum_passes_and_noise_rarely_does():
    """На шуме тест с p < P_MAX ошибается примерно в P_MAX случаев — поэтому
    проверяется доля принятий на нескольких наборах, а не один набор."""
    costs = {f"C{i:02d}/USDT": 0.13 for i in range(24)}
    strong = X.evaluate(_series(_walks(7, drift=1.5, days=1500)), costs, draws=200)
    assert strong["verdict"]["verdict"] == "accept", strong["verdict"]
    accepted = 0
    for seed in range(20, 28):
        noise = X.evaluate(_series(_walks(seed, drift=0.0, days=1500)), costs, draws=100)
        accepted += noise["verdict"]["verdict"] == "accept"
        assert noise["window"]["days"] >= X.MIN_DAYS
        assert set(noise["grid"]) == {str(L) for L in X.GRID}
        assert len(noise["wfo"]["folds"]) == X.FOLDS - 1
        assert len(noise["primary"]["halves"]) == 2
    assert accepted <= 1


def test_walk_forward_choice_uses_only_earlier_folds():
    C = _walks(11, drift=0.7, days=1500)
    costs = {f"C{i:02d}/USDT": 0.13 for i in range(C.shape[0])}
    a = X.evaluate(_series(C), costs, draws=50)
    first_oos_from = a["wfo"]["folds"][0]["from"]
    k = (np.datetime64(first_oos_from) - np.datetime64(X._date(T0 // DAY))).astype(int)
    C2 = C.copy()
    C2[:, k:] *= np.exp(np.random.default_rng(5).normal(0, 0.2, C2[:, k:].shape))
    b = X.evaluate(_series(C2), costs, draws=50)
    assert a["wfo"]["folds"][0]["chosen_l"] == b["wfo"]["folds"][0]["chosen_l"]
    assert a["wfo"]["folds"][0]["in_sample_net_week_pct"] == b["wfo"]["folds"][0]["in_sample_net_week_pct"]


def test_verdict_needs_all_four_conditions():
    good = dict(days=X.MIN_DAYS, p=X.P_MAX / 2, net_week=0.1, halves_net=[0.1, 0.05],
                neighbors_gross={str(L): 0.1 for L in X.NEIGHBORS}, wfo_net=0.05)
    assert X.verdict(**good)["verdict"] == "accept"
    assert X.verdict(**{**good, "days": X.MIN_DAYS - 1})["verdict"] == "insufficient"
    assert X.verdict(**{**good, "p": X.P_MAX})["verdict"] == "reject"
    assert X.verdict(**{**good, "halves_net": [0.1, -0.01]})["verdict"] == "reject"
    assert X.verdict(**{**good, "net_week": -0.01})["verdict"] == "reject"
    bad_nb = {**good["neighbors_gross"], str(X.NEIGHBORS[0]): -0.01}
    assert X.verdict(**{**good, "neighbors_gross": bad_nb})["verdict"] == "reject"
    assert X.verdict(**{**good, "wfo_net": 0.0})["verdict"] == "reject"
    assert X.verdict(**{**good, "p_reversal": X.P_MAX / 2})["reversal"] is True


def test_universe_is_both_donchian_groups_without_duplicates(monkeypatch):
    from services import donchian_tf_test as tt

    monkeypatch.setattr(tt, "_groups", lambda: {"base": ["BTC/USDT", "ETH/USDT"], "ext": ["ETH/USDT", "BNB/USDT"]})
    assert X.universe() == ["BTC/USDT", "ETH/USDT", "BNB/USDT"]


def test_waits_for_other_heavy_jobs(monkeypatch):
    monkeypatch.setattr(X, "_busy_other", lambda: {"running": "donchian-wfo"})
    monkeypatch.setattr(X, "_RESULT", {})
    monkeypatch.setattr(X, "_STATE", {"status": "idle"})
    assert X.start_or_get(refresh=True)["status"] == "busy"


def test_measurement_only_and_owner_endpoint():
    src = Path(X.__file__).read_text(encoding="utf-8")
    for name in ("save_state", "set_cell", "LiveExecutor", "place_order"):
        assert name not in src
    router = Path(X.__file__).resolve().parents[1] / "routers" / "analytics.py"
    tree = ast.parse(router.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "analytics_xs_momentum")
    deco = ast.unparse(fn.decorator_list[0])
    assert "'/xs-momentum'" in deco and "require_owner_action" in deco


def test_script_is_bom_crlf_and_only_reads():
    text = (Path(X.__file__).resolve().parents[3] / "scripts" / "xs-momentum.ps1").read_bytes()
    assert text.startswith(b"\xef\xbb\xbf") and b"\r\n" in text and b"\n" not in text.replace(b"\r\n", b"")
    body = text.decode("utf-8-sig")
    assert "/analytics/xs-momentum" in body and "-Method Post" not in body
