"""Свечи для бэктестов с кешем (#grid-v2-2026-12-05).

Тянет историю страницами через MarketDataService.ohlcv_since и хранит её в
памяти и в файле storage/candles/<символ>_<тф>.json. Повторный запрос
дотягивает только хвост. Диск Render эфемерный — после рестарта кеш
наполнится заново; это лишь экономит запросы внутри жизни процесса.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
_MEM: dict[tuple[str, str], list] = {}
_LOCK = threading.Lock()
_DIR = Path("storage/candles")


def _path(symbol: str, tf: str) -> Path:
    return _DIR / f"{symbol.replace('/', '_').replace(':', '_')}_{tf}.json"


def _load(symbol: str, tf: str) -> list:
    key = (symbol, tf)
    if key in _MEM:
        return _MEM[key]
    try:
        data = json.loads(_path(symbol, tf).read_text())
    except Exception:  # noqa: BLE001 — кеша нет
        data = []
    _MEM[key] = data
    return data


def _save(symbol: str, tf: str, data: list) -> None:
    _MEM[(symbol, tf)] = data
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
        _path(symbol, tf).write_text(json.dumps(data))
    except Exception:  # noqa: BLE001 — кеш на диске не обязателен
        pass


def get(symbol: str, *, tf: str = "5m", days: float = 60.0, market=None,
        max_pages: int = 400) -> list:
    """Закрытые свечи [ts, o, h, l, c, v] за последние `days` суток."""
    bar = _TF_MS[tf]
    now = int(time.time() * 1000)
    since_need = now - int(days * 86_400_000)
    with _LOCK:
        data = [c for c in _load(symbol, tf) if int(c[0]) >= since_need - bar]
        if market is None:
            from services.market_data import MarketDataService

            market = MarketDataService()

        def fetch(since: int, until: int) -> list:
            out, pages = [], 0
            while since < until and pages < max_pages:
                pages += 1
                batch = market.ohlcv_since(symbol, tf, since, 300) or []
                batch = [list(map(float, c[:6])) for c in batch if since <= int(c[0]) < until]
                if not batch:
                    break
                out.extend(batch)
                since = int(batch[-1][0]) + bar
            return out

        head = fetch(since_need, int(data[0][0])) if data and int(data[0][0]) > since_need + bar else (
            [] if data else fetch(since_need, now))
        tail_from = int(data[-1][0]) + bar if data else (int(head[-1][0]) + bar if head else since_need)
        tail = fetch(tail_from, now) if data else []
        merged = {int(c[0]): c for c in head + data + tail}
        closed = [merged[k] for k in sorted(merged) if k + bar <= now]
        _save(symbol, tf, closed)
        return [c for c in closed if int(c[0]) >= since_need]
