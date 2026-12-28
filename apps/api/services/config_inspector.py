"""Действующая конфигурация и ОТКУДА взято каждое значение.

Зачем. Настройка живёт в двух местах: дефолт в `config.py` и перекрытие в
`render.yaml` → env. По коду не видно, какое из двух сейчас работает, и это
уже приводило к потере времени: правишь дефолт, деплоишь, а в проде значение
из блупринта, потому что ключ там прибит. Обратный случай тоже был — ключ в
блупринте есть, а поля в Settings нет, pydantic его молча игнорирует
(`extra="ignore"`), и настройка оказывается фикцией.

Здесь показывается ТРИ вещи по каждому параметру: что действует сейчас, каков
дефолт кода и кто победил — env или дефолт. Источник определяется наличием
имени в `os.environ`, а не сравнением значений: env, повторяющий дефолт,
формально тоже перекрытие, и знать об этом полезно (такие ключи — шум в
блупринте, их можно убрать).

Только чтение. Ничего не меняет и меняться отсюда не может: числовые пороги
торговли правятся коммитом, чтобы у каждой правки остались ревью, тесты и
причина. Это осознанное ограничение, а не недоделка.
"""
from __future__ import annotations

import os
import re
from typing import Any

from core.config import Settings, settings

# Значения этих полей наружу не отдаются никогда — только факт «задано/нет».
# Список по ПАТТЕРНУ, а не перечислением: новый ключ с секретом появится
# раньше, чем кто-то вспомнит дополнить перечень.
#
# (#passphrase-leak-2026-09-07) `PASSWORD|PASSWD` не покрывало PASSPHRASE, и
# OKX_API_PASSPHRASE — третий из трёх ключей, которыми подписывается торговый
# запрос, — отдавался страницей конфигурации ОТКРЫТЫМ ТЕКСТОМ. Шаблон и был
# выбран вместо перечня ради таких случаев, но сам оказался у́же, чем нужно.
# `PASS` покрывает PASSWORD, PASSWD, PASSPHRASE и PASSCODE разом; среди полей
# Settings он ловит ровно три парольных имени и ни одного лишнего.
_SECRET_PATTERN = re.compile(
    r"(SECRET|TOKEN|PASS|_KEY|APIKEY|API_KEY|PRIVATE|CREDENTIAL|DSN|WEBHOOK)",
    re.IGNORECASE,
)
# URL подключений содержат логин/пароль в теле строки.
# (#config-audit-2026-09-12) Прокси — туда же: `http://user:pass@host:port`
# типичная форма. VIP_INVITE_LINK — постоянный вход в платный канал: кто увидел
# (скриншот страницы уже достаточен), тот вошёл бесплатно.
_URL_PATTERN = re.compile(r"(DATABASE_URL|REDIS_URL|_URI$|_PROXY_URL$|VIP_INVITE_LINK)",
                          re.IGNORECASE)


def is_sensitive(name: str) -> bool:
    return bool(_SECRET_PATTERN.search(name) or _URL_PATTERN.search(name))


