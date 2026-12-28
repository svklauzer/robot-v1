"""Гигиена настроек (#config-cleanup-2026-12-28).

28.12 из config.py и render.yaml удалены настройки каскада, ML, сетки и
арбитража: 630 полей из 771, 194 ключа блупринта из 253. Здесь — два сторожа,
чтобы мёртвое не копилось снова.

1. Ключ блупринта robot-api без поля в Settings pydantic молча игнорирует
   (extra="ignore"): так «лимит позиций» MAX_OPEN_POSITIONS жил только на
   бумаге (#config-visibility-2026-08-21).
2. Поле Settings, которое не читает ни код API, ни фронтенд, — мёртвая ручка:
   в блупринте и на странице «Конфигурация» она выглядит рабочей.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from core.config import Settings

API = Path(__file__).resolve().parents[1]
ROOT = API.parents[1]

# Имена, которые код собирает на лету: getattr(settings, f"{venue.upper()}_AFFILIATE_CODE").
_DYNAMIC = frozenset({"OKX_AFFILIATE_CODE"})


def _api_blueprint_keys() -> list[str]:
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    start = text.index("name: robot-api")
    end = text.find("\n  - type:", start)
    block = text[start:end if end != -1 else len(text)]
    return re.findall(r"^\s+- key: (\w+)\s*$", block, re.M)


def test_every_blueprint_key_is_a_real_setting():
    keys = _api_blueprint_keys()
    assert len(keys) > 20, "разбор блупринта сломался"
    phantom = sorted(set(keys) - set(Settings.model_fields))
    assert not phantom, f"ключи блупринта, которых нет в Settings (pydantic их молча игнорирует): {phantom}"


def _readers() -> str:
    parts = []
    for p in API.rglob("*.py"):
        rel = p.relative_to(API).as_posix()
        if rel.startswith(("tests/", "migrations/")) or "__pycache__" in rel:
            continue
        if rel == "services/config_inspector.py":
            continue                      # списки имён для страницы — не чтение
        src = p.read_text(encoding="utf-8")
        if rel == "core/config.py":
            tree = ast.parse(src)
            cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings")
            src = "\n".join(ast.get_source_segment(src, n) or "" for n in cls.body
                            if isinstance(n, ast.FunctionDef))
        parts.append(src)
    web = ROOT / "apps" / "web"
    for p in list((web / "app").rglob("*.ts*")) + list((web / "lib").rglob("*.ts")):
        parts.append(p.read_text(encoding="utf-8"))
    return "\n".join(parts)


def test_no_setting_is_left_without_a_reader():
    text = _readers()
    dead = sorted(n for n in Settings.model_fields
                  if n not in _DYNAMIC and not re.search(r"\b" + re.escape(n) + r"\b", text))
    assert not dead, f"настройки, которые никто не читает — удалить из config.py и render.yaml: {dead}"
