"""Tradução da interface.

O português é o idioma de origem: ``tr("Texto em português")`` devolve o próprio texto. Para os demais idiomas,
``resources/i18n/<código>.json`` mapeia o texto em português para a tradução (a chave especial ``"@name"`` é o
nome do idioma mostrado no menu). Texto sem tradução aparece em português.

O idioma vem, nesta ordem, da variável de ambiente ``LEAFDRAW_LANG``, da configuração ``language`` (QSettings) e
do idioma do sistema (inglês se for inglês; senão português). Trocar o idioma vale a partir da próxima execução,
porque alguns textos são montados na importação dos módulos.
"""
from __future__ import annotations

import json
import locale
import os
from pathlib import Path

SOURCE_LANGUAGE = "pt"
I18N_DIR = Path(__file__).resolve().parent / "resources" / "i18n"
SETTING_KEY = "language"

_language = SOURCE_LANGUAGE
_table: dict[str, str] = {}
_missing: set[str] = set()


def available_languages() -> dict[str, str]:
    """Código -> nome do idioma, com o português primeiro."""
    langs = {SOURCE_LANGUAGE: "Português"}
    for path in sorted(I18N_DIR.glob("*.json")):
        try:
            name = json.loads(path.read_text(encoding="utf-8")).get("@name", path.stem)
        except (OSError, ValueError):
            continue
        langs[path.stem] = name
    return langs


def load_table(code: str) -> dict[str, str]:
    """Lê as traduções de um idioma (sem a chave ``@name``); português = tabela vazia."""
    if code == SOURCE_LANGUAGE:
        return {}
    data = json.loads((I18N_DIR / f"{code}.json").read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("@")}


def set_language(code: str) -> None:
    """Troca o idioma; código desconhecido volta para o português."""
    global _language, _table
    try:
        _table = load_table(code)
        _language = code
    except (OSError, ValueError):
        _table, _language = {}, SOURCE_LANGUAGE
    _missing.clear()


def language() -> str:
    return _language


def tr(text: str, context: str = "") -> str:
    """Texto da interface no idioma atual (``text`` é o original em português).

    ``context`` separa o mesmo texto com sentidos diferentes (``"Planta"`` = planta baixa ou planta/vegetal):
    na tabela de tradução a chave com contexto é ``"contexto|texto"`` e, se não existir, vale a chave sem contexto.
    """
    if not _table or not text:
        return text
    out = _table.get(f"{context}|{text}") if context else None
    if out is None:
        out = _table.get(text)
    if out is None:
        _missing.add(text)
        return text
    return out


def missing() -> set[str]:
    """Textos pedidos que não têm tradução no idioma atual (para depuração)."""
    return set(_missing)


def saved_language() -> str | None:
    """Idioma escolhido pelo usuário em Ajuda > Idioma, se houver."""
    try:
        from PySide6.QtCore import QSettings
        value = QSettings("LeafDraw", "LeafDraw").value(SETTING_KEY)
    except Exception:
        return None
    return str(value) if value else None


def save_language(code: str) -> None:
    from PySide6.QtCore import QSettings
    QSettings("LeafDraw", "LeafDraw").setValue(SETTING_KEY, code)


def system_language() -> str:
    """Inglês se o sistema estiver em inglês; senão o idioma de origem (português)."""
    try:
        name = (locale.getlocale()[0] or os.environ.get("LANG", "")).lower()
    except ValueError:
        name = ""
    if not name:
        try:
            from PySide6.QtCore import QLocale
            name = QLocale.system().name().lower()
        except Exception:
            name = ""
    return "en" if name.startswith("en") else SOURCE_LANGUAGE


def initial_language() -> str:
    langs = available_languages()
    for code in (os.environ.get("LEAFDRAW_LANG"), saved_language(), system_language()):
        if code and code in langs:
            return code
    return SOURCE_LANGUAGE


set_language(initial_language())