# Группировка по префиксу имени: длинный плоский список нечитаем.
# Порядок важен — первое совпадение выигрывает, поэтому частные префиксы
# стоят раньше общих.
#
# (#config-cleanup-2026-12-28) Группы каскада, ML, сетки и арбитража удалены
# вместе с их настройками. Оставшиеся ключи разнесены так, чтобы «Прочее»
# пустело, а не копилось: ENABLE_FUTURES* — маршрут исполнения, а не «движки
# входа» (префикс ENABLE_ уводил туда переключатель свопов), TREND_MARGIN_MODE
# — режим маржи исполнителя, SLIPPAGE_ — издержка, а не стакан.
_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Риск", ("RISK_", "MAX_DAILY_LOSS", "MAX_TRADES")),
    # (#okx-affiliate-2026-09-08) Партнёрка отдельной группой и ДО «Комиссий»:
    # префикс HTX_ уводил HTX_AFFILIATE_* в маршрутизацию, где партнёрская
    # ссылка выглядит биржевой настройкой. Первое совпадение выигрывает, поэтому
    # порядок здесь — не оформление.
    ("Подписки и партнёрка", ("AFFILIATE_", "HTX_AFFILIATE", "OKX_AFFILIATE", "VIP_")),
    # OKX_ и ACTIVE_EXCHANGE — там же, где HTX_: это маршрут исполнения.
    ("Комиссии и маршрут", ("SPOT_", "FUTURES_", "EXECUTION_", "MARKET_", "HTX_", "OKX_",
                            "ACTIVE_EXCHANGE", "ENABLE_FUTURES", "SLIPPAGE_", "ALLOW_MARKET_MOCK")),
    ("Donchian", ("DONCHIAN_",)),
    ("Live-исполнение", ("LIVE_", "ENABLE_LIVE", "ROBOT_MODE", "TRADING_MODE", "TREND_MARGIN_MODE")),
    ("Телеграм и платежи", ("TELEGRAM_", "PAYMENT_")),
    # (#memory-probe-2026-09-16) Бюджет Render: замер памяти, журнал egress.
    ("Инфраструктура", ("APP_", "DB_", "CORS_", "JWT_", "OWNER_", "DATABASE_", "POSTGRES_",
                        "MEMORY_", "EGRESS_", "NEXT_PUBLIC_API_URL", "PUBLIC_API_URL")),
)


# Ключи, которые ОБЯЗАНЫ стоять в блупринте явно, даже если значение совпадает
# с дефолтом кода. Совпадение сегодня не делает их лишними: смысл записи не
# «перекрыть», а ЗАКРЕПИТЬ. Поменяется дефолт в config.py — прод не поедет.
#
# (#pinning-2026-08-21) Метрика «дубликат дефолта» изначально предлагала их к
# удалению, и это был опасный совет: в списке оказались ENABLE_LIVE_ORDERS и
# ROBOT_MODE (переключатели реальных денег) и лимиты убытка.
_PINNED_ON_PURPOSE: frozenset[str] = frozenset({
    # Реальные деньги: значение по умолчанию не должно решать за нас
    "ENABLE_LIVE_ORDERS", "ROBOT_MODE", "TRADING_MODE", "ENABLE_FUTURES",
    "LIVE_EXECUTION_MODE",
    # (#okx-affiliate-2026-09-08) Сколько бесплатных месяцев раздаётся: один на
    # человека или по одному на площадку. Совпадение с дефолтом сегодня не
    # делает запись лишней — сменится дефолт, и раздача удвоится молча.
    "AFFILIATE_TRIAL_ONE_PER_USER",
    "LIVE_MAX_ORDER_NOTIONAL_USDT", "LIVE_EXCHANGE_STOP_BUFFER_PCT",
    # Лимиты потерь и капитала
    "MAX_DAILY_LOSS_PCT", "RISK_EQUITY_USDT", "MAX_TRADES_PER_DAY",
    # Что и где торгуем
    "HTX_SYMBOLS", "HTX_MARKET_TYPE",
})

# Правило вместо перечня: закрепляем ЛЮБОЙ выключатель, лимит и параметр
# торгового поведения. Перечислять поимённо бессмысленно — новый порог
# появится раньше, чем кто-то вспомнит дополнить список, и молча уедет в
# «можно удалять».
#
# Смысл закрепления: блупринт должен оставаться местом, по которому ЧИТАЕТСЯ
# поведение системы. Вычистив из него интересные ручки, мы не наведём порядок,
# а спрячем состояние в дефолты кода — ровно то, от чего уходим.
_PINNED_PREFIXES: tuple[str, ...] = (
    # (#ui-audit-2026-09-03) ACTIVE_EXCHANGE — переключатель биржи, на которой
    # торгуем. Совет «удалить, поведение не изменится» верен ровно до первого
    # изменения дефолта в коде, после чего прод молча уезжает.
    "ACTIVE_EXCHANGE", "OKX_",          # маршрут исполнения: какая биржа и чем
    "RISK_", "MAX_",                    # лимиты
    "ENABLE_", "ALLOW_",                # выключатели
    "DONCHIAN_",                        # торговый движок
)
_PINNED_SUFFIXES: tuple[str, ...] = (
    "_ENABLED",   # любой тумблер поведения
    "_MODE",      # режимы исполнения
)


