"""(#ps1-encoding-2026-12-28) Скрипты владельца для Windows PowerShell 5.1.

Без BOM PowerShell 5.1 читает UTF-8 как ANSI и ломает кириллицу (а с ней и
разбор скрипта); CRLF — привычный вид на Windows. В репозитории текст
нормализуется в LF (`* text=auto`), поэтому CRLF на любой ОС, включая CI на
Linux, даёт только правило `*.ps1 text eol=crlf` в .gitattributes. Без него
проверки CRLF падали на CI (так было с 28.12 до rx27)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_gitattributes_checks_out_ps1_with_crlf():
    rules = [ln.split() for ln in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    assert ["*.ps1", "text", "eol=crlf"] in rules


def test_every_ps1_has_bom_and_crlf():
    scripts = sorted((ROOT / "scripts").glob("*.ps1"))
    assert scripts
    for p in scripts:
        raw = p.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), f"{p.name}: нет BOM"
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{p.name}: строки не CRLF"
