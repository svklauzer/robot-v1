"""Дончиан 20/10 — один движок на любой таймфрейм (#donchian-engine-2026-12-07,
#donchian-universal-2026-12-10, #donchian-live-2026-12-10).

Правило одно — в барах своего таймфрейма: close закрытого бара за каналом
ENTRY_N прошлых баров → вход по первому тику после закрытия (≈ открытие
следующего бара); стоп STOP_ATR × ATR(ATR_N) от входа; выход — close за
каналом EXIT_N против позиции, по первому тику после закрытия; пробой в
обратную сторону на выходе — разворот тем же тиком. Механика совпадает с
бэктестами (htf_trend_test, donchian_portfolio, donchian_tf_test), иначе
бумага не проверяла бы их.

Параметры под таймфрейм не подбираются: N=20 входит во все диапазоны
«типичного N» (D1/W1 20–55, H1/H4 20–40, M5/M15 10–20). Фильтры из той же
таблицы — EMA200 и ADX для H1/H4, часы ликвидности для M5/M15 — варианты
правила (VARIANTS); costcap для M5/M15 (11.12, M5 в минусе) — вход, только
если круг издержек не больше COSTCAP_R от риска: на M5 стоп 2 ATR узкий и
издержки съедают треть R и больше, на H1 — меньше десятой. Книга торгует
вариант из DONCHIAN_FILTERS для своего
таймфрейма, а в деньги вариант идёт, только если прошёл заранее заданную
проверку (services/donchian_tf_test.py). На D1 фильтры SMA200/ADX/объём
отвергнуты 07.12 — они отсекали лучшие сделки.

Фиксация прибыли (#donchian-exits-2026-12-11) — тоже варианты, заданы до
замера: tp2r — цель +2R целиком; half1r_be — половина на +1R, остаток в
безубытке и по каналу; chandelier3 — трейлинг 3 ATR от экстремума вместо
канала. Книга берёт выход из DONCHIAN_EXITS; позиция живёт с тем выходом, с
каким открыта. Цель и частичная фиксация — только бумага и dry_run: в live их
нет, на бирже они не живут.

Подбор настроек (#donchian-wfo-2026-12-16, services/donchian_wfo.py): у лонга
и шорта группы — свои канал, фильтры и выход, выбранные walk-forward; книга
торгует ими, если таймфрейм в DONCHIAN_WFO_APPLY (выше бумаги — при accept
стороны). Ступенчатый трейлинг (#donchian-atrail-2026-12-16): стоп 2 ATR,
безубыток с запасом на издержки, трейлинг с порога, сужение с +3R; стоп за
ценой разрешён и в live — стоп на бирже переставляется (donchian_live.
update_live_stop). Позиция на символ одна: сигнал другой стороны, пока
позиция открыта, пропускается (в подборе стороны считаются независимо).

Книга на таймфрейм — свой капитал, позиции, история и строка grid_state:
1d — id=3 (как до 10.12), остальные — ROW_IDS. Бумага — книги из
DONCHIAN_TIMEFRAMES; книга вне списка с открытыми позициями доводит их до
выхода без новых входов.

Исполнение — свойство позиции: paper (только учёт), dry_run (путь
live-ордера целиком, без отправки) и live (реальные ордера со стопом на
бирже). Режим новой позиции решает services/donchian_live.py: отдельное
правило перехода, конверт капитала, ячейки с доказанным перевесом.
У каждого режима свой счёт: бумага — виртуальный капитал книги, dry_run и
live — доля конверта Дончиана от капитала робота на бирже.

Тик (фоновый цикл ~20 с):
* раз в stop_check — стопы по свечам STOP_TF (5m; у книг 5m/15m — 1m) с
  прошлой проверки: касание → выход по стопу, гэп за стоп — по открытию
  свечи; у live-позиции стоп стоит на бирже, тик сверяет позицию с биржей;
* по каждому символу — новый закрытый бар (пока не закрылся следующий, его
  нет — не запрашиваем): funding лонгу за бар, выход по каналу, вход по
  пробою не позже четверти бара после закрытия (6 ч у дневки — вчерашний
  пробой не догоняем).
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone

from core.config import settings

DAY_MS = 86_400_000
BAR_5M = 300_000
BAR_1M = 60_000
TF_MS = {"5m": BAR_5M, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000,
         "1d": DAY_MS, "1w": 7 * DAY_MS}
TIMEFRAMES = ("1w", "1d", "4h", "1h", "15m", "5m")
ROW_IDS = {"1d": 3, "1w": 31, "4h": 32, "1h": 33, "15m": 34, "5m": 35}
_ROW_ID = ROW_IDS["1d"]
_LOCK = threading.RLock()

# Варианты правила (фильтры таблицы владельца 10.12) и где они допустимы.
VARIANTS = ("none", "ema200", "adx20", "liquid_hours", "costcap")
VARIANTS_BY_TF = {"1w": ("none",), "1d": ("none",),
                  "4h": ("none", "ema200", "adx20"), "1h": ("none", "ema200", "adx20"),
                  "15m": ("none", "liquid_hours", "costcap"), "5m": ("none", "liquid_hours", "costcap")}
COSTCAP_R = 0.2         # costcap: круг издержек не больше 0.2R (задано до замера, 11.12)
# Выходы (#donchian-exits-2026-12-11): одни и те же числа во всех ТФ.
EXITS = ("channel", "tp2r", "half1r_be", "chandelier3")
TP_R = 2.0              # tp2r: цель целиком на +2R (R = ширина стопа)
PARTIAL_R = 1.0         # half1r_be: половина на +1R, остаток — стоп в безубыток
PARTIAL_SHARE = 0.5
CHANDELIER_ATR = 3.0    # chandelier3: трейлинг 3 ATR от экстремума (LeBeau)
# Часы высокой ликвидности, UTC: европейский день + американская сессия.
# Заданы до замера; вход — по закрытию бара сигнала в этих часах.
LIQUID_HOURS_UTC = (12, 21)

# (#donchian-wfo-2026-12-16) Сетка подбора настроек по таймфрейму — задана до
# замера (services/donchian_wfo.py): канал входа, выход (канал N/2 со стопом
# 2 ATR или трейлинг k ATR: стоп k ATR от входа и k ATR от экстремума, обратный
# пробой — разворот), фильтры EMA по направлению, ADX ≥ порога, Choppiness <
# порога (0 — фильтр выключен). Правило 07.12 и правило из видео владельца
# 16.12 — две клетки сетки. Книга торгует выбранной клеткой, когда подбор для
# её таймфрейма включён (DONCHIAN_WFO_APPLY); выше бумаги — только при accept.
#
# (#donchian-atrail-2026-12-16, черновик владельца 16.12) Ступенчатый трейлинг
# вместо trail2/3/4, который подтягивал стоп с первого бара: стоп 2 ATR от
# входа стоит, пока цена не прошла +be R; тогда стоп — в безубыток с запасом на
# круг издержек; с +act R — трейлинг k ATR входа от экстремума; с +TIGHTEN_R —
# k сужается до tight. Пробой канала входа в обратную сторону — выход и
# разворот. Имя atB_A_K_T, числа ×10 (точка — разделитель полей клетки):
# at10_20_20_10 — безубыток +1.0R, трейлинг 2.0 ATR с +2.0R, 1.0 ATR с +3R.
# Стороны подбираются раздельно (WFO_SIDES): у лонга и шорта свои клетки и
# свои вердикты — убыточные шорты не топят лонги и наоборот.
TIGHTEN_R = 3.0
ATRAIL_EXITS = ("at10_15_15_08", "at10_20_20_10", "at15_25_25_12")
WFO_GRID = {"n": (10, 20, 55), "exit": ("channel",) + ATRAIL_EXITS,
            "ema": (0, 50, 200), "adx": (0, 20), "chop": (0, 40)}
WFO_SIDES = ("long", "short")
WFO_FOLDS = 4
WFO_GRID_ID = ("wfo-2026-12-16b:n10/20/55:channel,at10_15_15_08,at10_20_20_10,at15_25_25_12:"
               "ema0/50/200:adx0/20:chop0/40:folds4:sides")
EXIT_N_OF = {10: 5, 20: 10, 30: 15, 55: 20}
ADX_N = 14
CHOP_N = 14


def _cfg(name: str, default):
    return getattr(settings, name, default)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _split(raw) -> list[str]:
    return [s.strip() for s in str(raw or "").split(",") if s.strip()]


def _base_symbols() -> list[str]:
    return _split(_cfg("DONCHIAN_SYMBOLS", "") or _cfg("OKX_SYMBOLS", ""))


def _symbols() -> list[str]:
    """Исходные символы + расширение (#donchian-universe-2026-12-08), без дублей."""
    out = _base_symbols()
    for s in _split(_cfg("DONCHIAN_EXTRA_SYMBOLS", "")):
        if s not in out:
            out.append(s)
    return out


def _group(symbol: str) -> str:
    return "base" if symbol in _base_symbols() else "ext"


def _sides() -> tuple:
    raw = str(_cfg("DONCHIAN_SIDES", "long,short"))
    return tuple(s.strip() for s in raw.split(",") if s.strip() in ("long", "short"))


def risk_pct_for(tf: str | None) -> float:
    """Риск сделки книги, % её капитала (#donchian-risk-by-tf-2026-12-17):
    запись таймфрейма в DONCHIAN_RISK_BY_TF ("1d:1.0,4h:0.5"), иначе
    DONCHIAN_RISK_PCT. Бумага и live — одним числом. Запись с неположительным
    или нечисловым значением не действует — берётся общий риск."""
    base = float(_cfg("DONCHIAN_RISK_PCT", 1.0))
    want = str(tf or "").strip().lower()
    for part in str(_cfg("DONCHIAN_RISK_BY_TF", "") or "").split(","):
        key, sep, val = part.strip().partition(":")
        if not sep or key.strip().lower() != want:
            continue
        try:
            x = float(val)
        except ValueError:
            return base
        return x if math.isfinite(x) and x > 0 else base
    return base


def active_timeframes() -> list[str]:
    """Книги, которые торгуют (бумага и выше), в порядке TIMEFRAMES."""
    raw = _split(_cfg("DONCHIAN_TIMEFRAMES", "1d"))
    return [tf for tf in TIMEFRAMES if tf in raw]


def variant_for(tf: str) -> str:
    """Вариант правила книги из DONCHIAN_FILTERS ("4h:ema200,15m:liquid_hours").

    Вариант, недопустимый для таймфрейма, игнорируется: фильтр H1/H4 на M5 не
    проверялся и в книгу не попадает."""
    for item in _split(_cfg("DONCHIAN_FILTERS", "")):
        k, _, v = item.partition(":")
        if k.strip() == tf and v.strip() in VARIANTS_BY_TF.get(tf, ("none",)):
            return v.strip()
    return "none"


def exit_for(tf: str) -> str:
    """Выход книги из DONCHIAN_EXITS ("15m:tp2r,5m:half1r_be"); по умолчанию — канал."""
    for item in _split(_cfg("DONCHIAN_EXITS", "")):
        k, _, v = item.partition(":")
        if k.strip() == tf and v.strip() in EXITS:
            return v.strip()
    return "channel"


def cell_key(variant: str, entry: str = "close", exit_kind: str = "channel") -> str:
    """Имя ячейки проверки: фильтр [+ вход] [+ выход]. Правило 07.12 (вход по
    закрытию, выход по каналу) — просто имя фильтра, как в прежних вердиктах."""
    parts = [variant or "none"]
    if entry and entry != "close":
        parts.append(entry)
    if exit_kind and exit_kind != "channel":
        parts.append(exit_kind)
    return "+".join(parts)


def rule_params() -> dict:
    """Опознание правила: вердикт проверки относится ровно к этим числам."""
    return {"entry_n": int(_cfg("DONCHIAN_ENTRY_N", 20)), "exit_n": int(_cfg("DONCHIAN_EXIT_N", 10)),
            "atr_n": int(_cfg("DONCHIAN_ATR_N", 20)), "stop_atr": float(_cfg("DONCHIAN_STOP_ATR", 2.0))}


def exit_params(exit_kind: str) -> dict:
    if exit_kind == "tp2r":
        return {"tp_r": TP_R}
    if exit_kind == "half1r_be":
        return {"partial_r": PARTIAL_R, "partial_share": PARTIAL_SHARE}
    if exit_kind == "chandelier3":
        return {"chandelier_atr": CHANDELIER_ATR}
    return {}


def cell_rule(key: str) -> dict:
    """Опознание ячейки: правило и числа её выхода. У ячеек с выходом по
    каналу — только правило, как в вердиктах до 11.12. У подбора (wfo) — сетка:
    вердикт относится к процедуре подбора с этой сеткой."""
    rule = rule_params()
    if key in ("wfo_long", "wfo_short"):
        return {**rule, "wfo": WFO_GRID_ID, "side": key[4:]}
    if key == "wfo":
        return {**rule, "wfo": WFO_GRID_ID}
    for part in str(key or "").split("+")[1:]:
        if part in EXITS and part != "channel":
            rule = {**rule, "exit": part, **exit_params(part)}
    return rule


def params_key(p: dict) -> str:
    """Клетка сетки подбора: n20.trail3.ema50.adx20.chop40."""
    return f"n{int(p['n'])}.{p['exit']}.ema{int(p['ema'])}.adx{int(p['adx'])}.chop{int(p['chop'])}"


def parse_params(key) -> dict | None:
    try:
        n, ex, e, a, c = str(key).split(".")
        p = {"n": int(n[1:]), "exit": ex, "ema": int(e[3:]), "adx": int(a[3:]), "chop": int(c[4:])}
    except (ValueError, TypeError):
        return None
    if not (n.startswith("n") and e.startswith("ema") and a.startswith("adx") and c.startswith("chop")):
        return None
    if p["n"] < 2 or not (ex == "channel" or is_trailing_exit(ex)):
        return None
    return p


def trail_mult(exit_kind) -> float | None:
    """Множитель ATR трейлинга: chandelier3 — 3 (стоп 2 ATR), trailK — K (стоп
    тоже K ATR); выход по каналу и фиксация прибыли — None."""
    k = str(exit_kind or "")
    if k == "chandelier3":
        return CHANDELIER_ATR
    if k.startswith("trail") and k[5:].isdigit() and int(k[5:]) > 0:
        return float(k[5:])
    return None


def parse_atrail(exit_kind) -> dict | None:
    """Ступенчатый трейлинг atB_A_K_T (числа ×10) → его числа; иначе None."""
    k = str(exit_kind or "")
    if not k.startswith("at"):
        return None
    parts = k[2:].split("_")
    if len(parts) != 4 or not all(x.isdigit() for x in parts):
        return None
    be, act, kk, tight = (int(x) / 10.0 for x in parts)
    if act <= 0 or kk <= 0 or tight <= 0:
        return None
    return {"be_r": be, "act_r": act, "k": kk, "tight_k": tight, "tight_r": TIGHTEN_R}


def is_trailing_exit(exit_kind) -> bool:
    """Выход стопом за ценой (трейлинг k ATR, chandelier3, ступенчатый) — у
    таких канал не выход, пробой в обратную сторону — разворот."""
    return trail_mult(exit_kind) is not None or parse_atrail(exit_kind) is not None


def live_exit_ok(exit_kind) -> bool:
    """Выход, который умеет live: канал или стоп за ценой (стоп на бирже
    переставляется, donchian_live.update_live_stop). Цель и частичная фиксация
    живут только в тике книги — в live их нет."""
    k = str(exit_kind or "channel")
    return k == "channel" or is_trailing_exit(k)


def exit_n_of(n: int) -> int:
    """Канал выхода к каналу входа — как у соседей проверки (10/5, 20/10, 55/20)."""
    return EXIT_N_OF.get(int(n), max(2, int(n) // 2))


def chop(bars: list, n: int = CHOP_N) -> list[float | None]:
    """Choppiness Index (Dreiss): 100·log10(ΣTR за n / (max high − min low за n)) / log10(n).
    Значение бара i — по барам i−n+1…i; ниже ~38 — тренд, выше ~62 — боковик."""
    out: list[float | None] = [None] * len(bars)
    if n < 2 or len(bars) <= n:
        return out
    hs = [float(b[2]) for b in bars]
    ls = [float(b[3]) for b in bars]
    trs = [hs[0] - ls[0]]
    for i in range(1, len(bars)):
        pc = float(bars[i - 1][4])
        trs.append(max(hs[i] - ls[i], abs(hs[i] - pc), abs(ls[i] - pc)))
    log_n = math.log10(n)
    s = sum(trs[1:n + 1])
    for i in range(n, len(bars)):
        if i > n:
            s += trs[i] - trs[i - n]
        rng = max(hs[i - n + 1:i + 1]) - min(ls[i - n + 1:i + 1])
        out[i] = 100.0 * math.log10(s / rng) / log_n if rng > 0 and s > 0 else None
    return out


def params_bars_needed(p: dict) -> int:
    need = int(p["n"]) + 30
    if p.get("ema"):
        need = max(need, 3 * int(p["ema"]))
    if p.get("adx"):
        need = max(need, 200)
    if p.get("chop"):
        need = max(need, CHOP_N + 30)
    return need


def params_indicators(bars: list, p: dict) -> dict:
    from services.vol_trend_test import ema

    closes = [float(b[4]) for b in bars]
    ind: dict = {"close": closes}
    if p.get("ema"):
        ind[f"ema{int(p['ema'])}"] = ema(closes, int(p["ema"]))
    if p.get("adx"):
        from services.donchian_portfolio import adx

        ind["adx"] = adx(bars, ADX_N)
    if p.get("chop"):
        ind["chop"] = chop(bars, CHOP_N)
    return ind


def params_pass(p: dict, ind: dict, i: int, side: str) -> bool:
    """Фильтры клетки на ЗАКРЫТОМ баре сигнала i. Индикатора ещё нет — не
    пропускает (как у вариантов): вход без фильтра — другая клетка."""
    if p.get("ema"):
        v = ind[f"ema{int(p['ema'])}"][i]
        cl = ind["close"][i]
        if v is None or not (cl > v if side == "long" else cl < v):
            return False
    if p.get("adx"):
        v = ind["adx"][i]
        if v is None or v < float(p["adx"]):
            return False
    if p.get("chop"):
        v = ind["chop"][i]
        if v is None or v >= float(p["chop"]):
            return False
    return True


def last_breakout(bars: list, n: int) -> str | None:
    """Пробой канала n на последнем закрытом баре (как daily_signal)."""
    if len(bars) < n + 1:
        return None
    i = len(bars) - 1
    cl = float(bars[i][4])
    if cl > max(float(b[2]) for b in bars[i - n:i]):
        return "long"
    if cl < min(float(b[3]) for b in bars[i - n:i]):
        return "short"
    return None


def channel_exit_now(bars: list, side: str, m: int) -> bool:
    """Закрытие последнего бара за каналом выхода m против позиции."""
    if len(bars) < m + 1:
        return False
    i = len(bars) - 1
    cl = float(bars[i][4])
    if side == "long":
        return cl < min(float(b[3]) for b in bars[i - m:i])
    return cl > max(float(b[2]) for b in bars[i - m:i])


def stop_tf(tf: str) -> str:
    return "1m" if TF_MS[tf] <= TF_MS["15m"] else "5m"


def _stop_bar_ms(tf: str) -> int:
    return BAR_1M if stop_tf(tf) == "1m" else BAR_5M


# ── сигнал по закрытым барам (чистые функции) ───────────────────────────────

def _atr(bars: list, n: int) -> float | None:
    """ATR по Уайлдеру на последнем баре (тот же расчёт, что в бэктесте)."""
    from services.vol_trend_test import atr

    a = atr(bars, n)
    return a[-1] if a else None


def daily_signal(bars: list, *, entry_n: int, exit_n: int, atr_n: int) -> dict:
    """Сигналы по ПОСЛЕДНЕМУ закрытому бару любого таймфрейма: пробой канала
    entry_n, выход по каналу exit_n, ATR и уровни каналов на следующий бар.
    (Имя историческое: первой была дневная книга.)"""
    if len(bars) < max(entry_n, exit_n, atr_n) + 2:
        return {"ready": False, "bars": len(bars)}
    i = len(bars) - 1
    cl = float(bars[i][4])
    hi_e = max(float(b[2]) for b in bars[i - entry_n:i])
    lo_e = min(float(b[3]) for b in bars[i - entry_n:i])
    hi_x = max(float(b[2]) for b in bars[i - exit_n:i])
    lo_x = min(float(b[3]) for b in bars[i - exit_n:i])
    breakout = "long" if cl > hi_e else "short" if cl < lo_e else None
    return {
        "ready": True, "bar_ts": int(bars[i][0]), "close": cl, "breakout": breakout,
        "exit_long": cl < lo_x, "exit_short": cl > hi_x, "atr": _atr(bars, atr_n),
        # уровни на следующий бар: канал считается с текущим баром
        "next_entry_high": max(float(b[2]) for b in bars[i - entry_n + 1:i + 1]),
        "next_entry_low": min(float(b[3]) for b in bars[i - entry_n + 1:i + 1]),
        "next_exit_high": max(float(b[2]) for b in bars[i - exit_n + 1:i + 1]),
        "next_exit_low": min(float(b[3]) for b in bars[i - exit_n + 1:i + 1]),
    }


bar_signal = daily_signal


def variant_bars_needed(variant: str) -> int:
    """Сколько закрытых баров нужно варианту, чтобы индикатор не зависел от
    начала окна: EMA200 — тройной период, ADX — сглаживание Уайлдера."""
    return {"ema200": 600, "adx20": 200}.get(variant, 0)


def variant_indicators(bars: list, variant: str) -> dict:
    if variant == "ema200":
        from services.vol_trend_test import ema

        closes = [float(b[4]) for b in bars]
        return {"close": closes, "ema200": ema(closes, 200)}
    if variant == "adx20":
        from services.donchian_portfolio import adx

        return {"adx": adx(bars, 14)}
    if variant == "costcap":
        from services.vol_trend_test import atr

        return {"atr": atr(bars, int(rule_params()["atr_n"])), "close": [float(b[4]) for b in bars]}
    return {}


def variant_pass(variant: str, ind: dict, bars: list, i: int, side: str, tf_ms: int,
                 cost_pct: float | None = None) -> bool:
    """Пропускает ли вариант пробой на ЗАКРЫТОМ баре i. Индикатора ещё нет
    (истории меньше окна) — не пропускает: вход без фильтра — другой вариант.
    cost_pct — круг издержек символа в % (нужен costcap)."""
    if variant in (None, "", "none"):
        return True
    if variant == "ema200":
        v = ind["ema200"][i]
        cl = ind["close"][i]
        return v is not None and (cl > v if side == "long" else cl < v)
    if variant == "adx20":
        v = ind["adx"][i]
        return v is not None and v >= 20.0
    if variant == "liquid_hours":
        hour = datetime.fromtimestamp((int(bars[i][0]) + int(tf_ms)) / 1000, tz=timezone.utc).hour
        return LIQUID_HOURS_UTC[0] <= hour < LIQUID_HOURS_UTC[1]
    if variant == "costcap":
        a, cl = ind["atr"][i], ind["close"][i]
        if a is None or not cl or cost_pct is None:
            return False
        risk_pct = float(rule_params()["stop_atr"]) * a / cl * 100
        return risk_pct > 0 and float(cost_pct) / risk_pct <= COSTCAP_R
    raise ValueError(f"unknown variant: {variant}")


# ── книга ───────────────────────────────────────────────────────────────────

def _empty_live_state() -> dict:
    return {"halt": None, "order_failures": 0, "dry_run": [], "gaps": [],
            "peak": None, "start_capital": None, "stale_stops": [],
            "last_mode": None, "last_blockers": [],
            "ledgers": {"dry_run": {"realized": 0.0, "funding": 0.0, "closed": 0},
                        "live": {"realized": 0.0, "funding": 0.0, "closed": 0, "fees": 0.0}}}


def _trade_row(rec: dict):
    from models.donchian_trade import DonchianTrade

    def num(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    return DonchianTrade(tf=str(rec.get("tf") or "1d"), symbol=str(rec.get("symbol") or "?"),
                         side=str(rec.get("side") or "?"), mode=str(rec.get("mode") or "paper"),
                         reason=(str(rec["reason"])[:40] if rec.get("reason") is not None else None),
                         opened_at=(str(rec["opened_at"])[:40] if rec.get("opened_at") else None),
                         closed_at=str(rec.get("closed_at") or _now_iso())[:40],
                         r=num(rec.get("r")), pnl_usdt=num(rec.get("pnl_usdt")), record=dict(rec))


def archive(tf: str, mode: str | None = None) -> list[dict] | None:
    """(#donchian-review-2026-12-28) Все закрытые сделки книги из donchian_trades
    по порядку закрытия. None — архив недоступен (нет БД или таблицы)."""
    try:
        from core.db import SessionLocal
        from models.donchian_trade import DonchianTrade

        db = SessionLocal()
        try:
            q = db.query(DonchianTrade).filter(DonchianTrade.tf == tf)
            if mode:
                q = q.filter(DonchianTrade.mode == mode)
            return [{**dict(row.record or {}), "archive_id": row.id} for row in q.order_by(DonchianTrade.id).all()]
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        return None


class DonchianBook:
    """Книга Дончиана на одном таймфрейме: состояние в памяти, источник
    правды — строка БД."""

    def __init__(self, tf: str = "1d", market=None):
        if tf not in TF_MS:
            raise ValueError(f"unknown timeframe: {tf}")
        self.tf = tf
        self.tf_ms = TF_MS[tf]
        self.row_id = ROW_IDS[tf]
        self.market = market
        self.auto = bool(_cfg("DONCHIAN_AUTO_START", True))
        self.equity_start = float(_cfg("DONCHIAN_START_EQUITY_USDT", 0) or _cfg("RISK_EQUITY_USDT", 300.0))
        self.realized = 0.0
        self.funding_paid = 0.0
        self.positions: dict[str, dict] = {}
        self.last_bar: dict[str, int] = {}
        self.watch: dict[str, dict] = {}
        self.history: list[dict] = []
        self.skipped: list[dict] = []
        self.last_stop_check = 0.0
        self.bad_until: dict[str, int] = {}   # символ без данных: пауза (мс)
        self.validation: dict = {}            # вердикты проверки по группам и вариантам
        self.wfo: dict = {}                   # подбор настроек по группам (donchian_wfo)
        self.live_state: dict = _empty_live_state()
        self._alerts: list[dict] = []
        self._load()

    @property
    def variant(self) -> str:
        return variant_for(self.tf)

    @property
    def exit_kind(self) -> str:
        return exit_for(self.tf)

    @property
    def cell_key(self) -> str:
        """Ячейка проверки, которой торгует книга (вердикт ищется по ней)."""
        return cell_key(self.variant, "close", self.exit_kind)

    def wfo_applied(self) -> bool:
        return self.tf in _split(_cfg("DONCHIAN_WFO_APPLY", ""))

    def params_for(self, group: str, side: str) -> dict | None:
        """Настройки подбора для группы монет и стороны (#donchian-wfo-2026-12-16,
        стороны раздельно — 16.12 вечер): книга торгует ими, когда подбор включён
        для её таймфрейма (DONCHIAN_WFO_APPLY). Где таймфрейм настроен выше
        бумаги (dry_run/live) — только при accept подбора этой стороны и выходе,
        который умеет live; иначе — правило 07.12 и его вердикт."""
        return self._params_and_reason(group, side)[0]

    def params_reason(self, group: str, side: str) -> str:
        return self._params_and_reason(group, side)[1]

    def _params_and_reason(self, group: str, side: str) -> tuple[dict | None, str]:
        if not self.wfo_applied():
            return None, f"подбор не включён для {self.tf} (DONCHIAN_WFO_APPLY)"
        w = (self.wfo or {}).get(group) or {}
        if not w:
            return None, f"подбора ещё не было — /analytics/donchian-wfo?tf={self.tf}&refresh=true"
        if w.get("grid") != WFO_GRID_ID:
            return None, "сетка подбора изменилась — нужен новый прогон"
        ws = ((w.get("sides") or {}).get(side)) or {}
        p = parse_params(ws.get("selected"))
        if p is None:
            return None, "подбор не нашёл клетки с достаточным числом сделок"
        from services import donchian_live as dl

        if dl.configured_mode(self.tf) != "paper":
            if ws.get("verdict") != "accept":
                return None, (f"{self.tf} настроен выше бумаги — нужен accept подбора "
                              f"(сейчас {ws.get('verdict') or '—'}), торгуется правило 07.12")
            if not live_exit_ok(p["exit"]):
                return None, (f"accept, но выход {p['exit']} в live не поддержан — "
                              f"торгуется правило 07.12")
        return p, "торгуются настройки подбора"

    def cell_key_for(self, group: str, side: str) -> str:
        """Ячейка проверки, по вердикту которой сторона группы идёт выше бумаги."""
        return f"wfo_{side}" if self.params_for(group, side) else self.cell_key

    def exit_kind_for(self, group: str, side: str) -> str:
        p = self.params_for(group, side)
        return p["exit"] if p else self.exit_kind

    # ── персист ─────────────────────────────────────────────────────────────
    def _blob(self) -> dict:
        return {"tf": self.tf, "equity_start": self.equity_start, "realized": self.realized,
                "funding_paid": self.funding_paid, "positions": self.positions,
                "last_bar": self.last_bar, "watch": self.watch, "skipped": self.skipped[-100:],
                "last_stop_check": self.last_stop_check, "validation": self.validation,
                "wfo": self.wfo, "live": self.live_state}

    def _load(self):
        try:
            from core.db import SessionLocal
            from models.grid_state import GridState as Row

            db = SessionLocal()
            try:
                row = db.get(Row, self.row_id)
                if row is not None:
                    self.auto = bool(row.enabled)
                    b = dict(row.cycles or {})
                    self.equity_start = float(b.get("equity_start", self.equity_start))
                    self.realized = float(b.get("realized", 0.0))
                    self.funding_paid = float(b.get("funding_paid", 0.0))
                    self.positions = dict(b.get("positions") or {})
                    self.last_bar = {k: int(v) for k, v in (b.get("last_bar") or {}).items()}
                    self.watch = dict(b.get("watch") or {})
                    self.skipped = list(b.get("skipped") or [])
                    self.last_stop_check = float(b.get("last_stop_check", 0.0))
                    self.validation = dict(b.get("validation") or {})
                    self.wfo = dict(b.get("wfo") or {})
                    self.live_state = _merge_live_state(b.get("live"))
                    self.history = list(row.history or [])[-500:]
            finally:
                db.close()
            self._backfill_archive()
        except Exception:  # noqa: BLE001 — нет БД: пустое состояние
            pass

    def _save(self):
        try:
            from core.db import SessionLocal
            from models.grid_state import GridState as Row

            db = SessionLocal()
            try:
                row = db.get(Row, self.row_id)
                if row is None:
                    row = Row(id=self.row_id)
                    db.add(row)
                row.enabled = bool(self.auto)
                row.cycles = self._blob()
                row.history = list(self.history[-500:])
                row.realized_pnl = round(self.realized, 8)
                row.closed_count = len(self.history)
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001 — сбой записи не роняет тик
            pass

    # ── рынок ───────────────────────────────────────────────────────────────
    def _mkt(self):
        if self.market is None:
            from services.market_data import MarketDataService

            self.market = MarketDataService()
        return self.market

    def _price(self, symbol: str) -> float:
        # Тикер без 200 свечей: snapshot() тянет и их, а книге нужна одна цена.
        mkt = self._mkt()
        light = getattr(mkt, "ticker_snapshot", None)
        snap = light(symbol) if callable(light) else mkt.snapshot(symbol)
        return float(snap["last"])

    def _bars_needed(self) -> int:
        base = int(_cfg("DONCHIAN_ENTRY_N", 20)) + int(_cfg("DONCHIAN_ATR_N", 20)) + 10
        need = max(base, variant_bars_needed(self.variant))
        for g in ("base", "ext"):
            for sd in WFO_SIDES:
                p = self.params_for(g, sd)
                if p:
                    need = max(need, params_bars_needed(p))
        # позиции живут со своим каналом — его должно хватать и после смены настроек
        for pos in self.positions.values():
            need = max(need, int(pos.get("n") or 0) + 10, int(pos.get("exit_n") or 0) + 10)
        return need

    def _closed_bars(self, symbol: str, now_ms: int) -> list:
        """Закрытые бары таймфрейма книги, с подкачкой страниц для длинных
        окон (EMA200 — 600 баров при странице биржи в 100–300)."""
        tf = self.tf_ms
        need = self._bars_needed()
        cursor = now_ms - (need + 5) * tf
        got: dict[int, list] = {}
        for _ in range(10):
            batch = self._mkt().ohlcv_since(symbol, self.tf, cursor, min(need + 10, 300)) or []
            batch = [b for b in batch if int(b[0]) >= cursor]
            if not batch:
                break
            for b in batch:
                got[int(b[0])] = b
            nxt = int(batch[-1][0]) + tf
            if nxt <= cursor or nxt >= now_ms or len(batch) < 50:
                break
            cursor = nxt
        return [got[k] for k in sorted(got) if k + tf <= now_ms]

    @staticmethod
    def _cost_pct(symbol: str) -> float:
        from services import tp_reachability

        return float(tp_reachability.round_trip_cost_pct(symbol))

    def _pause_ms(self) -> int:
        """Пауза символа без данных: 6 ч у дневки, у младших ТФ короче."""
        return int(min(6 * 3_600_000, max(4 * self.tf_ms, 900_000)))

    # ── счёт ────────────────────────────────────────────────────────────────
    @staticmethod
    def _mode(p: dict) -> str:
        return str(p.get("mode") or "paper")

    def _unrealized(self, prices: dict[str, float], mode: str = "paper") -> float:
        tot = 0.0
        for sym, p in self.positions.items():
            if self._mode(p) != mode:
                continue
            px = prices.get(sym, p.get("mark", p["entry"]))
            mv = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
            tot += p["notional"] * mv
        return tot

    def equity(self, prices: dict[str, float] | None = None) -> float:
        """Виртуальный капитал бумажной книги."""
        return self.equity_start + self.realized + self._unrealized(prices or {}, "paper")

    def _skip(self, symbol: str, side: str, reason: str, **extra) -> None:
        self.skipped.append({"symbol": symbol, "side": side, "reason": reason, "at": _now_iso(), **extra})

    def _alert(self, title: str, body: str) -> None:
        self._alerts.append({"title": title, "body": body})

    def _ledger(self, mode: str) -> dict:
        return self.live_state["ledgers"].setdefault(mode, {"realized": 0.0, "funding": 0.0, "closed": 0})

    def _open(self, symbol: str, side: str, price: float, atr_val: float, bar_ts: int, prices: dict,
              now_ms: int | None = None, params: dict | None = None) -> dict | None:
        """Вход по пробою. Режим — от правила перехода (donchian_live). Не
        вышло исполнить выше бумаги (капитал не прочитан, биржа отклонила бы,
        конверт полон, ордер не прошёл) — сделка остаётся на бумаге: запись
        стратегии не теряет сделок из-за исполнения, а причина видна в
        skipped и в доказательствах dry_run."""
        from services import donchian_live as dl

        mode = dl.entry_mode(self, symbol, side)
        pos = self._try_open(symbol, side, price, atr_val, bar_ts, prices, now_ms, mode, params)
        if pos is None and mode != "paper":
            pos = self._try_open(symbol, side, price, atr_val, bar_ts, prices, now_ms, "paper", params)
        if pos is not None and pos.get("unprotected"):
            # Стоп на бирже не встал и после повтора: позиция без защиты на
            # недели недопустима — выходим сразу, книгу останавливаем.
            dl.halt(self, "stop_order_failed", f"{symbol}: стоп на бирже не поставлен")
            self._close(symbol, price, "stop_order_failed")
            return None
        return pos

    def _try_open(self, symbol: str, side: str, price: float, atr_val: float, bar_ts: int, prices: dict,
                  now_ms: int | None, mode: str, params: dict | None = None) -> dict | None:
        from services import donchian_live as dl

        risk_pct = risk_pct_for(self.tf) / 100.0
        exit_kind = params["exit"] if params else self.exit_kind
        k_trail = trail_mult(exit_kind) if params and parse_atrail(exit_kind) is None else None
        # трейлинг k ATR из подбора: стоп от входа тоже k ATR (как в бэктесте
        # сетки); у ступенчатого и канала — DONCHIAN_STOP_ATR
        stop_dist = (k_trail if k_trail is not None else float(_cfg("DONCHIAN_STOP_ATR", 2.0))) * atr_val
        if stop_dist <= 0 or price <= 0:
            return None
        cap, cap_info = dl.sizing_capital(self, mode, prices)
        if not cap or cap <= 0:
            self._skip(symbol, side, "capital_unavailable", mode=mode, **cap_info)
            if mode == "dry_run":
                dl.record_dry_run(self, {"kind": "entry", "tf": self.tf, "symbol": symbol, "side": side,
                                         "would_reject": "capital_unavailable",
                                         "sizing_source": cap_info.get("source")})
            return None
        risk_usd = risk_pct * cap
        notional = risk_usd / (stop_dist / price)
        gross = sum(p["notional"] for p in self.positions.values() if self._mode(p) == mode)
        lev = float(_cfg("DONCHIAN_MAX_LEVERAGE", 10.0))
        if gross + notional > lev * cap:
            self._skip(symbol, side, "max_leverage", notional=round(notional, 4), mode=mode)
            return None
        stop = price - stop_dist if side == "long" else price + stop_dist
        now_ms = int(now_ms or time.time() * 1000)
        bar = _stop_bar_ms(self.tf)
        pos = {"symbol": symbol, "side": side, "entry": price, "stop": stop, "notional": notional,
               "qty": notional / price, "risk_usd": risk_usd, "equity_at_entry": cap,
               "opened_at": _now_iso(), "signal_bar_ts": bar_ts, "atr": atr_val,
               "stop_pct": round(stop_dist / price * 100, 4), "stop_dist": stop_dist,
               "funding_usd": 0.0, "mark": price, "group": _group(symbol),
               "mode": mode, "tf": self.tf, "variant": "wfo" if params else self.variant, "ref_entry": price,
               "exit_kind": exit_kind if (mode != "live" or live_exit_ok(exit_kind)) else "channel",
               # канал позиции: выход и разворот считаются по нему и после смены настроек
               "n": int(params["n"]) if params else int(_cfg("DONCHIAN_ENTRY_N", 20)),
               "exit_n": exit_n_of(params["n"]) if params else int(_cfg("DONCHIAN_EXIT_N", 10)),
               "params": params_key(params) if params else None,
               "sizing_source": cap_info.get("source"),
               # издержки круга в R на входе — видно, сколько R съедает комиссия
               "cost_r": round(self._cost_pct(symbol) / (stop_dist / price * 100), 4),
               # Стопы проверяются со свечи, в которой случился вход: свечи до
               # входа не про эту позицию (прежде брались последние 10 минут).
               "stop_checked_ms": now_ms // bar * bar}
        if mode != "paper":
            res = dl.execute_open(self, pos, cap)
            if not res.get("ok"):
                self._skip(symbol, side, res.get("reason") or "order_failed", mode=mode,
                           detail=str(res.get("error") or "")[:200])
                return None
            pos.update(res.get("position") or {})
        self._arm_exit(pos)
        self.positions[symbol] = pos
        return pos

    @staticmethod
    def _arm_exit(p: dict) -> None:
        """Уровни фиксации прибыли от фактического входа и ширины стопа."""
        sign = 1.0 if p["side"] == "long" else -1.0
        dist = float(p.get("stop_dist") or abs(p["entry"] - p["stop"]))
        kind = p.get("exit_kind") or "channel"
        if kind == "tp2r":
            p["tp"] = p["entry"] + sign * TP_R * dist
        elif kind == "half1r_be":
            p["p1"] = p["entry"] + sign * PARTIAL_R * dist
        elif parse_atrail(kind) is not None:
            p["extreme"] = p["entry"]
            p["atrail"] = parse_atrail(kind)
            p["be_done"] = False
            p["trail_active"] = False
        elif trail_mult(kind) is not None:
            p["extreme"] = p["entry"]
            p["trail_dist"] = trail_mult(kind) * float(p.get("atr") or dist / 2.0)

    def _step_atrail(self, p: dict, h: float, l: float) -> None:
        """Ступенчатый трейлинг по свече: экстремум, безубыток с запасом на
        издержки на +be R, трейлинг k ATR входа с +act R, сужение до tight с
        +TIGHTEN_R. Стоп только подтягивается. Та же механика по барам — в
        donchian_wfo.SymbolData._simulate."""
        cfg = p["atrail"]
        long_ = p["side"] == "long"
        sign = 1.0 if long_ else -1.0
        dist = float(p.get("stop_dist") or abs(p["entry"] - p["stop"]))
        atr_val = float(p.get("atr") or dist / 2.0)
        ext = float(p.get("extreme") or p["entry"])
        p["extreme"] = max(ext, h) if long_ else min(ext, l)
        max_r = (p["extreme"] - p["entry"]) * sign / dist if dist > 0 else 0.0
        new = p["stop"]
        if cfg.get("be_r", 0) > 0 and not p.get("be_done") and max_r >= cfg["be_r"]:
            be = p["entry"] + sign * p["entry"] * self._cost_pct(p["symbol"]) / 100.0
            new = max(new, be) if long_ else min(new, be)
            p["be_done"] = True
        if max_r >= cfg["act_r"]:
            p["trail_active"] = True
            k = cfg["tight_k"] if max_r >= cfg.get("tight_r", TIGHTEN_R) else cfg["k"]
            tr = p["extreme"] - sign * k * atr_val
            new = max(new, tr) if long_ else min(new, tr)
        if (new > p["stop"]) if long_ else (new < p["stop"]):
            p["stop"], p["trailed"] = new, True

    def _take_partial(self, symbol: str, px: float) -> dict:
        """half1r_be: половина позиции закрывается на +1R, стоп остатка — в
        безубыток. Результат половины — в счёт сразу, в запись сделки — при
        закрытии остатка (R — от исходного риска)."""
        p = self.positions[symbol]
        share = PARTIAL_SHARE
        part = p["notional"] * share
        mv = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
        part_cost = part * self._cost_pct(symbol) / 100
        pnl = part * mv - part_cost
        p["partial_cost"] = float(p.get("partial_cost", 0.0)) + part_cost
        mode = self._mode(p)
        if mode == "paper":
            self.realized += pnl
        else:
            led = self._ledger(mode)
            led["realized"] = float(led.get("realized", 0.0)) + pnl
        p["partial_pnl"] = float(p.get("partial_pnl", 0.0)) + pnl
        p["notional"] = p["notional"] - part
        p["qty"] = float(p.get("qty") or 0.0) * (1.0 - share)
        p["partial"] = {"px": px, "share": share, "pnl": round(pnl, 6), "at": _now_iso()}
        p["stop"] = max(p["stop"], p["entry"]) if p["side"] == "long" else min(p["stop"], p["entry"])
        p["p1"] = None
        return p["partial"]

    def _close(self, symbol: str, price: float, reason: str, fill: dict | None = None) -> dict | None:
        """Закрыть позицию книги. У dry_run/live сначала путь ордера:
        live-ордер не исполнился — позиция остаётся (pending_exit), выход
        повторится при следующей проверке стопов."""
        p = self.positions[symbol]
        mode = self._mode(p)
        if mode != "paper" and fill is None:
            from services import donchian_live as dl

            fill = dl.execute_close(self, p, price, reason)
            if not fill.get("ok"):
                prev = p.get("pending_exit") or {}
                p["pending_exit"] = {"reason": reason, "since": prev.get("since") or _now_iso(),
                                     "error": str(fill.get("error") or "")[:200]}
                return None
        self.positions.pop(symbol)
        fill = fill or {}
        exit_px = float(fill.get("exit") or price)
        model_exit = float(fill.get("model_exit") or price)
        cost_pct = self._cost_pct(symbol)
        funding = float(p.get("funding_usd", 0.0))
        r_model = None
        fee_in = fee_out = None
        if mode == "live":
            qty = float(p["qty"])
            sign = 1.0 if p["side"] == "long" else -1.0
            gross = qty * (exit_px - p["entry"]) * sign
            fee_out = fill.get("fee")
            if fee_out is None:
                fee_out = qty * exit_px * cost_pct / 100 / 2
            fee_in = p.get("fee_in")
            if fee_in is None:
                fee_in = qty * p["entry"] * cost_pct / 100 / 2
            cost = float(fee_in) + float(fee_out)
            # бумажный двойник: вход и выход по ценам решения, издержки — модель
            ref_entry = float(p.get("ref_entry") or p["entry"])
            n_ref = qty * ref_entry
            mv_ref = (model_exit - ref_entry) / ref_entry * sign
            risk_ref = qty * float(p.get("stop_dist") or abs(p["entry"] - p["stop"]))
            if risk_ref:
                r_model = (n_ref * mv_ref - n_ref * cost_pct / 100 - funding) / risk_ref
        else:
            mv = (exit_px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - exit_px) / p["entry"]
            gross = p["notional"] * mv
            cost = p["notional"] * cost_pct / 100
        pnl_rest = gross - cost
        if mode == "paper":
            self.realized += pnl_rest
        else:
            led = self._ledger(mode)
            led["realized"] = float(led.get("realized", 0.0)) + pnl_rest
            led["closed"] = int(led.get("closed", 0)) + 1
            if mode == "live":
                led["fees"] = float(led.get("fees", 0.0)) + cost
        # уже зафиксированная часть (half1r_be; у live — частичное исполнение
        # выхода) в счёт ушла раньше, в запись сделки — сейчас
        pnl = pnl_rest + float(p.get("partial_pnl", 0.0))
        r = round((pnl - funding) / p["risk_usd"], 4) if p["risk_usd"] else None
        rec = {**{k: p[k] for k in ("symbol", "side", "entry", "stop", "notional", "risk_usd", "opened_at",
                                    "stop_pct")},
               "exit": exit_px, "closed_at": _now_iso(), "reason": reason,
               "pnl_usdt": round(pnl - funding, 6), "funding_usdt": round(funding, 6),
               "cost_usdt": round(cost + float(p.get("partial_cost", 0.0)), 6),
               "group": p.get("group") or _group(symbol),
               "r": r, "mode": mode, "tf": self.tf, "variant": p.get("variant") or "none",
               "exit_kind": p.get("exit_kind") or "channel"}
        if p.get("partial"):
            rec["partial"] = p["partial"]
        # (#donchian-review-2026-12-28) для разбора цен выхода: исходная ширина
        # стопа (stop в записи — стоп на момент выхода, после подтяжек), бар
        # сигнала, ATR входа, канал позиции и уровень выхода по каналу
        for k in ("stop_dist", "signal_bar_ts", "atr", "params", "n", "exit_n", "exit_level", "cost_r",
                  "extreme", "be_done", "trail_active"):
            if p.get(k) is not None:
                rec[k] = p[k]
        if mode != "paper":
            rec.update({"qty": p.get("qty"), "ref_entry": p.get("ref_entry"), "model_exit": model_exit,
                        "sizing_source": p.get("sizing_source"), "equity_at_entry": p.get("equity_at_entry")})
        if mode == "live":
            rec["r_model"] = round(r_model, 4) if r_model is not None else None
            rec["exit_source"] = fill.get("source")
            rec["fee_in"] = round(float(fee_in), 8) if fee_in is not None else None
            rec["fee_out"] = round(float(fee_out), 8) if fee_out is not None else None
            if r is not None and r_model is not None:
                gaps = list(self.live_state.get("gaps") or [])
                gaps.append(round(r - r_model, 4))
                self.live_state["gaps"] = gaps[-200:]
        self.history.append(rec)
        self._archive(rec)
        return rec

    def _archive(self, rec: dict) -> None:
        """(#donchian-review-2026-12-28) Сделка — строкой в donchian_trades: один
        раз при закрытии, не переписывается (строка книги держит последние 500).
        Сбой записи не роняет закрытие — считается в archive_errors."""
        try:
            from core.db import SessionLocal

            db = SessionLocal()
            try:
                db.add(_trade_row(rec))
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            self.archive_errors = int(getattr(self, "archive_errors", 0)) + 1

    def _backfill_archive(self) -> None:
        """Пустой архив ТФ — заполнить сохранённой историей книги (один раз)."""
        if not self.history:
            return
        try:
            from core.db import SessionLocal
            from models.donchian_trade import DonchianTrade

            db = SessionLocal()
            try:
                if db.query(DonchianTrade.id).filter(DonchianTrade.tf == self.tf).first() is None:
                    db.add_all([_trade_row({**h, "tf": h.get("tf") or self.tf}) for h in self.history])
                    db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            self.archive_errors = int(getattr(self, "archive_errors", 0)) + 1

    def export(self) -> dict:
        """(#donchian-review-2026-12-28) Всё для разбора книги: история сделок
        (архив; если в нём меньше, чем в памяти, — память), позиции целиком,
        пропуски входов, состояние live, вердикты и настройки подбора."""
        arch = archive(self.tf)
        with _LOCK:
            hist = list(self.history)
            use_archive = arch is not None and len(arch) >= len(hist)
            return {
                "tf": self.tf, "variant": self.variant, "cell_key": self.cell_key, "exit_kind": self.exit_kind,
                "auto": self.auto, "active": self.tf in active_timeframes(),
                "equity": {"start": self.equity_start, "realized": self.realized, "funding_paid": self.funding_paid},
                "positions": {s: dict(p) for s, p in self.positions.items()},
                "skipped": list(self.skipped), "live_state": dict(self.live_state),
                "validation": self.validation, "wfo_applied": self.wfo_applied(),
                "params": {g: {sd: (params_key(self.params_for(g, sd)) if self.params_for(g, sd) else None)
                               for sd in WFO_SIDES} for g in ("base", "ext")},
                "history_source": "archive" if use_archive else "memory",
                "history": arch if use_archive else hist,
                "history_in_memory": len(hist), "history_in_archive": None if arch is None else len(arch),
                "archive_errors": int(getattr(self, "archive_errors", 0)),
            }

    def _charge_funding(self, p: dict, fund_per_bar: float) -> None:
        """Funding лонгу за бар — в счёт режима позиции (как в бэктесте)."""
        if p["side"] != "long":
            return
        f = p["notional"] * fund_per_bar
        p["funding_usd"] = p.get("funding_usd", 0.0) + f
        mode = self._mode(p)
        if mode == "paper":
            self.realized -= f
            self.funding_paid += f
        else:
            led = self._ledger(mode)
            led["realized"] = float(led.get("realized", 0.0)) - f
            led["funding"] = float(led.get("funding", 0.0)) + f

    # ── тик ─────────────────────────────────────────────────────────────────
    def has_work(self) -> bool:
        return bool(_cfg("DONCHIAN_ENABLED", True)) and (self.auto or bool(self.positions))

    def _stop_check_due(self) -> bool:
        every = float(_cfg("DONCHIAN_STOP_CHECK_SEC", 300))
        if stop_tf(self.tf) == "1m":
            every = min(every, 60.0)
        return time.time() - self.last_stop_check >= every

    def _check_stops(self, now_ms: int, out: dict) -> None:
        from services import donchian_live as dl

        tf = stop_tf(self.tf)
        bar = _stop_bar_ms(self.tf)
        for sym in list(self.positions):
            p = self.positions[sym]
            try:
                if p.get("pending_exit"):
                    rec = self._close(sym, self._price(sym), p["pending_exit"].get("reason") or "exit_retry")
                    if rec:
                        out["closed"].append(rec)
                    continue
                since = int(p.get("stop_checked_ms") or 0) or (now_ms - 2 * bar)
                stop0 = p["stop"]
                bars = self._mkt().ohlcv_since(sym, tf, since, 300) or []
                for b in bars:
                    if int(b[0]) < since or int(b[0]) + bar > now_ms:
                        continue
                    o, h, l = float(b[1]), float(b[2]), float(b[3])
                    long_ = p["side"] == "long"
                    hit = (l <= p["stop"]) if long_ else (h >= p["stop"])
                    p["stop_checked_ms"] = int(b[0]) + bar
                    p["mark"] = float(b[4])
                    if hit:
                        px = min(o, p["stop"]) if long_ else max(o, p["stop"])
                        # Live: стоп стоит на бирже. Касание по свечам — повод
                        # сверить: биржевой сработал → цена его исполнения;
                        # позиция ещё жива → рыночный выход (страховка).
                        if p.get("atrail"):
                            reason = "trail_stop" if p.get("trail_active") else (
                                "stop_be" if p.get("be_done") else "stop")
                        else:
                            reason = "stop_be" if p.get("partial") and p["stop"] == p["entry"] else (
                                "trail_stop" if trail_mult(p.get("exit_kind")) is not None and p.get("trailed")
                                else "stop")
                        rec = dl.on_stop_hit(self, sym, px) if self._mode(p) == "live" else self._close(sym, px, reason)
                        if rec:
                            out["closed"].append(rec)
                        break
                    # Фиксация прибыли — после стопа: в одной свече стоп и
                    # цель — считаем, что первым был стоп (как в бэктесте).
                    tp = p.get("tp")
                    if tp is not None and ((h >= tp) if long_ else (l <= tp)):
                        px = max(o, tp) if long_ else min(o, tp)
                        rec = self._close(sym, px, "take_profit")
                        if rec:
                            out["closed"].append(rec)
                        break
                    p1 = p.get("p1")
                    if p1 is not None and ((h >= p1) if long_ else (l <= p1)):
                        self._take_partial(sym, max(o, p1) if long_ else min(o, p1))
                        out.setdefault("partials", []).append({"symbol": sym, "px": p["partial"]["px"]})
                    if p.get("atrail"):
                        self._step_atrail(p, h, l)
                    elif trail_mult(p.get("exit_kind")) is not None:
                        p["extreme"] = max(float(p.get("extreme") or p["entry"]), h) if long_ else \
                            min(float(p.get("extreme") or p["entry"]), l)
                        trail = p["extreme"] - p["trail_dist"] if long_ else p["extreme"] + p["trail_dist"]
                        if (trail > p["stop"]) if long_ else (trail < p["stop"]):
                            p["stop"], p["trailed"] = trail, True
                # стоп подтянулся (безубыток или трейлинг) — у live переставляем
                # стоп на бирже, у dry_run учитываем; одной заявкой за проверку
                if sym in self.positions and p["stop"] != stop0 and self._mode(p) != "paper":
                    dl.update_live_stop(self, p, p["stop"])
            except Exception as exc:  # noqa: BLE001
                out["errors"].append({"symbol": sym, "stage": "stop", "error": str(exc)[:200]})
        # сверка live-позиций с биржей: стоп сработал между проверками,
        # ликвидация, ручное вмешательство, стоп пропал
        try:
            out["closed"].extend(dl.reconcile(self))
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"stage": "reconcile", "error": str(exc)[:200]})
        self.last_stop_check = time.time()

    def tick(self, now_ms: int | None = None, allow_entries: bool = True) -> dict:
        from services import donchian_live as dl

        out = {"tf": self.tf, "opened": [], "closed": [], "skipped": [], "errors": [], "bars": 0, "alerts": []}
        now_ms = int(now_ms or time.time() * 1000)
        entry_n, exit_n = int(_cfg("DONCHIAN_ENTRY_N", 20)), int(_cfg("DONCHIAN_EXIT_N", 10))
        atr_n = int(_cfg("DONCHIAN_ATR_N", 20))
        fund_per_bar = float(_cfg("DONCHIAN_FUNDING_PER_DAY_PCT", 0.03)) / 100.0 * self.tf_ms / DAY_MS
        max_late_h = float(_cfg("DONCHIAN_MAX_LATE_ENTRY_HOURS", 6.0)) * self.tf_ms / DAY_MS
        variant = self.variant
        with _LOCK:
            prices: dict[str, float] = {}
            # 1) стопы и сверка с биржей
            if self.positions and self._stop_check_due():
                self._check_stops(now_ms, out)
            try:
                dl.housekeeping(self)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append({"stage": "housekeeping", "error": str(exc)[:200]})
            # 2) новые закрытые бары
            for sym in _symbols():
                if now_ms < self.bad_until.get(sym, 0):
                    continue
                last = self.last_bar.get(sym)
                if last is not None and now_ms < last + 2 * self.tf_ms:
                    continue                       # следующий бар ещё не закрылся
                try:
                    bars = self._closed_bars(sym, now_ms)
                    if not bars:
                        self.bad_until[sym] = now_ms + self._pause_ms()   # нет данных: не долбим
                        continue
                    last_ts = int(bars[-1][0])
                    if self.last_bar.get(sym) == last_ts:
                        continue
                    # (#donchian-wfo-2026-12-16) у сторон свои настройки подбора: канал
                    # пробоя, фильтры и выход лонга и шорта могут различаться
                    grp = _group(sym)
                    prm = {sd: self.params_for(grp, sd) for sd in WFO_SIDES}
                    n_of = {sd: int(prm[sd]["n"]) if prm[sd] else entry_n for sd in WFO_SIDES}
                    x_of = {sd: exit_n_of(prm[sd]["n"]) if prm[sd] else exit_n for sd in WFO_SIDES}
                    sig_l = daily_signal(bars, entry_n=n_of["long"], exit_n=x_of["long"], atr_n=atr_n)
                    sig_s = sig_l if (n_of["short"], x_of["short"]) == (n_of["long"], x_of["long"]) else \
                        daily_signal(bars, entry_n=n_of["short"], exit_n=x_of["short"], atr_n=atr_n)
                    self.last_bar[sym] = last_ts
                    out["bars"] += 1
                    # пробой: лонг — по каналу лонга, шорт — по каналу шорта (оба
                    # сразу невозможны: окна каналов делят последний бар)
                    breakout = None
                    if sig_l.get("ready") and sig_l["breakout"] == "long":
                        breakout = "long"
                    elif sig_s.get("ready") and sig_s["breakout"] == "short":
                        breakout = "short"
                    sig = sig_s if breakout == "short" else sig_l
                    atr_val = sig.get("atr") if sig.get("ready") else None
                    p_b = prm.get(breakout) if breakout else None
                    variant_ok = None
                    if breakout and p_b is not None:
                        variant_ok = params_pass(p_b, params_indicators(bars, p_b), len(bars) - 1, breakout)
                    elif breakout and variant != "none":
                        ind = variant_indicators(bars, variant)
                        variant_ok = variant_pass(
                            variant, ind, bars, len(bars) - 1, breakout, self.tf_ms,
                            cost_pct=self._cost_pct(sym) if variant == "costcap" else None)
                    if sig_l.get("ready") or sig_s.get("ready"):
                        base_sig = sig_l if sig_l.get("ready") else sig_s
                        self.watch[sym] = {
                            "bar_ts": base_sig.get("bar_ts"), "close": base_sig.get("close"), "breakout": breakout,
                            "atr": base_sig.get("atr"),
                            "next_entry_high": sig_l.get("next_entry_high"), "next_entry_low": sig_s.get("next_entry_low"),
                            "next_exit_high": sig_s.get("next_exit_high"), "next_exit_low": sig_l.get("next_exit_low"),
                            "variant_pass": variant_ok,
                            "params": ({sd: params_key(prm[sd]) for sd in WFO_SIDES if prm[sd]}
                                       if any(prm.values()) else None)}
                    pos = self.positions.get(sym)
                    if pos is None and not (breakout in _sides() and atr_val):
                        continue                   # ни позиции, ни пробоя — цена не нужна
                    price = self._price(sym)
                    prices[sym] = price
                    if pos is not None:
                        self._charge_funding(pos, fund_per_bar)       # funding за прошедший бар
                        pos["mark"] = price
                        if pos.get("cost_r") is None and pos.get("stop_pct"):
                            # позиции, открытые до 11.12, — издержки в R задним числом
                            pos["cost_r"] = round(self._cost_pct(sym) / float(pos["stop_pct"]), 4)
                        # выход — по каналу самой позиции: настройки могли смениться
                        if is_trailing_exit(pos.get("exit_kind")):
                            # канал не выход: выходит стоп; пробой канала входа позиции
                            # в обратную сторону — разворот (одна позиция на символ)
                            opp = last_breakout(bars, int(pos.get("n") or entry_n))
                            exit_now = opp in ("long", "short") and opp != pos["side"]
                            reason = "reverse"
                        else:
                            exit_now = channel_exit_now(bars, pos["side"], int(pos.get("exit_n") or exit_n))
                            reason = "channel_exit"
                        if exit_now:
                            rec = self._close(sym, price, reason)
                            if not rec:
                                out["errors"].append({"symbol": sym, "stage": "exit", "error": "exit_order_failed"})
                                continue
                            out["closed"].append(rec)
                            pos = None
                        elif not is_trailing_exit(pos.get("exit_kind")):
                            seg = bars[-int(pos.get("exit_n") or exit_n):]
                            pos["exit_level"] = (min(float(b[3]) for b in seg) if pos["side"] == "long"
                                                 else max(float(b[2]) for b in seg))
                    if pos is not None:
                        continue                   # позиция на символ одна: сигнал другой стороны ждёт её выхода
                    if not (self.auto and allow_entries and breakout in _sides() and atr_val):
                        continue
                    if p_b is not None and not variant_ok:
                        self._skip(sym, breakout, "filter_wfo", params=params_key(p_b))
                        out["skipped"].append({"symbol": sym, "side": breakout, "reason": "filter_wfo"})
                        continue
                    if p_b is None and variant != "none" and not variant_ok:
                        self._skip(sym, breakout, f"filter_{variant}")
                        out["skipped"].append({"symbol": sym, "side": breakout, "reason": f"filter_{variant}"})
                        continue
                    # вход только вблизи открытия бара: после простоя/первого
                    # запуска вчерашний пробой не догоняем — бэктест входил по открытию
                    late_h = (now_ms - (last_ts + self.tf_ms)) / 3_600_000
                    if late_h > max_late_h:
                        self._skip(sym, breakout, "late", late_hours=round(late_h, 2))
                        out["skipped"].append({"symbol": sym, "side": breakout, "reason": "late"})
                        continue
                    opened = self._open(sym, breakout, price, float(atr_val), last_ts, prices, now_ms,
                                        params=p_b)
                    if opened:
                        out["opened"].append({k: opened.get(k) for k in ("symbol", "side", "entry", "stop",
                                                                          "notional", "mode")})
                    else:
                        out["skipped"].append({"symbol": sym, "side": breakout,
                                               "reason": self.skipped[-1]["reason"] if self.skipped else None})
                except Exception as exc:  # noqa: BLE001
                    self.bad_until[sym] = now_ms + self._pause_ms()
                    out["errors"].append({"symbol": sym, "stage": "bar", "error": str(exc)[:200]})
            try:
                dl.after_tick(self, prices)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append({"stage": "live_rules", "error": str(exc)[:200]})
            out["alerts"], self._alerts = list(self._alerts), []
            self._save()
        return out

    # ── управление ──────────────────────────────────────────────────────────
    def set_auto(self, enabled: bool) -> dict:
        with _LOCK:
            self.auto = bool(enabled)
            self._save()
            return {"tf": self.tf, "auto": self.auto}

    def close_position(self, symbol: str, reason: str = "manual") -> dict:
        with _LOCK:
            if symbol not in self.positions:
                raise ValueError("позиции нет")
            rec = self._close(symbol, self._price(symbol), reason)
            self._save()
            if rec is None:
                raise RuntimeError("ордер выхода не исполнился — повтор при следующей проверке")
            return rec

    def record_validation(self, group: str, variant: str, verdict: dict,
                          symbols: list[str] | None = None) -> None:
        """Вердикт проверки ячейки (таймфрейм, группа, вариант) — из donchian_tf_test.
        `symbols` — на каких символах он измерен: выше бумаги идут только они."""
        with _LOCK:
            self.validation.setdefault(group, {})[variant] = {
                "verdict": verdict.get("verdict"), "rule": cell_rule(variant), "at": _now_iso(),
                "checks": verdict.get("checks"), "symbols": sorted(symbols or [])}
            self._save()

    def record_wfo(self, group: str, result: dict) -> None:
        """Итог подбора по группе (donchian_wfo): по каждой стороне — выбор
        сейчас и вердикт по сделкам вне выборки; ими книга торгует по
        params_for. В строку книги (пишется каждый тик) — только короткая сводка."""
        keep = ("verdict", "checks", "oos", "selected", "selected_in_sample", "per_fold", "top")

        def brief_v(v):
            return {"verdict": (v or {}).get("verdict"), "checks": (v or {}).get("checks")}

        sides = {sd: {k: (result.get("sides") or {}).get(sd, {}).get(k) for k in keep}
                 for sd in WFO_SIDES if sd in (result.get("sides") or {})}
        refs = {}
        for name, r in (result.get("refs") or {}).items():
            refs[name] = {"cell": r.get("cell")}
            for part in ("both",) + WFO_SIDES:
                x = r.get(part) or {}
                refs[name][part] = {"verdict": brief_v(x.get("verdict")), "n": x.get("n"),
                                    "rule_r": x.get("rule_r"), "control_r": x.get("control_r")}
        with _LOCK:
            self.wfo[group] = {"grid": WFO_GRID_ID, "at": _now_iso(), "sides": sides, "refs": refs,
                               "folds": result.get("folds"), "controls_per_trade": result.get("controls_per_trade")}
            self._save()

    # ── снимок ──────────────────────────────────────────────────────────────
    @staticmethod
    def _by_group(closed: list) -> dict:
        out: dict = {}
        for g in ("base", "ext"):
            rs = [h["r"] for h in closed if h.get("r") is not None and (h.get("group") or "base") == g]
            out[g] = {"closed": len(rs), "wins": sum(1 for r in rs if r > 0),
                      "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
                      "sum_r": round(sum(rs), 4) if rs else 0.0}
        return out

    @staticmethod
    def _costs(closed: list, open_pos: list) -> dict:
        """Сколько R съедают издержки: R до издержек и funding против итога.
        Плюс до издержек и минус после — дело в издержках, не в направлении."""
        rows = [h for h in closed if h.get("r") is not None and h.get("risk_usd")]
        cost_r = [float(h.get("cost_usdt") or 0.0) / h["risk_usd"] for h in rows]
        fund_r = [float(h.get("funding_usdt") or 0.0) / h["risk_usd"] for h in rows]
        gross = [h["r"] + c + f for h, c, f in zip(rows, cost_r, fund_r)]
        now = sorted(float(p["cost_r"]) for p in open_pos if p.get("cost_r") is not None)

        def avg(v):
            return round(sum(v) / len(v), 4) if v else None
        return {"closed": len(rows), "avg_r": avg([h["r"] for h in rows]), "avg_gross_r": avg(gross),
                "avg_cost_r": avg(cost_r), "avg_funding_r": avg(fund_r),
                "open_median_cost_r": round(now[len(now) // 2], 4) if now else None}

    @staticmethod
    def _by_key(closed: list, key: str, values: tuple) -> dict:
        out: dict = {}
        for v in values:
            rs = [h["r"] for h in closed if h.get("r") is not None and (h.get(key) or values[0]) == v]
            if rs:
                out[v] = {"closed": len(rs), "wins": sum(1 for r in rs if r > 0),
                          "avg_r": round(sum(rs) / len(rs), 4), "sum_r": round(sum(rs), 4)}
        return out

    def snapshot(self, with_prices: bool = True) -> dict:
        from services import donchian_live as dl

        with _LOCK:
            prices = {}
            if with_prices:
                for sym in self.positions:
                    try:
                        prices[sym] = self._price(sym)
                    except Exception:  # noqa: BLE001
                        prices[sym] = self.positions[sym].get("mark", self.positions[sym]["entry"])
            eq = self.equity(prices)
            pos = []
            for sym, p in self.positions.items():
                px = prices.get(sym, p.get("mark", p["entry"]))
                mv = (px - p["entry"]) / p["entry"] if p["side"] == "long" else (p["entry"] - px) / p["entry"]
                upnl = p["notional"] * mv
                watch = self.watch.get(sym, {})
                exit_lvl = p.get("exit_level")
                if exit_lvl is None:
                    exit_lvl = watch.get("next_exit_low") if p["side"] == "long" else watch.get("next_exit_high")
                pos.append({**{k: p[k] for k in ("symbol", "side", "entry", "stop", "notional", "risk_usd",
                                                 "opened_at", "stop_pct")}, "group": p.get("group") or _group(sym),
                            "mark": px, "unrealized_usdt": round(upnl, 6), "mode": self._mode(p),
                            "r_open": round((upnl - p.get("funding_usd", 0.0)) / p["risk_usd"], 3) if p["risk_usd"] else None,
                            "funding_usdt": round(p.get("funding_usd", 0.0), 6), "channel_exit_level": exit_lvl,
                            "stop_on_exchange": bool(p.get("stop_order_id")) if self._mode(p) == "live" else None,
                            "pending_exit": p.get("pending_exit"), "exit_kind": p.get("exit_kind") or "channel",
                            "tp": p.get("tp"), "p1": p.get("p1"), "partial": p.get("partial"),
                            "params": p.get("params"), "n": p.get("n"), "exit_n": p.get("exit_n"),
                            "atrail": p.get("atrail"), "be_done": p.get("be_done"),
                            "trail_active": p.get("trail_active")})
            closed = self.history
            rs = [h["r"] for h in closed if h.get("r") is not None]
            paper_gross = sum(p["notional"] for p in self.positions.values() if self._mode(p) == "paper")
            return {
                "tf": self.tf, "variant": self.variant,
                "enabled": bool(_cfg("DONCHIAN_ENABLED", True)), "auto": self.auto,
                "active": self.tf in active_timeframes(),
                "exit_kind": self.exit_kind, "cell_key": self.cell_key,
                "rule": {"entry_n": _cfg("DONCHIAN_ENTRY_N", 20), "exit_n": _cfg("DONCHIAN_EXIT_N", 10),
                         "atr_n": _cfg("DONCHIAN_ATR_N", 20), "stop_atr": _cfg("DONCHIAN_STOP_ATR", 2.0),
                         "risk_pct": risk_pct_for(self.tf), "sides": list(_sides()),
                         "max_leverage": _cfg("DONCHIAN_MAX_LEVERAGE", 10.0), "timeframe": self.tf,
                         "variant": self.variant},
                "equity": {"start": round(self.equity_start, 4), "current": round(eq, 4),
                           "realized": round(self.realized, 4), "unrealized": round(eq - self.equity_start - self.realized, 4),
                           "funding_paid": round(self.funding_paid, 4),
                           "return_pct": round((eq / self.equity_start - 1) * 100, 3) if self.equity_start else None,
                           "notional_to_equity": round(paper_gross / eq, 3) if eq > 0 else None},
                "positions": pos, "watch": self.watch,
                "history": list(reversed(closed[-100:])),
                "totals": {"closed": len(closed), "wins": sum(1 for r in rs if r > 0),
                           "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
                           "sum_r": round(sum(rs), 4) if rs else 0.0},
                "by_group": self._by_group(closed),
                "by_mode": self._by_key(closed, "mode", ("paper", "dry_run", "live")),
                "by_side": self._by_key(closed, "side", ("long", "short")),
                "costs": self._costs(closed, list(self.positions.values())),
                "unavailable": sorted(s for s, u in self.bad_until.items() if u > int(time.time() * 1000)),
                "skipped": list(reversed(self.skipped[-20:])),
                "validation": self.validation,
                # (#donchian-wfo-2026-12-16) настройки подбора по группам: чем торгует книга
                "wfo_applied": self.wfo_applied(),
                "params": {g: {sd: (params_key(self.params_for(g, sd)) if self.params_for(g, sd) else None)
                               for sd in WFO_SIDES} for g in ("base", "ext")},
                "params_reason": {g: {sd: self.params_reason(g, sd) for sd in WFO_SIDES} for g in ("base", "ext")},
                "wfo": {g: {k: w.get(k) for k in ("grid", "at", "sides", "refs", "folds", "controls_per_trade")}
                        for g, w in (self.wfo or {}).items()},
                "live": dl.status(self, prices),
            }


def _merge_live_state(stored) -> dict:
    """Состояние live из строки БД поверх пустого: новые ключи — дефолтом."""
    live = _empty_live_state()
    stored = dict(stored or {})
    ledgers = live["ledgers"]
    for k, v in (stored.get("ledgers") or {}).items():
        ledgers.setdefault(k, {}).update(v or {})
    live.update({k: v for k, v in stored.items() if k != "ledgers"})
    live["ledgers"] = ledgers
    return live


class DonchianEngine(DonchianBook):
    """Дневная книга — синглтон (как до 10.12: строка id=3, те же ключи)."""

    _inst = None

    def __new__(cls, market=None):
        if cls._inst is None:
            inst = object.__new__(cls)
            DonchianBook.__init__(inst, "1d", market)
            cls._inst = inst
        elif market is not None:
            cls._inst.market = market
        return cls._inst

    def __init__(self, market=None):  # инициализация — в __new__
        pass


_BOOKS: dict[str, DonchianBook] = {}


def get_book(tf: str, market=None) -> DonchianBook:
    """Книга таймфрейма (одна на процесс)."""
    if tf not in TF_MS:
        raise ValueError(f"unknown timeframe: {tf}")
    if tf == "1d":
        return DonchianEngine(market)
    with _LOCK:
        book = _BOOKS.get(tf)
        if book is None:
            book = DonchianBook(tf, market)
            _BOOKS[tf] = book
        elif market is not None:
            book.market = market
        return book


def books_to_tick(market=None) -> list[tuple[DonchianBook, bool]]:
    """(книга, можно ли новые входы): активные книги + неактивные с открытыми
    позициями — их доводят до выхода без новых входов."""
    active = set(active_timeframes())
    out = []
    for tf in TIMEFRAMES:
        book = get_book(tf, market)
        if tf in active:
            out.append((book, True))
        elif book.positions:
            out.append((book, False))
    return out


def loaded_books() -> list[DonchianBook]:
    """Книги, уже созданные в этом процессе (без чтения БД)."""
    out: list[DonchianBook] = []
    if DonchianEngine._inst is not None:
        out.append(DonchianEngine._inst)
    out.extend(_BOOKS.values())
    return out