def is_pinned_on_purpose(name: str) -> bool:
    """Закреплять ли ключ в блупринте, даже если значение совпало с дефолтом."""
    if name in _PINNED_ON_PURPOSE:
        return True
    if any(name.startswith(p) for p in _PINNED_PREFIXES):
        return True
    return any(name.endswith(s) for s in _PINNED_SUFFIXES)


def _group_of(name: str) -> str:
    for label, prefixes in _GROUPS:
        if any(name.startswith(p) for p in prefixes):
            return label
    return "Прочее"


def _field_defaults() -> dict[str, Any]:
    fields = getattr(Settings, "model_fields", None) or getattr(Settings, "__fields__", {})
    out: dict[str, Any] = {}
    for name, field in fields.items():
        default = getattr(field, "default", None)
        # pydantic помечает обязательные поля специальным маркером
        if default.__class__.__name__ in ("PydanticUndefinedType", "UndefinedType"):
            default = None
        out[name] = default
    return out


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def effective_config(include_secrets_presence: bool = True) -> dict:
    """Все параметры: действующее значение, дефолт кода, источник.

    Секреты отдаются как `{"set": true}` без значения — страница конфигурации
    не должна становиться способом прочитать ключи биржи через браузер.
    """
    defaults = _field_defaults()
    groups: dict[str, list[dict]] = {}
    env_count = 0
    pinned: list[str] = []
    removable: list[str] = []

    for name, default in sorted(defaults.items()):
        from_env = name in os.environ
        if from_env:
            env_count += 1
        current = getattr(settings, name, None)
        secret = is_sensitive(name)

        row: dict[str, Any] = {
            "name": name,
            "source": "env" if from_env else "default",
            "secret": secret,
        }
        if secret:
            if include_secrets_presence:
                row["value"] = "задан" if current not in (None, "") else "не задан"
            row["default"] = None
        else:
            row["value"] = _jsonable(current)
            row["default"] = _jsonable(default)
            # env, повторяющий дефолт. Это НЕ автоматически мусор: для
            # выключателей и лимитов запись в блупринте — закрепление, а не
            # перекрытие. Удалять можно только то, что закреплять незачем.
            if from_env and _jsonable(current) == _jsonable(default):
                protected = is_pinned_on_purpose(name)
                row["pinned"] = True
                row["protected"] = protected
                pinned.append(name)
                if not protected:
                    removable.append(name)

        groups.setdefault(_group_of(name), []).append(row)

    return {
        "total": len(defaults),
        "from_env": env_count,
        "from_default": len(defaults) - env_count,
        # Совпадает с дефолтом кода. Делится на две ЗАЩИЩЁННЫЕ группы:
        #   protected — закреплено намеренно (выключатели, лимиты, гейты течи);
        #                удаление вернёт власть дефолту кода, это опасно;
        #   removable — закреплять нечего, можно вычистить из блупринта.
        "pinned_env_keys": sorted(pinned),
        "removable_env_keys": sorted(removable),
        "protected_env_keys": sorted(n for n in pinned if is_pinned_on_purpose(n)),
        "groups": [
            {"name": label, "items": groups[label]}
            for label, _ in _GROUPS
            if label in groups
        ] + ([{"name": "Прочее", "items": groups["Прочее"]}] if "Прочее" in groups else []),
    }
