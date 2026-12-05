"""Короткий кеш ответов тяжёлых эндпоинтов дашборда (#ui-speed-2026-12-05).

Страницы опрашивают API раз в 10–30 с, а /system/readiness (9.5 с),
/analytics/outcome-root-cause (11 с) и /analytics/daily-quality-report (7 с)
пересчитывались на каждый запрос. Данные в них меняются медленнее опроса.
Ответ дополняется полем `cache_age_sec`, чтобы было видно его возраст.
"""
from __future__ import annotations

import functools
import threading
import time

_LOCK = threading.Lock()


def ttl_cache(seconds: float):
    def deco(fn):
        store: dict = {}
        busy: dict = {}

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            key = (args, tuple(sorted(kwargs.items())))
            now = time.time()
            with _LOCK:
                hit = store.get(key)
                if hit and now - hit[0] < seconds:
                    res = hit[1]
                    return {**res, "cache_age_sec": round(now - hit[0], 1)} if isinstance(res, dict) else res
                lock = busy.setdefault(key, threading.Lock())
            with lock:  # параллельные запросы ждут один пересчёт, а не делают свой
                with _LOCK:
                    hit = store.get(key)
                if hit and time.time() - hit[0] < seconds:
                    res = hit[1]
                    return {**res, "cache_age_sec": round(time.time() - hit[0], 1)} if isinstance(res, dict) else res
                res = fn(*args, **kwargs)
                with _LOCK:
                    store[key] = (time.time(), res)
                return {**res, "cache_age_sec": 0.0} if isinstance(res, dict) else res

        wrapper.cache_clear = lambda: store.clear()  # type: ignore[attr-defined]
        return wrapper
    return deco
