"""Индикаторы бэктестов и книг Дончиана (#bury-cascade-2026-12-28).

Перенесены без изменений из services/vol_trend_test.py — модуль удалён вместе
с внутридневным каскадом, а книги и проверки Дончиана считают по этим же
формулам (книга = бэктест).
"""
from __future__ import annotations


def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < n:
        return out
    a = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e = a * values[i] + (1 - a) * e
        out[i] = e
    return out


def atr(candles: list, n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    trs = []
    for i, c in enumerate(candles):
        h, l = float(c[2]), float(c[3])
        pc = float(candles[i - 1][4]) if i else float(c[4])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) <= n:
        return out
    a = sum(trs[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(trs)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out


def universe_symbols() -> list[str]:
    """Вселенная символов из настроек (OKX_SYMBOLS, иначе HTX_SYMBOLS)."""
    from core.config import settings

    raw = str(getattr(settings, "OKX_SYMBOLS", "") or getattr(settings, "HTX_SYMBOLS", "") or "")
    return [x.strip() for x in raw.split(",") if x.strip()]
