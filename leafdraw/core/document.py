"""Documento: fonte única da verdade para todas as vistas.

Alterações em entidades devem passar por comandos (``core.commands``) para
entrarem no histórico de desfazer. Os métodos ``add_entity``/``remove_entity``/
``replace_entity`` são as operações de baixo nível usadas por esses comandos.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QUndoStack

from leafdraw.core.entities import Entity, union_bounds
from leafdraw.core.layers import DEFAULT_LAYERS, Layer
from leafdraw.core.sheets import Sheet
from leafdraw.i18n import tr

FORMAT_NAME = "leafdraw"
FORMAT_VERSION = 2


class Document(QObject):
    entityAdded = Signal(str)
    entityRemoved = Signal(str)
    entityChanged = Signal(str)
    layersChanged = Signal()
    currentLayerChanged = Signal(str)
    documentReset = Signal()
    modifiedChanged = Signal(bool)
    sheetsChanged = Signal()
    projectChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.undo_stack = QUndoStack(self)
        self.undo_stack.cleanChanged.connect(self._on_clean_changed)
        self.file_path: str | None = None
        self.entities: dict[str, Entity] = {}
        self.layers: dict[str, Layer] = {}
        self.current_layer = "0"
        self.sheets: list[Sheet] = []
        self.project: dict[str, str] = {}
        self._layers_dirty = False
        self._init_defaults()

    def _init_defaults(self):
        self.entities.clear()
        self.layers.clear()
        self.sheets = []
        self.project = {}
        for lid, name, color, lw in DEFAULT_LAYERS:
            self.layers[lid] = Layer(name=name, color=color, id=lid, lineweight=lw)
        self.current_layer = "0"

    def new(self):
        self._init_defaults()
        self.file_path = None
        self.undo_stack.clear()
        self._layers_dirty = False
        self.documentReset.emit()
        self.sheetsChanged.emit()
        self.projectChanged.emit()
        self._emit_modified()

    # --- estado de modificação -------------------------------------------

    def is_modified(self) -> bool:
        return self._layers_dirty or not self.undo_stack.isClean()

    def mark_saved(self, path: str):
        self.file_path = path
        self._layers_dirty = False
        self.undo_stack.setClean()
        self._emit_modified()

    def _touch_layers(self):
        self._layers_dirty = True
        self.layersChanged.emit()
        self._emit_modified()

    def _on_clean_changed(self, _clean: bool):
        self._emit_modified()

    def _emit_modified(self):
        self.modifiedChanged.emit(self.is_modified())

    # --- entidades (baixo nível, usado pelos comandos) -------------------

    def add_entity(self, e: Entity):
        if e.id in self.entities:
            raise ValueError(tr("entidade duplicada: {id}").format(id=e.id))
        self.entities[e.id] = e
        self.entityAdded.emit(e.id)

    def remove_entity(self, eid: str) -> Entity:
        e = self.entities.pop(eid)
        self.entityRemoved.emit(eid)
        return e

    def replace_entity(self, e: Entity):
        if e.id not in self.entities:
            raise KeyError(e.id)
        self.entities[e.id] = e
        self.entityChanged.emit(e.id)

    # --- folhas e dados do projeto -----------------------------------------

    def set_sheets(self, sheets: list[Sheet]):
        """Baixo nível (usado por ``ReplaceSheets``)."""
        self.sheets = list(sheets)
        self.sheetsChanged.emit()

    def sheet(self, sid: str) -> Sheet | None:
        return next((s for s in self.sheets if s.id == sid), None)

    def set_project_info(self, info: dict[str, str]):
        self.project = dict(info)
        self._layers_dirty = True  # não entra no undo, mas marca o projeto como alterado
        self.projectChanged.emit()
        self._emit_modified()

    def bounds(self):
        return union_bounds(e.bounds() for e in self.entities.values())

    # --- camadas ----------------------------------------------------------

    def layer_for(self, e: Entity) -> Layer:
        """Camada da entidade; cai na camada "0" se a camada não existir mais."""
        return self.layers.get(e.layer) or self.layers["0"]

    def layer_by_name(self, name: str) -> Layer | None:
        return next((l for l in self.layers.values() if l.name == name), None)

    def entities_on_layer(self, lid: str) -> list[Entity]:
        return [e for e in self.entities.values() if e.layer == lid]

    def add_layer(self, name: str | None = None, color: str = "#e6e6e6") -> Layer:
        if name is None:
            n = len(self.layers)
            while self.layer_by_name(tr("Camada {n}").format(n=n)):
                n += 1
            name = tr("Camada {n}").format(n=n)
        elif self.layer_by_name(name):
            raise ValueError(tr("já existe uma camada chamada {name!r}").format(name=name))
        layer = Layer(name=name, color=color)
        self.layers[layer.id] = layer
        self._touch_layers()
        return layer

    def add_layers(self, layers: list[Layer]):
        """Acrescenta camadas prontas (ex.: vindas de um DXF), garantindo nomes únicos."""
        if not layers:
            return
        for layer in layers:
            base, n = layer.name, 2
            while self.layer_by_name(layer.name):
                layer.name = f"{base} ({n})"
                n += 1
            self.layers[layer.id] = layer
        self._touch_layers()

    def can_remove_layer(self, lid: str) -> tuple[bool, str]:
        if lid == "0":
            return False, tr("A camada 0 não pode ser excluída.")
        if lid == self.current_layer:
            return False, tr("A camada atual não pode ser excluída.")
        if self.entities_on_layer(lid):
            return False, tr("A camada contém objetos. Mova ou exclua os objetos antes.")
        return True, ""

    def remove_layer(self, lid: str):
        ok, reason = self.can_remove_layer(lid)
        if not ok:
            raise ValueError(reason)
        del self.layers[lid]
        self._touch_layers()

    def rename_layer(self, lid: str, name: str):
        name = name.strip()
        if not name:
            raise ValueError(tr("O nome da camada não pode ser vazio."))
        other = self.layer_by_name(name)
        if other and other.id != lid:
            raise ValueError(tr("Já existe uma camada chamada {name!r}.").format(name=name))
        self.update_layer(lid, name=name)

    def update_layer(self, lid: str, **changes):
        layer = self.layers[lid]
        for k, v in changes.items():
            if not hasattr(layer, k) or k == "id":
                raise AttributeError(k)
            setattr(layer, k, v)
        self._touch_layers()

    def set_current_layer(self, lid: str):
        if lid not in self.layers or lid == self.current_layer:
            return
        self.current_layer = lid
        self.currentLayerChanged.emit(lid)

    # --- serialização -----------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "current_layer": self.current_layer,
            "layers": [l.to_dict() for l in self.layers.values()],
            "entities": [e.to_dict() for e in self.entities.values()],
            "sheets": [s.to_dict() for s in self.sheets],
            "project": dict(self.project),
        }

    def load_dict(self, data: dict, path: str | None = None):
        if data.get("format") != FORMAT_NAME:
            raise ValueError(tr("Arquivo não é um projeto LeafDraw."))
        if data.get("version", 0) > FORMAT_VERSION:
            raise ValueError(tr("Projeto criado em uma versão mais nova do LeafDraw."))
        layers = [Layer.from_dict(d) for d in data.get("layers", [])]
        entities = [Entity.from_dict(d) for d in data.get("entities", [])]
        self.layers = {l.id: l for l in layers}
        if "0" not in self.layers:
            self.layers = {"0": Layer(name="0", id="0"), **self.layers}
        self.entities = {e.id: e for e in entities}
        self.sheets = [Sheet.from_dict(d) for d in data.get("sheets", [])]
        self.project = dict(data.get("project", {}))
        cur = data.get("current_layer", "0")
        self.current_layer = cur if cur in self.layers else "0"
        self.undo_stack.clear()
        if path:
            self.mark_saved(path)
        else:
            self._layers_dirty = True
            self._emit_modified()
        self.documentReset.emit()
        self.sheetsChanged.emit()
        self.projectChanged.emit()
