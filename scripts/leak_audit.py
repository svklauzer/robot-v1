"""Аудит течей капитала по выгрузке сигналов (#leak-audit-2026-12-04).

Запуск:  python scripts/leak_audit.py signals_export.json [--since 2026-12-04]

Что считает (каждый разрез — по двум половинам выборки во времени; разрез,
меняющий знак между половинами, — шум, а не находка):

  1. NET / издержки / GROSS по движкам.
  2. Наложение позиций: результат сделки в зависимости от того, сколько позиций
     в ТУ ЖЕ сторону уже было открыто в момент входа. Ради этого разреза
     CORR_CLUSTER_PORTFOLIO_MAX_SAME_DIR снижен до 1.
  3. Движки только на первых позициях в направлении — edge без наложения.
  4. Реплей полосы фиксации до TP1 по траекториям (lifecycle.traj, валовые %):
     правило вмешивается, только если траектория откатила к уровню фиксации
     раньше, чем дошла до TP1; остальные сделки сохраняют фактический итог.
  5. Вход maker / taker по движкам.
  6. Геометрия: результат в R по отношению цели к стопу (тренд — TP1, CRT — TP2),
     основание гейта TARGET_GEOMETRY_* (#target-geometry-2026-12-04).
  7. Гейт достижимости TP_REACH: исходы сделок, которые он пропустил бы и
     заблокировал бы, отдельно на нормальной и плохой геометрии.
  8. Гейт по ходу цены (plan.tp_reach_market, с 04.12): исходы по вердикту
     shadow и подтяжка TP2.

Результат сделки = closed_net_pnl + plan.tp1_partial.net_pnl (обе ноги).
Издержки — так же. GROSS = NET + издержки.
"""
from __future__ import annotations

import argparse
import collections
import json
from datetime import datetime, timedelta

PAPER_STOP_SLIPPAGE_PCT = 0.05  # как PAPER_STOP_ADVERSE_SLIPPAGE_PCT


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def net(x):
    part = (x.get("plan") or {}).get("tp1_partial") or {}
    return _f(x.get("closed_net_pnl")) + _f(part.get("net_pnl"))


def cost(x):
    part = (x.get("plan") or {}).get("tp1_partial") or {}
    return _f(x.get("closed_total_cost")) + _f(part.get("total_cost"))


def engine(x):
    r = str((x.get("plan") or {}).get("regime") or "none")
    if r.startswith("trend_"):
        return "trend"
    if r.startswith("reversal") or "escalated" in r:
        return "reversal"
    return r


def lc(x):
    return (x.get("plan") or {}).get("lifecycle") or {}


def notional(x):
    return _f(x.get("qty")) * _f(lc(x).get("entry_price"))


def tp1_dist_pct(x):
    ep = _f(lc(x).get("entry_price"))
    tp = x.get("tp")
    t1 = tp.get("tp1") if isinstance(tp, dict) else (tp[0] if isinstance(tp, list) and tp else tp)
    if not ep or t1 is None:
        return None
    return abs(_f(t1) - ep) / ep * 100


def ts(s):
    return datetime.fromisoformat(str(s))


def halves(xs):
    xs = sorted(xs, key=lambda x: x["created_at"])
    h = len(xs) // 2
    return xs[:h], xs[h:]


def fmt_halves(a, b):
    mark = "" if (a > 0) == (b > 0) else "  ЗНАК МЕНЯЕТСЯ"
    return f"{a:+8.2f} / {b:+8.2f}{mark}"


def section_engines(rows):
    print("\n## 1. Движки: NET, издержки, GROSS (GROSS по половинам)")
    g = collections.defaultdict(list)
    for x in rows:
        g[engine(x)].append(x)
    for e, xs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        a, b = halves(xs)
        gross = lambda p: sum(net(x) + cost(x) for x in p)  # noqa: E731
        print(f"  {e:10} n={len(xs):4}  NET={sum(map(net, xs)):+8.2f}  "
              f"COST={sum(map(cost, xs)):7.2f}  GROSS {fmt_halves(gross(a), gross(b))}")


def _intervals(rows):
    out = []
    for x in rows:
        a, b = lc(x).get("first_seen_at"), lc(x).get("closed_at")
        if a and b:
            out.append((ts(a), ts(b), str(x.get("side")), x))
    out.sort(key=lambda t: t[0])
    return out


