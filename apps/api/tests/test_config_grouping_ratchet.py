"""Новая настройка не должна молча падать в «Прочее»
(#config-grouping-ratchet-2026-09-04).

Страница Конфигурации — инструмент ответа на вопрос «что реально действует».
Ключ, не попавший ни в одну группу, уезжает в «Прочее» и вдобавок теряет
закрепление: страница начинает советовать вычистить его из блупринта, потому
что «ни выключатель, ни лимит».

За один день 04.09 правило отстало ТРИЖДЫ: утром так потерялись ANTI_CHOP_*,
POST_TP1_*, OKX_ и ACTIVE_EXCHANGE (среди них — порог, вокруг которого шла вся
работа, и переключатель биржи), вечером — LOOP_SKIP_HEARTBEAT_SEC. Правило
ведётся руками и само не пополняется, поэтому здесь стоит храповик.

Список ниже — это ДОЛГ, а не норма. Он обязан только уменьшаться.
(#config-cleanup-2026-12-28) После удаления настроек каскада, ML, сетки и
арбитража оставшиеся ключи разнесены по группам — долг погашен до нуля.
Добавлять сюда имена означает расписаться в том, что настройку негде показать.
"""
from __future__ import annotations

from core.config import Settings
from services.config_inspector import _group_of

OTHER = "Прочее"  # "Прочее"

# Уже существующий долг. Только сокращать.
_KNOWN_UNGROUPED: frozenset[str] = frozenset()


def _fields() -> list[str]:
    return list(getattr(Settings, "model_fields", {}) or {})


def test_no_new_settings_land_in_the_other_bucket():
    ungrouped = {f for f in _fields() if _group_of(f) == OTHER}
    new = sorted(ungrouped - _KNOWN_UNGROUPED)

    assert not new, (
        "настройка не отнесена ни к одной группе Конфигурации: она уедет в "
        "«Прочее» и потеряет закрепление в блупринте — добавь префикс в "
        f"_GROUPS и _PINNED_PREFIXES (config_inspector): {new}"
    )


def test_the_debt_list_does_not_rot():
    """Имя, которое уже сгруппировали или удалили, обязано уйти из долга —
    иначе список превращается в свалку и перестаёт что-либо значить."""
    ungrouped = {f for f in _fields() if _group_of(f) == OTHER}
    stale = sorted(_KNOWN_UNGROUPED - ungrouped)

    assert not stale, f"эти ключи больше не в «Прочее», убери их из списка: {stale}"


def test_loop_knobs_are_grouped_and_pinned():
    """Регресс на промах 04.09 (тогда — LOOP_SKIP_HEARTBEAT_SEC каскада):
    параметр поведения цикла страница предлагала вычистить из блупринта.
    Теперь цикл один — книги Дончиана."""
    from services.config_inspector import is_pinned_on_purpose

    assert _group_of("DONCHIAN_TICK_INTERVAL_SEC") != OTHER
    assert is_pinned_on_purpose("DONCHIAN_TICK_INTERVAL_SEC")
