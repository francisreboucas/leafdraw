"""Traduções: toda chamada tr("...") tem entrada em en.json, não sobra entrada sem uso e os {campos} coincidem."""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from string import Formatter

import pytest

from leafdraw import i18n

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "leafdraw"

# textos que chegam a tr() por variável (dados do catálogo, origem do cadastro, itens ignorados na importação do
# DXF): não aparecem como literal em tr("...") e por isso são listados aqui
DYNAMIC_KEYS = {
    "Árvores", "Arbustos", "Palmeiras", "Herbáceas", "Forrações", "Frutíferas",
    "Pleno sol", "Pleno sol a meia-sombra", "Meia-sombra", "Sombra",
    "embutida", "editada", "usuário", "projeto",
    "POLYLINE (malha)", "INSERT (aninhamento excessivo)",
}


def _source_keys() -> dict[str, list[str]]:
    """Chave de tradução ("texto" ou "contexto|texto") -> onde é usada, para cada tr("...") literal do código."""
    keys: dict[str, list[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args):
                continue
            arg = node.args[0]
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                continue
            ctx = node.args[1] if len(node.args) > 1 else None
            key = f"{ctx.value}|{arg.value}" if isinstance(ctx, ast.Constant) else arg.value
            keys.setdefault(key, []).append(f"{path.relative_to(ROOT)}:{node.lineno}")
    return keys


def _table(code: str = "en") -> dict[str, str]:
    return i18n.load_table(code)


def _fields(text: str) -> list[tuple[str, str, str]]:
    """Campos de str.format em ordem alfabética: (nome, conversão, formato)."""
    return sorted((name, conv or "", spec or "") for _lit, name, spec, conv in Formatter().parse(text)
                  if name is not None)


def _plain(key: str) -> str:
    return key.split("|", 1)[1] if "|" in key.split(" ")[0] and not key.startswith("|") else key


def test_every_tr_literal_has_an_english_entry():
    table = _table()
    missing = {k: where for k, where in _source_keys().items() if k not in table and _plain(k) not in table}
    assert not missing, "tr() sem entrada em resources/i18n/en.json:\n" + "\n".join(
        f"  {k!r}  ({where[0]})" for k, where in missing.items())


def test_no_unused_entries_in_english_table():
    used = set(_source_keys()) | DYNAMIC_KEYS
    unused = sorted(k for k in _table() if k not in used)
    assert not unused, "entradas de en.json que nenhum tr() usa (apague ou acrescente em DYNAMIC_KEYS): " + repr(unused)


def test_dynamic_keys_are_translated():
    table = _table()
    assert not sorted(k for k in DYNAMIC_KEYS if k not in table)


def test_placeholders_match():
    bad = []
    for key, value in _table().items():
        source = _plain(key)
        if _fields(source) != _fields(value):
            bad.append((source, value))
        if source.count("&") != value.count("&"):  # atalho de menu (mnemônico) preservado
            bad.append((source, value))
        if source.count("\n") != value.count("\n"):
            bad.append((source, value))
    assert not bad, bad


def test_every_formatted_translation_can_be_formatted():
    for key, value in _table().items():
        fields = {name: 1 for name, _c, _s in _fields(value)}
        value.format(**fields)  # não pode levantar KeyError/ValueError (chaves soltas, campo trocado)


def test_catalog_categories_and_sun_exposure_are_translated():
    data = json.loads((PACKAGE / "resources" / "catalog.json").read_text(encoding="utf-8"))
    table = _table()
    for sp in data["especies"]:
        assert sp["categoria"] in table, sp["categoria"]
        assert sp["insolacao"] in table, sp["insolacao"]


def test_translation_files_are_valid():
    for code, name in i18n.available_languages().items():
        if code != i18n.SOURCE_LANGUAGE:
            assert name and isinstance(name, str)
            table = _table(code)
            assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in table.items())


@pytest.fixture
def english():
    before = i18n.language()
    i18n.set_language("en")
    yield
    i18n.set_language(before)


def test_tr_translates_and_falls_back(english):
    assert i18n.tr("Camadas") == "Layers"
    assert i18n.tr("texto sem tradução") == "texto sem tradução"
    assert "texto sem tradução" in i18n.missing()
    assert i18n.tr("") == ""
    assert i18n.tr("Planta") == "Plant"
    assert i18n.tr("Planta", "desenho") == "Plan"
    assert i18n.tr("Camadas", "sem contexto cadastrado") == "Layers"