def section_stacking(rows):
    print("\n## 2. Наложение: сколько позиций в ту же сторону уже открыто при входе")
    iv = _intervals(rows)
    h = len(iv) // 2
    first_ids = set()
    stat = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for i, (a, _b, side, x) in enumerate(iv):
        k = sum(1 for a2, b2, s2, x2 in iv if x2 is not x and s2 == side and a2 < a < b2)
        if k == 0:
            first_ids.add(x["id"])
        key = min(k, 2)
        stat[key][0] += 1
        stat[key][1 if i < h else 2] += net(x)
    for k in sorted(stat):
        n, n1, n2 = stat[k]
        label = {0: "первая", 1: "вторая", 2: "третья+"}[k]
        print(f"  {label:8} n={n:4}  NET по половинам {fmt_halves(n1, n2)}")
    return first_ids


def section_first_only(rows, first_ids):
    print("\n## 3. Движки только на первых позициях в направлении (NET по половинам)")
    section = [x for x in rows if x["id"] in first_ids]
    g = collections.defaultdict(list)
    for x in section:
        g[engine(x)].append(x)
    for e, xs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        a, b = halves(xs)
        print(f"  {e:10} n={len(xs):4}  NET {fmt_halves(sum(map(net, a)), sum(map(net, b)))}")


def replay_band(x, arm_pct, give_share, floor_pct):
    """Новый NET сделки при полосе фиксации до TP1, либо None — без изменений."""
    tr = lc(x).get("traj") or []
    d = tp1_dist_pct(x)
    n = notional(x)
    if not tr or not d or not n:
        return None
    mfe, lock = 0.0, None
    for _t, p in tr:
        p = _f(p)
        if p >= d:
            return None
        if lock is not None and p <= lock:
            return n * (lock - PAPER_STOP_SLIPPAGE_PCT) / 100 - cost(x)
        mfe = max(mfe, p)
        if mfe >= arm_pct:
            level = mfe * (1 - give_share)
            if level >= floor_pct:
                lock = level if lock is None else max(lock, level)
    return None


def section_band(rows, first_ids, arm, give, floor):
    print(f"\n## 4. Полоса фиксации до TP1 (arm {arm}%, отдача {give:.0%}, пол {floor}%): "
          "дельта к факту, первые позиции")
    section = [x for x in rows if x["id"] in first_ids]
    g = collections.defaultdict(list)
    for x in section:
        g[engine(x)].append(x)
    for e, xs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        res = []
        for part in halves(xs):
            delta, k = 0.0, 0
            for x in part:
                r = replay_band(x, arm, give, floor)
                if r is not None:
                    delta += r - net(x)
                    k += 1
            res.append((delta, k))
        print(f"  {e:10} Δ {fmt_halves(res[0][0], res[1][0])}   затронуто {res[0][1]}+{res[1][1]}")


def section_liquidity(rows):
    print("\n## 5. Вход maker / taker: GROSS и издержки, % нотионала на сделку")
    g = collections.defaultdict(list)
    for x in rows:
        liq = ((x.get("plan") or {}).get("execution") or {}).get("entry_liquidity")
        if liq and notional(x):
            g[(engine(x), liq)].append(x)
    for (e, liq), xs in sorted(g.items()):
        gp = sum((net(x) + cost(x)) / notional(x) * 100 for x in xs) / len(xs)
        cp = sum(cost(x) / notional(x) * 100 for x in xs) / len(xs)
        print(f"  {e:10} {liq:6} n={len(xs):4}  GROSS {gp:+.3f}%  издержки {cp:.3f}%")


def section_geometry(rows):
    print("\n## 6. Цель против стопа: средний результат в R (net / плановый убыток стопа)")
    buckets = ((0, 0.75), (0.75, 1.0), (1.0, 1.5), (1.5, 99))
    for eng in ("trend", "crt"):
        xs = []
        for x in rows:
            if engine(x) != eng:
                continue
            ep = _f(lc(x).get("entry_price"))
            stop = abs(_f(x.get("stop_price")) - ep) / ep * 100 if ep else 0
            tp = x.get("tp") or {}
            leg = tp.get("tp1") if eng == "trend" else tp.get("tp2")
            risk = abs(_f(x.get("net_pnl_stop")))
            if not ep or not stop or leg is None or not risk:
                continue
            xs.append((x, abs(_f(leg) - ep) / ep * 100 / stop, net(x) / risk))
        a, b = halves([x for x, *_ in xs])
        ids_a = {x["id"] for x in a}
        for lo, hi in buckets:
            p1 = [r for x, ratio, r in xs if lo <= ratio < hi and x["id"] in ids_a]
            p2 = [r for x, ratio, r in xs if lo <= ratio < hi and x["id"] not in ids_a]
            f = lambda p: f"n={len(p):3} {sum(p) / len(p):+.3f}R" if p else "n=  0"  # noqa: E731
            print(f"  {eng:6} цель/стоп [{lo},{hi}): {f(p1)} | {f(p2)}")


