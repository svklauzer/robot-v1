"""(#donchian-universe-2026-12-08) Вердикт по расширенной вселенной."""
import random

from services import donchian_universe as U
from services import htf_trend_test as H


def _res(edge, halves, pos, n_sym=12, n=400, nb_ok=True):
    nb = {k: {"both.channel": {"rule": 0.3 if nb_ok else -0.1, "control": 0.0}} for k in ("10/5", "30/15", "55/20")}
    return {"groups": {"both.channel": {"rule": {"n": n}, "rule_minus_control_halves": edge,
                                         "halves": [{"avg_r": h} for h in halves], "symbols_positive": pos}},
            "neighbors": nb, "data_span": {f"S{i}": [] for i in range(n_sym)}}


def test_accept_needs_every_condition():
    assert U.verdict(_res([0.4, 0.3], [0.5, 0.3], "9/12"))["verdict"] == "accept"
    assert U.verdict(_res([0.4, 0.1], [0.5, 0.3], "9/12"))["verdict"] == "reject"      # вторая половина слабая
    assert U.verdict(_res([0.4, 0.3], [0.5, -0.1], "9/12"))["verdict"] == "reject"     # правило ушло в минус
    assert U.verdict(_res([0.4, 0.3], [0.5, 0.3], "5/12"))["verdict"] == "reject"      # мало символов в плюсе
    assert U.verdict(_res([0.4, 0.3], [0.5, 0.3], "9/12", nb_ok=False))["verdict"] == "reject"


def test_not_enough_data_is_not_a_verdict():
    assert U.verdict(_res([0.4, 0.3], [0.5, 0.3], "3/4", n_sym=4))["verdict"] == "insufficient"
    assert U.verdict(_res([0.4, 0.3], [0.5, 0.3], "9/12", n=40))["verdict"] == "insufficient"


def test_random_walk_universe_is_rejected():
    """Без перевеса (случайное блуждание) вердикт не должен быть accept."""
    rng = random.Random(7)
    day = 86_400_000
    data = {}
    for k in range(12):
        px, cs = 100.0, []
        for i in range(1800):
            o = px
            px *= 1 + rng.gauss(0, 0.03)
            h, l = max(o, px) * 1.005, min(o, px) * 0.995
            cs.append([i * day, o, h, l, px, 1.0])
        data[f"R{k}/USDT"] = cs
    res = H.run("donchian", data, lambda s: 0.12)
    out = U.verdict(res)
    assert out["verdict"] in ("reject", "insufficient")