def test_catalog_editor_shows_translation_and_stores_portuguese():
    """Em processo à parte: os widgets exigem QApplication e outros testes criam só um QGuiApplication."""
    script = r"""
from leafdraw.app import create_app
app = create_app([])
from leafdraw.core.catalog import PlantCatalog
from leafdraw.ui.catalog_dialog import CatalogDialog
catalog = PlantCatalog.load()
dlg = CatalogDialog(catalog)
sp = next(s for s in catalog.all() if s.categoria == "Árvores")
dlg._load(sp)
assert dlg.f_categoria.currentText() == "Trees"
saved = dlg._form_species(sp.id)
assert (saved.categoria, saved.insolacao) == (sp.categoria, sp.insolacao)
for combo, field in ((dlg.f_categoria, "categoria"), (dlg.f_insol, "insolacao")):
    combo.setCurrentText("Texto livre")
    assert getattr(dlg._form_species(sp.id), field) == "Texto livre"
    combo.addItem("Texto livre")  # Enter no campo editável cria um item sem itemData
    assert getattr(dlg._form_species(sp.id), field) == "Texto livre"
print("OK")
"""
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, cwd=ROOT, timeout=120,
                         env={**os.environ, "LEAFDRAW_LANG": "en", "QT_QPA_PLATFORM": "offscreen"})
    assert out.returncode == 0 and "OK" in out.stdout, out.stderr


def test_portuguese_is_the_identity():
    before = i18n.language()
    i18n.set_language("pt")
    try:
        assert i18n.tr("Camadas") == "Camadas"
        assert i18n.tr("Planta", "desenho") == "Planta"
    finally:
        i18n.set_language(before)


def test_unknown_language_falls_back_to_portuguese():
    before = i18n.language()
    i18n.set_language("xx")
    try:
        assert i18n.language() == "pt"
    finally:
        i18n.set_language(before)


def test_environment_variable_selects_the_language():
    code = "from leafdraw import i18n; print(i18n.language(), i18n.tr('Camadas'))"
    for lang, expected in (("en", "en Layers"), ("pt", "pt Camadas")):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT,
                             env={**os.environ, "LEAFDRAW_LANG": lang}, check=True)
        assert out.stdout.strip() == expected


def test_english_ui_shows_no_portuguese():
    """Abre a janela principal e os diálogos em inglês (processo à parte: parte dos textos é montada na importação)."""
    script = r"""
import re
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDockWidget, QMenu, QTreeWidget, QWidget
from leafdraw.app import create_app
app = create_app([])
from leafdraw.ui.about_dialog import AboutDialog
from leafdraw.ui.catalog_dialog import CatalogDialog
from leafdraw.ui.composer import NewSheetDialog
from leafdraw.ui.main_window import MainWindow
from leafdraw.ui.project_dialog import ProjectDialog
win = MainWindow()
win.show()
widgets = [win, CatalogDialog(win.catalog, win), ProjectDialog(win.doc.project, win), AboutDialog(win, {}),
           NewSheetDialog(win)]
texts = set()
for root in widgets:
    for w in [root, *root.findChildren(QWidget)]:
        for method in ("text", "title", "placeholderText", "toolTip", "windowTitle"):
            f = getattr(w, method, None)
            if callable(f):
                try:
                    v = f()
                except TypeError:
                    continue
                if isinstance(v, str):
                    texts.add(v)
        if isinstance(w, QTreeWidget):
            texts.update(w.headerItem().text(c) for c in range(w.columnCount()))
    for a in root.findChildren(QAction):
        texts.update((a.text(), a.toolTip()))
for i in range(win.tabs.count()):
    texts.add(win.tabs.tabText(i))
portuguese = re.compile(r"[áàâãéêíóôõúç]", re.I)
bad = sorted(t for t in texts if portuguese.search(t) and t != "Português")
print("BAD", bad)
"""
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, cwd=ROOT, timeout=120,
                         env={**os.environ, "LEAFDRAW_LANG": "en", "QT_QPA_PLATFORM": "offscreen"})
    assert out.returncode == 0, out.stderr
    assert "BAD []" in out.stdout, out.stdout