def section_tp_reach(rows):
    print("\n## 7. TP_REACH: пропустил бы / заблокировал бы (R), тренд")
    xs = []
    for x in rows:
        tr = (x.get("plan") or {}).get("tp_reach")
        if engine(x) != "trend" or not isinstance(tr, dict) or not tr.get("evaluated"):
            continue
        ep = _f(lc(x).get("entry_price"))
        stop = abs(_f(x.get("stop_price")) - ep) / ep * 100 if ep else 0
        d1 = tp1_dist_pct(x)
        risk = abs(_f(x.get("net_pnl_stop")))
        if not stop or not d1 or not risk:
            continue
        xs.append((x, bool(tr.get("would_block")), d1 / stop >= 1.0, net(x) / risk))
    a, _b = halves([x for x, *_ in xs])
    ids_a = {x["id"] for x in a}
    f = lambda p: f"n={len(p):3} {sum(p) / len(p):+.3f}R" if p else "n=  0"  # noqa: E731
    for label, geo in (("TP1 ≥ стопа", True), ("TP1 < стопа", False)):
        for verdict, name in ((False, "пропустил"), (True, "заблокировал")):
            p1 = [r for x, wb, g, r in xs if g == geo and wb == verdict and x["id"] in ids_a]
            p2 = [r for x, wb, g, r in xs if g == geo and wb == verdict and x["id"] not in ids_a]
            print(f"  {label:12} {name:13} {f(p1)} | {f(p2)}")


def section_tp_reach_market(rows):
    print("\n## 8. Гейт по ходу цены: исходы по вердикту (R)")
    xs = []
    for x in rows:
        v = (x.get("plan") or {}).get("tp_reach_market")
        risk = abs(_f(x.get("net_pnl_stop")))
        if isinstance(v, dict) and v.get("evaluated") and risk:
            xs.append((x, bool(v.get("would_block")), net(x) / risk,
                       bool((v.get("tp2_cap") or {}).get("applied"))))
    if not xs:
        print("  вердиктов ещё нет")
        return
    a, _b = halves([x for x, *_ in xs])
    ids_a = {x["id"] for x in a}
    f = lambda p: f"n={len(p):3} {sum(p) / len(p):+.3f}R" if p else "n=  0"  # noqa: E731
    for verdict, name in ((False, "план не отрицателен"), (True, "план отрицателен")):
        p1 = [r for x, wb, r, _ in xs if wb == verdict and x["id"] in ids_a]
        p2 = [r for x, wb, r, _ in xs if wb == verdict and x["id"] not in ids_a]
        print(f"  {name:20} {f(p1)} | {f(p2)}")
    capped = [r for *_, r, c in xs if c]
    print(f"  TP2 подтянут: {f(capped)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export")
    ap.add_argument("--since", help="только сделки, созданные с этой даты (YYYY-MM-DD)")
    ap.add_argument("--band-arm", type=float, default=0.60)
    ap.add_argument("--band-give", type=float, default=0.30)
    ap.add_argument("--band-floor", type=float, default=0.40)
    args = ap.parse_args()

    data = json.load(open(args.export, encoding="utf-8"))
    items = data.get("items", data) if isinstance(data, dict) else data
    rows = [x for x in items if x.get("status") == "closed"]
    if args.since:
        rows = [x for x in rows if str(x.get("created_at")) >= args.since]
    if not rows:
        print("закрытых сделок нет")
        return
    print(f"закрытых: {len(rows)}, {min(x['created_at'] for x in rows)[:10]} — "
          f"{max(x['created_at'] for x in rows)[:10]}; NET {sum(map(net, rows)):+.2f}, "
          f"издержки {sum(map(cost, rows)):.2f}")
    section_engines(rows)
    first_ids = section_stacking(rows)
    section_first_only(rows, first_ids)
    section_band(rows, first_ids, args.band_arm, args.band_give, args.band_floor)
    section_liquidity(rows)
    section_geometry(rows)
    section_tp_reach(rows)
    section_tp_reach_market(rows)


if __name__ == "__main__":
    main()
