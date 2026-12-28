"""Класс настроек: ни один ключ не объявлен дважды.

(#bury-cascade-2026-12-28) Перенесено из test_kill_losers.py — остальные его
тесты фиксировали решения по удалённым контурам (каскад, сетка, арбитраж).
"""
from __future__ import annotations


def test_no_duplicate_keys_in_settings_class():
    """(#config-collision) Дубликат в теле класса молча переопределяется.

    Так уже сломался FUNDING_ARB_MIN_HOLD_PERIODS (считалось по 3 периодам
    вместо 10) и едва не сломался MAX_TRADES_PER_DAY. Ошибка тихая: тип и
    значение валидны, просто побеждает последнее объявление.
    """
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "core" / "config.py"
    names = re.findall(r"^    ([A-Z][A-Z0-9_]*)\s*:", src.read_text(encoding="utf-8"), re.M)

    seen: dict[str, int] = {}
    for n in names:
        seen[n] = seen.get(n, 0) + 1
    dupes = sorted(k for k, v in seen.items() if v > 1)

    assert not dupes, f"ключи объявлены дважды — победит последний: {dupes}"
