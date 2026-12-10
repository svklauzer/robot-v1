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

_TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000,
          "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000}
_MEM: dict[tuple[str, str], list] = {}
_LOCK = threading.Lock()
_DIR = Path("storage/candles")
_PAGE_PAUSE_SEC = 0.15      # между страницами: OKX history-candles ~20 запросов / 2 с
_RETRIES = 6


def _is_rate_limit(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}"
    return "RateLimit" in text or "50011" in text or "Too Many" in text or "DDoS" in text


def _call(market, symbol, tf, since, sleep=time.sleep):
    """Запрос страницы с повтором при лимите биржи (#candles-ratelimit-2026-12-05)."""
    delay = 1.0
    for attempt in range(_RETRIES):
        try:
            return market.ohlcv_since(symbol, tf, since, 300) or []
        except Exception as exc:  # noqa: BLE001
            if not _is_rate_limit(exc) or attempt == _RETRIES - 1:
                raise
            sleep(delay)
            delay = min(delay * 2, 16.0)
    return []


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


def forget(symbol: str, tf: str) -> None:
    """Выгрузить из памяти (файл на диске остаётся) — для длинных историй."""
    with _LOCK:
        _MEM.pop((symbol, tf), None)


def _save(symbol: str, tf: str, data: list) -> None:
    _MEM[(symbol, tf)] = data
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
        _path(symbol, tf).write_text(json.dumps(data))
    except Exception:  # noqa: BLE001 — кеш на диске не обязателен
        pass


def get(symbol: str, *, tf: str = "5m", days: float = 60.0, market=None,
        max_pages: int = 400, sleep=time.sleep) -> list:
    """Закрытые свечи [ts, o, h, l, c, v] за последние `days` суток."""
    bar = _TF_MS[tf]
    now = int(time.time() * 1000)
    since_need = now - int(days * 86_400_000)
    with _LOCK:
        data = [c for c in _load(symbol, tf) if int(c[0]) >= since_need - bar]
        if market is None:
            from services.market_data import MarketDataService

            market = MarketDataService()

        got: list = []

        def fetch(since: int, until: int) -> None:
            pages = 0
            while since < until and pages < max_pages:
                if pages:
                    sleep(_PAGE_PAUSE_SEC)
                pages += 1
                batch = _call(market, symbol, tf, since, sleep)
                batch = [list(map(float, c[:6])) for c in batch if since <= int(c[0]) < until]
                if not batch:
                    break
                got.extend(batch)
                since = int(batch[-1][0]) + bar

        try:
            if not data:
                fetch(since_need, now)
            else:
                if int(data[0][0]) > since_need + bar:
                    fetch(since_need, int(data[0][0]))
                fetch(int(data[-1][0]) + bar, now)
        finally:
            # даже при сбое сохраняем скачанное — следующий вызов докачает остальное
            merged = {int(c[0]): c for c in data + got}
            closed = [merged[k] for k in sorted(merged) if k + bar <= now]
            _save(symbol, tf, closed)
        return [c for c in closed if int(c[0]) >= since_need]
