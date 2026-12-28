"""Каждый путь API, который зовёт фронтенд, существует в бэкенде
(#bury-cascade-2026-12-28).

После удаления каскада, ML, сетки и арбитража вместе со страницами легко
оставить вызов эндпоинта, которого больше нет: страница молча покажет пустоту.
Тест собирает литералы apiGet/apiPost со страниц и компонентов и сверяет их с
маршрутами приложения (OpenAPI). Параметры `${...}` в пути — любой сегмент;
строка запроса не учитывается; пути, целиком собранные из переменной, и
собственные маршруты Next (/api/...) пропускаются.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
CALL = re.compile(r"api(?:Get|Post)\(\s*([`\"])(.*?)\1", re.S)


def _frontend_paths() -> set[str]:
    out = set()
    for path in list((WEB / "app").rglob("*.tsx")) + list((WEB / "components").rglob("*.tsx")):
        for _q, raw in CALL.findall(path.read_text(encoding="utf-8")):
            route = raw.split("?", 1)[0]
            route = re.sub(r"\$\{[^}]*\}", "{p}", route)
            if not route.startswith("/") or route.startswith("/api/"):
                continue
            out.add(route)
    return out


def _backend_patterns() -> list[re.Pattern]:
    import main

    return [re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", p) + "$") for p in main.app.openapi()["paths"]]


def test_every_frontend_call_has_a_backend_route():
    if not WEB.exists():
        pytest.skip("нет фронтенда")
    paths = _frontend_paths()
    assert len(paths) > 15, f"найдено всего {len(paths)} вызовов — разбор сломался"
    patterns = _backend_patterns()
    missing = sorted(p for p in paths
                     if not any(rx.match(p.replace("{p}", "x")) for rx in patterns))
    assert not missing, f"фронтенд зовёт несуществующие эндпоинты: {missing}"
