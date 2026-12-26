"""Ferramentas interativas do viewport 2D.

Cada ferramenta recebe eventos já convertidos para coordenadas de cena e com
snap aplicado. Os métodos retornam True quando consumiram o evento. A entrada
digitada na linha de comando chega por ``input_point``/``input_value``/``input_text``.
"""
from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QPainterPath, QTransform
from PySide6.QtWidgets import QGraphicsPathItem, QGraphicsView, QInputDialog

from leafdraw.core.commands import AddEntities, RemoveEntities, ReplaceEntities
from leafdraw.core.editing import OFFSET_KINDS, explode_entity, find_boundary, offset_entity
from leafdraw.core.elevation import frame, marker_geometry
from leafdraw.core.entities import (HATCH_PATTERNS, PLANTING_LAYOUTS, Arc, Circle, Contour, Dimension, ElevationView,
                                    Hatch, Line, Plant, PlantingArea, Polyline, SpotHeight, Text)
from leafdraw.core.modify import EXTEND_KINDS, PATH_KINDS, TRIM_KINDS, distribute_along, extend_entity, trim_entity
from leafdraw.core.geom import Affine, angle_of, arc_from_3_points, nearest_on, point_side
from leafdraw.i18n import tr
from leafdraw.ui import theme
from leafdraw.ui.items2d import (EntityItem, add_arc, cosmetic_pen, elevation_box, elevation_data, entity_fill,
                                 entity_path)
from leafdraw.ui.symbols import plan_args, shape_path, symbol_paths

MIN_SIZE = 1e-6
NO_DRAG = QGraphicsView.DragMode.NoDrag
RUBBER_BAND = QGraphicsView.DragMode.RubberBandDrag


def _pt(p: QPointF):
    return (p.x(), p.y())


def fmt(v: float, decimals: int = 2) -> str:
    return f"{v:.{decimals}f}".replace(".", ",")


def qtransform(t: Affine) -> QTransform:
    return QTransform(t.a, t.c, t.b, t.d, t.e, t.f)


class Tool:
    name = ""
    is_select = False
    cursor = Qt.CursorShape.CrossCursor

    def __init__(self, view):
        self.view = view

    @property
    def doc(self):
        return self.view.doc

    def activate(self):
        pass

    def deactivate(self):
        pass

    def hint(self) -> str:
        return ""

    def drag_mode(self):
        return NO_DRAG

    def expects(self) -> str:
        """O que a linha de comando deve fornecer: none | point | value | point_value."""
        return "none"

    def ref_point(self) -> QPointF | None:
        """Ponto de referência para coordenadas relativas (@)."""
        return None

    def base_point(self) -> QPointF | None:
        """Ponto de referência para o modo orto e a perpendicular."""
        return self.ref_point()

    def wants_snap(self) -> bool:
        return True

    def shows_gizmo(self) -> bool:
        return False

    def press(self, e, p: QPointF) -> bool:
        return False

    def double_click(self, e, p: QPointF) -> bool:
        return self.press(e, p)

    def move(self, e, p: QPointF) -> bool:
        return False

    def release(self, e, p: QPointF) -> bool:
        return False

    def input_point(self, p: QPointF) -> bool:
        return False

    def input_value(self, v: float) -> bool:
        return False

    def input_text(self, s: str) -> bool:
        return False

    def finish(self):
        pass

    def cancel(self) -> bool:
        """Cancela a operação em andamento. False se não havia nada a cancelar."""
        return False

    def _hint_changed(self):
        self.view.hintChanged.emit(self.hint())

    def message(self, text: str):
        self.view.message.emit(text)


class SelectTool(Tool):
    name = "select"
    is_select = True
    cursor = Qt.CursorShape.ArrowCursor

    def __init__(self, view):
        super().__init__(view)
        self.drag = None
        self.grip = None
        self.preview: QGraphicsPathItem | None = None

    def hint(self):
        return tr("Comando: digite um comando ou selecione objetos. Arraste o gizmo ou os grips para editar.")

    def deactivate(self):
        self._clear_preview()
        self.view.set_hover_grip(None)

    def base_point(self):
        return QPointF(*self.grip["origin"]) if self.grip else None

    def _clear_preview(self):
        if self.preview is not None:
            self.view.scene().removeItem(self.preview)
            self.preview = None

    def drag_mode(self):
        return RUBBER_BAND

    def wants_snap(self):
        return self.drag is not None or self.grip is not None

    def shows_gizmo(self):
        return self.grip is None

    def press(self, e, p):
        if e.button() != Qt.MouseButton.LeftButton:
            return False
        v = self.view
        hit = v.grip_at(e.position())
        if hit is not None:
            item, index = hit
            self.grip = {"item": item, "index": index, "origin": item.entity.grips()[index]}
            self.preview = QGraphicsPathItem()
            self.preview.setPen(cosmetic_pen(theme.PREVIEW, 1, Qt.PenStyle.DashLine))
            self.preview.setZValue(1500)
            v.scene().addItem(self.preview)
            v.gizmo.hide()
            return True
        handle = v.gizmo.handle_at(v, e.position())
        if handle:
            items = v.selected_items()
            self.drag = {"handle": handle, "start": QPointF(p), "items": items,
                         "base": {it: it.pos() for it in items}, "gizmo": v.gizmo.pos()}
            v.exclude_from_snap(items)
            return True
        return v.click_select(e)

    def _delta(self, p: QPointF) -> QPointF:
        d = p - self.drag["start"]
        if self.drag["handle"] == "x":
            d.setY(0)
        elif self.drag["handle"] == "y":
            d.setX(0)
        return d

    def move(self, e, p):
        v = self.view
        if self.grip is not None:
            new = self.grip["item"].entity.moved_grip(self.grip["index"], _pt(p))
            self.preview.setPath(preview_shape(new, v.catalog) if new is not None else QPainterPath())
            return True
        if self.drag is None:
            if e is not None:
                v.set_hover_grip(v.grip_at(e.position()))
                handle = v.gizmo.handle_at(v, e.position())
                v.gizmo.set_hover(handle)
                v.viewport().setCursor(Qt.CursorShape.SizeAllCursor if handle else self.cursor)
            return False
        d = self._delta(p)
        for it in self.drag["items"]:
            it.setPos(self.drag["base"][it] + d)
        v.gizmo.setPos(self.drag["gizmo"] + d)
        return True

    def release(self, e, p):
        if self.grip is not None and e.button() == Qt.MouseButton.LeftButton:
            g, self.grip = self.grip, None
            self._clear_preview()
            ent = g["item"].entity
            new = ent.moved_grip(g["index"], _pt(p))
            if new is not None and new != ent:
                self.doc.undo_stack.push(ReplaceEntities(self.doc, [new], tr("Editar por grip")))
            self.view.update_gizmo()
            return True
        if self.drag is None or e.button() != Qt.MouseButton.LeftButton:
            return False
        d = self._delta(p)
        self._restore()
        if math.hypot(d.x(), d.y()) > MIN_SIZE:
            moved = [it.entity.translated(d.x(), d.y()) for it in self.drag["items"]]
            self.doc.undo_stack.push(ReplaceEntities(self.doc, moved, tr("Mover {n} objeto(s)").format(n=len(moved))))
        self.drag = None
        self.view.update_gizmo()
        return True

    def _restore(self):
        for it in self.drag["items"]:
            it.setPos(self.drag["base"][it])
        self.view.gizmo.setPos(self.drag["gizmo"])
        self.view.exclude_from_snap([])

    def cancel(self):
        if self.grip is not None:
            self.grip = None
            self._clear_preview()
            self.view.update_gizmo()
            return True
        if self.drag is None:
            return False
        self._restore()
        self.drag = None
        return True


def preview_shape(e, catalog) -> QPainterPath:
    """Contorno de uma entidade (ainda não desenhada) para prévias."""
    if isinstance(e, Plant):
        sp = catalog.get(e.species)
        simbolo, drawing = plan_args(sp)
        outline, _ = symbol_paths(simbolo, e.canopy / 2, drawing)
        return outline.translated(*e.position)
    path = entity_path(e)
    fill = entity_fill(e)
    if fill is not None:
        path.addPath(fill)
    return path


def boundary_at(view, p: QPointF):
    """Contorno fechado (com furos) em volta de ``p``, a partir do que está visível."""
    view_rect = view.mapToScene(view.viewport().rect()).boundingRect()
    cands = [it.entity for it in view.items_by_id.values()
             if it.isVisible() and not isinstance(it.entity, (Plant, Text, Hatch, PlantingArea, ElevationView))
             and it.sceneBoundingRect().intersects(view_rect)]
    return find_boundary(cands, _pt(p))


def _cutting_entities(view, rect: QRectF, exclude) -> list:
    """Primitivas de corte/limite: geometria visível em ``rect`` (sem plantas, textos e preenchimentos)."""
    prims = []
    for it in view.scene().items(rect):
        if (isinstance(it, EntityItem) and it is not exclude and it.isVisible()
                and not isinstance(it.entity, (Plant, Text, Hatch, PlantingArea, Dimension, ElevationView))):
            prims += it.entity.primitives()
    return prims


class DrawTool(Tool):
    """Base para ferramentas que coletam pontos e mostram uma prévia."""

    def __init__(self, view):
        super().__init__(view)
        self.points: list[QPointF] = []
        self.preview: QGraphicsPathItem | None = None
        self.cursor_pos: QPointF | None = None

    def activate(self):
        self.preview = QGraphicsPathItem()
        self.preview.setPen(cosmetic_pen(theme.PREVIEW, 1, Qt.PenStyle.DashLine))
        self.preview.setZValue(1500)
        self.view.scene().addItem(self.preview)

    def deactivate(self):
        if self.preview is not None:
            self.view.scene().removeItem(self.preview)
            self.preview = None
        self.points.clear()

    def expects(self):
        return "point"

    def ref_point(self):
        return self.points[-1] if self.points else None

    def preview_path(self, cursor: QPointF) -> QPainterPath:
        return QPainterPath()

    def move(self, e, p):
        self.cursor_pos = QPointF(p)
        self.refresh_preview()
        return True

    def refresh_preview(self):
        if self.preview is not None and self.cursor_pos is not None:
            self.preview.setPath(self.preview_path(self.cursor_pos))

    def reset(self):
        self.points.clear()
        if self.preview is not None:
            self.preview.setPath(QPainterPath())
        self._hint_changed()

    def cancel(self):
        if not self.points:
            return False
        self.reset()
        return True

    def commit(self, entities, text):
        layer = self.doc.current_layer
        for ent in entities:
            ent.layer = layer
        self.doc.undo_stack.push(AddEntities(self.doc, entities, text))

    def press(self, e, p):
        if e.button() == Qt.MouseButton.RightButton:
            self.finish()
            return True
        if e.button() != Qt.MouseButton.LeftButton:
            return False
        return self.input_point(p)

    def input_point(self, p):
        self.add_point(QPointF(p))
        self._hint_changed()
        self.refresh_preview()
        return True

    def add_point(self, p: QPointF):
        raise NotImplementedError

    def finish(self):
        self.reset()


# --- desenho -------------------------------------------------------------

class LineTool(DrawTool):
    name = "line"

    def hint(self):
        if not self.points:
            return tr("Linha: primeiro ponto")
        return tr("Linha: próximo ponto (Enter, Esc ou botão direito encerram)")

    def add_point(self, p):
        if self.points and QLineF(self.points[-1], p).length() > MIN_SIZE:
            self.commit([Line(p1=_pt(self.points[-1]), p2=_pt(p))], tr("Linha"))
        self.points = [p]

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.points:
            path.moveTo(self.points[-1])
            path.lineTo(cursor)
        return path


class PolylineTool(DrawTool):
    name = "polyline"
    CLOSE_PX = 10

    def hint(self):
        if not self.points:
            return tr("Polilinha: primeiro vértice")
        return tr("Polilinha: próximo vértice [F = fechar] (Enter, duplo clique ou botão direito terminam)")

    def add_point(self, p):
        if len(self.points) >= 3:
            px = QLineF(self.points[0], p).length() / self.view.pixel_size()
            if px <= self.CLOSE_PX:
                self._commit(closed=True)
                return
        if not self.points or QLineF(self.points[-1], p).length() > MIN_SIZE:
            self.points.append(p)

    def input_text(self, s):
        if s.upper() in ("F", "FECHAR", "CLOSE") and len(self.points) >= 3:
            self._commit(closed=True)
            return True
        return False

    def double_click(self, e, p):
        if e.button() == Qt.MouseButton.LeftButton:
            self.finish()
            return True
        return super().double_click(e, p)

    def finish(self):
        self._commit(closed=False)

    def _commit(self, closed: bool):
        pts = [_pt(q) for q in self.points]
        if len(pts) >= (3 if closed else 2):
            self.commit([Polyline(vertices=pts, closed=closed)], tr("Polilinha"))
        self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.points:
            path.moveTo(self.points[0])
            for q in self.points[1:]:
                path.lineTo(q)
            path.lineTo(cursor)
        return path


class RectTool(DrawTool):
    name = "rect"

    def hint(self):
        return tr("Retângulo: primeiro canto") if not self.points else tr("Retângulo: canto oposto (ex.: @4,3)")

    def base_point(self):
        return None

    def add_point(self, p):
        if not self.points:
            self.points = [p]
            return
        a = self.points[0]
        if abs(p.x() - a.x()) > MIN_SIZE and abs(p.y() - a.y()) > MIN_SIZE:
            verts = [(a.x(), a.y()), (p.x(), a.y()), (p.x(), p.y()), (a.x(), p.y())]
            self.commit([Polyline(vertices=verts, closed=True)], tr("Retângulo"))
        self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.points:
            path.addRect(QRectF(self.points[0], cursor).normalized())
        return path


class CircleTool(DrawTool):
    name = "circle"

    def hint(self):
        return tr("Círculo: centro") if not self.points else tr("Círculo: raio (digite o valor ou clique um ponto)")

    def expects(self):
        return "point_value" if self.points else "point"

    def base_point(self):
        return None

    def add_point(self, p):
        if not self.points:
            self.points = [p]
            return
        self._commit(QLineF(self.points[0], p).length())

    def input_value(self, v):
        if not self.points:
            return False
        self._commit(v)
        return True

    def _commit(self, r):
        if r > MIN_SIZE:
            self.commit([Circle(center=_pt(self.points[0]), radius=r)], tr("Círculo"))
        self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.points:
            c = self.points[0]
            r = QLineF(c, cursor).length()
            path.addEllipse(c, r, r)
            path.moveTo(c)
            path.lineTo(cursor)
        return path


class ArcTool(DrawTool):
    name = "arc"

    def hint(self):
        return (tr("Arco: ponto inicial"), tr("Arco: segundo ponto"), tr("Arco: ponto final"))[len(self.points)]

    def add_point(self, p):
        self.points.append(p)
        if len(self.points) == 3:
            res = arc_from_3_points(*(_pt(q) for q in self.points))
            if res is not None:
                c, r, a0, a1 = res
                self.commit([Arc(center=c, radius=r, start=a0, end=a1)], tr("Arco"))
            self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if len(self.points) == 1:
            path.moveTo(self.points[0])
            path.lineTo(cursor)
        elif len(self.points) == 2:
            res = arc_from_3_points(_pt(self.points[0]), _pt(self.points[1]), _pt(cursor))
            if res is not None:
                c, r, a0, a1 = res
                add_arc(path, c, r, a0, (a1 - a0) % 360 or 360)
        return path


class TextTool(DrawTool):
    name = "text"
    height = 0.25

    def hint(self):
        return tr("Texto: ponto de inserção (digite um número para mudar a altura; atual {height} m)").format(
            height=fmt(TextTool.height))

    def expects(self):
        return "point_value"

    def base_point(self):
        return None

    def input_value(self, v):
        if v <= 0:
            return False
        TextTool.height = v
        self._hint_changed()
        return True

    def add_point(self, p):
        text, ok = QInputDialog.getMultiLineText(self.view, tr("Texto"), tr("Conteúdo:"))
        if ok and text.strip():
            self.commit([Text(position=_pt(p), text=text.rstrip("\n"), height=TextTool.height)], tr("Texto"))
        self.view.setFocus()

    def preview_path(self, cursor):
        h = TextTool.height
        path = QPainterPath()
        path.addRect(QRectF(cursor.x(), cursor.y(), h * 4, h))
        return path


class DimensionTool(DrawTool):
    name = "dimension"
    text_height = 0.2

    def hint(self):
        return (tr("Cota: primeiro ponto"), tr("Cota: segundo ponto"),
                tr("Cota: posição da linha de cota (clique ou digite o afastamento)"))[len(self.points)]

    def expects(self):
        return "point_value" if len(self.points) == 2 else "point"

    def base_point(self):
        return self.points[0] if len(self.points) == 1 else None

    def _dim(self, offset) -> Dimension:
        return Dimension(p1=_pt(self.points[0]), p2=_pt(self.points[1]), offset=offset,
                         text_height=DimensionTool.text_height)

    def _offset_for(self, p: QPointF) -> float:
        a, b = _pt(self.points[0]), _pt(self.points[1])
        L = math.dist(a, b) or 1.0
        return point_side(a, b, _pt(p)) / L

    def add_point(self, p):
        if len(self.points) < 2:
            if not self.points or QLineF(self.points[0], p).length() > MIN_SIZE:
                self.points.append(p)
            return
        self._commit(self._offset_for(p))

    def input_value(self, v):
        if len(self.points) != 2:
            return False
        side = 1 if self.cursor_pos is None or self._offset_for(self.cursor_pos) >= 0 else -1
        self._commit(abs(v) * side)
        return True

    def _commit(self, offset):
        self.commit([self._dim(offset)], tr("Cota"))
        self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if len(self.points) == 1:
            path.moveTo(self.points[0])
            path.lineTo(cursor)
        elif len(self.points) == 2:
            d = self._dim(self._offset_for(cursor))
            path = entity_path(d)
            path.addPath(entity_fill(d))
        return path


HATCH_KEYS = {"S": "solid", "D": "diagonal", "X": "cross", "L": "horizontal", "G": "grass", "P": "dots",
              "PE": "gravel"}


class HatchTool(DrawTool):
    name = "hatch"
    pattern = "grass"
    scale = 1.0
    angle = 0.0

    def hint(self):
        opts = " ".join(f"{k}={HATCH_PATTERNS[v]}" for k, v in HATCH_KEYS.items())
        return tr("Hachura ({pattern}, módulo {scale} m): clique dentro de uma área fechada "
                  "[{opts}; número = módulo]").format(pattern=HATCH_PATTERNS[HatchTool.pattern],
                                                      scale=fmt(HatchTool.scale), opts=opts)

    def expects(self):
        return "point_value"

    def wants_snap(self):
        return False

    def input_text(self, s):
        pat = HATCH_KEYS.get(s.upper())
        if pat is None:
            return False
        HatchTool.pattern = pat
        self._hint_changed()
        return True

    def input_value(self, v):
        if v <= 0:
            return False
        HatchTool.scale = v
        self._hint_changed()
        return True

    def add_point(self, p):
        loops = boundary_at(self.view, p)
        if not loops:
            self.message(tr("Hachura: nenhuma área fechada encontrada nesse ponto."))
            return
        h = Hatch(loops=loops, pattern=HatchTool.pattern, scale=HatchTool.scale, angle=HatchTool.angle)
        self.commit([h], tr("Hachura"))
        self.message(tr("Hachura criada: área {area} m².").format(area=fmt(h.area)))


class PlantTool(DrawTool):
    name = "plant"

    def __init__(self, view, species_id: str):
        super().__init__(view)
        self.species = view.catalog.get(species_id)

    def hint(self):
        return tr("Planta: {name}. Clique para posicionar; Esc encerra.").format(name=self.species.nome_popular)

    def base_point(self):
        return None

    def add_point(self, p):
        self.view.place_plant(self.species.id, p)

    def preview_path(self, cursor):
        outline, details = symbol_paths(self.species.simbolo, self.species.copa / 2, self.species.desenho_planta)
        path = QPainterPath(outline)
        path.addPath(details)
        return path.translated(cursor)

    def finish(self):
        pass

    def press(self, e, p):
        if e.button() == Qt.MouseButton.RightButton:
            self.view.escape()
            return True
        return super().press(e, p)

    def double_click(self, e, p):
        return True  # evita inserir duas plantas no mesmo ponto


class DistanceTool(DrawTool):
    name = "distance"

    def hint(self):
        return tr("Medir: primeiro ponto") if not self.points else tr("Medir: segundo ponto")

    def add_point(self, p):
        if not self.points:
            self.points = [p]
            return
        a, b = self.points[0], p
        dx, dy = b.x() - a.x(), b.y() - a.y()
        self.message(tr("Distância {dist} m · ΔX {dx} · ΔY {dy} · ângulo {angle}°").format(
            dist=fmt(math.hypot(dx, dy), 3), dx=fmt(dx, 3), dy=fmt(dy, 3), angle=fmt(angle_of(_pt(a), _pt(b)), 1)))
        self.reset()

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.points:
            path.moveTo(self.points[0])
            path.lineTo(cursor)
        return path


# --- edição --------------------------------------------------------------

class EditTool(DrawTool):
    """Ferramenta que opera sobre uma seleção (pré-selecionada ou escolhida agora)."""

    label = ""

    def activate(self):
        super().activate()
        self.targets = self.view.selected_items()
        self.selecting = not self.targets
        if not self.selecting:
            self.on_targets()

    def drag_mode(self):
        return RUBBER_BAND if self.selecting else NO_DRAG

    def hint(self):
        if self.selecting:
            return tr("{label}: selecione objetos e pressione Enter").format(label=self.label)
        return self.step_hint()

    def step_hint(self) -> str:
        return ""

    def expects(self):
        return "none" if self.selecting else self.step_expects()

    def step_expects(self) -> str:
        return "point"

    def wants_snap(self):
        return not self.selecting

    def press(self, e, p):
        if self.selecting:
            if e.button() == Qt.MouseButton.RightButton:
                self._end_selection()
                return True
            return self.view.click_select(e)
        return super().press(e, p)

    def double_click(self, e, p):
        if self.selecting:
            return self.press(e, p)
        return super().double_click(e, p)

    def move(self, e, p):
        if self.selecting:
            return False
        return super().move(e, p)

    def input_point(self, p):
        if self.selecting:
            return False
        return super().input_point(p)

    def finish(self):
        if self.selecting:
            self._end_selection()
        else:
            self.view.request_select()

    def _end_selection(self):
        items = self.view.selected_items()
        if not items:
            return
        self.targets = items
        self.selecting = False
        self.view.setDragMode(self.drag_mode())
        self.on_targets()
        self._hint_changed()

    def on_targets(self):
        pass

    def entities(self):
        return [it.entity for it in self.targets if it.entity.id in self.doc.entities]


class TransformTool(EditTool):
    """Base para mover/copiar/rotacionar/escalar/espelhar com prévia fantasma."""

    copies = False
    repeat = False

    def on_targets(self):
        self.ghost = QPainterPath()
        for it in self.targets:
            self.ghost.addPath(it.ghost_path())

    def transform_for(self, p: QPointF) -> Affine | None:
        raise NotImplementedError

    def preview_path(self, cursor):
        if self.selecting or not self.points:
            return QPainterPath()
        t = self.transform_for(cursor)
        path = qtransform(t).map(self.ghost) if t is not None else QPainterPath()
        path.moveTo(self.points[0])
        path.lineTo(cursor)
        return path

    def add_point(self, p):
        if not self.points:
            self.points = [p]
            return
        t = self.transform_for(p)
        if t is not None:
            self.apply(t)

    def apply(self, t: Affine):
        ents = self.entities()
        if not ents:
            self.view.request_select()
            return
        if self.copies:
            self.doc.undo_stack.push(AddEntities(self.doc, [e.transformed(t).copy_new_id() for e in ents],
                                                 tr("{label} {n} objeto(s)").format(label=self.label, n=len(ents))))
        else:
            self.doc.undo_stack.push(ReplaceEntities(self.doc, [e.transformed(t) for e in ents],
                                                     tr("{label} {n} objeto(s)").format(label=self.label, n=len(ents))))
        if self.repeat:
            self.refresh_preview()
        else:
            self.view.request_select()


class MoveTool(TransformTool):
    name = "move"
    label = tr("Mover")

    def step_hint(self):
        return tr("Mover: ponto base") if not self.points else tr("Mover: ponto de destino (ex.: @2,0)")

    def transform_for(self, p):
        b = self.points[0]
        return Affine.translation(p.x() - b.x(), p.y() - b.y())


class CopyTool(MoveTool):
    name = "copy"
    label = tr("Copiar")
    copies = True
    repeat = True

    def step_hint(self):
        return tr("Copiar: ponto base") if not self.points else tr("Copiar: destino (repete; Enter encerra)")


class RotateTool(TransformTool):
    name = "rotate"
    label = tr("Rotacionar")

    def step_hint(self):
        return (tr("Rotacionar: ponto base") if not self.points
                else tr("Rotacionar: ângulo (digite em graus ou clique)"))

    def step_expects(self):
        return "point_value" if self.points else "point"

    def transform_for(self, p):
        b = self.points[0]
        if QLineF(b, p).length() < MIN_SIZE:
            return None
        return Affine.rotation(angle_of(_pt(b), _pt(p)), _pt(b))

    def input_value(self, v):
        if not self.points:
            return False
        self.apply(Affine.rotation(v, _pt(self.points[0])))
        return True


class ScaleTool(TransformTool):
    name = "scale"
    label = tr("Escalar")

    def step_hint(self):
        return (tr("Escalar: ponto base") if not self.points
                else tr("Escalar: fator (digite ou clique; distância = fator)"))

    def step_expects(self):
        return "point_value" if self.points else "point"

    def transform_for(self, p):
        s = QLineF(self.points[0], p).length()
        return Affine.scaling(s, _pt(self.points[0])) if s > MIN_SIZE else None

    def input_value(self, v):
        if not self.points or v <= 0:
            return False
        self.apply(Affine.scaling(v, _pt(self.points[0])))
        return True


class MirrorTool(TransformTool):
    name = "mirror"
    label = tr("Espelhar")
    copies = True

    def step_hint(self):
        return (tr("Espelhar: primeiro ponto do eixo") if not self.points
                else tr("Espelhar: segundo ponto do eixo (os originais são mantidos)"))

    def transform_for(self, p):
        if QLineF(self.points[0], p).length() < MIN_SIZE:
            return None
        return Affine.mirror(_pt(self.points[0]), _pt(p))


class ExplodeTool(EditTool):
    name = "explode"
    label = tr("Explodir")

    def on_targets(self):
        ents = self.entities()
        removed, added = [], []
        for e in ents:
            parts = explode_entity(e)
            if parts:
                removed.append(e.id)
                added += parts
        if removed:
            stack = self.doc.undo_stack
            stack.beginMacro(tr("Explodir {n} objeto(s)").format(n=len(removed)))
            stack.push(RemoveEntities(self.doc, removed))
            stack.push(AddEntities(self.doc, added))
            stack.endMacro()
            self.message(tr("Explodir: {n} objeto(s) em {parts}.").format(n=len(removed), parts=len(added)))
        else:
            self.message(tr("Explodir: nada a decompor (polilinhas, cotas e hachuras podem ser explodidas)."))
        self.view.request_select()


class EraseTool(EditTool):
    name = "erase"
    label = tr("Apagar")

    def on_targets(self):
        ids = [e.id for e in self.entities()]
        if ids:
            self.doc.undo_stack.push(RemoveEntities(self.doc, ids, tr("Excluir {n} objeto(s)").format(n=len(ids))))
        self.view.request_select()


class OffsetTool(DrawTool):
    name = "offset"
    distance = 1.0

    def __init__(self, view):
        super().__init__(view)
        self.state = "dist"
        self.source = None

    def hint(self):
        d = fmt(OffsetTool.distance)
        if self.state == "dist":
            return tr("Offset: distância (digite ou clique dois pontos; Enter usa {d} m)").format(d=d)
        if self.state == "pick":
            return tr("Offset ({d} m): selecione linha, polilinha, círculo ou arco (Enter encerra)").format(d=d)
        return tr("Offset: clique do lado desejado")

    def expects(self):
        return "point_value" if self.state == "dist" else "point"

    def wants_snap(self):
        return self.state == "dist"

    def input_value(self, v):
        if self.state != "dist" or v <= 0:
            return False
        OffsetTool.distance = v
        self.state = "pick"
        self._hint_changed()
        return True

    def add_point(self, p):
        if self.state == "dist":
            if not self.points:
                self.points = [p]
                return
            d = QLineF(self.points[0], p).length()
            self.points.clear()
            if d > MIN_SIZE:
                OffsetTool.distance = d
                self.state = "pick"
            return
        if self.state == "pick":
            it = self.view.pick(p, OFFSET_KINDS)
            if it is not None:
                self.source = it.entity
                self.state = "side"
            return
        res = offset_entity(self.source, OffsetTool.distance, _pt(p))
        if res is not None:
            self.doc.undo_stack.push(AddEntities(self.doc, [res], tr("Offset")))
        self.state = "pick"
        self.source = None

    def preview_path(self, cursor):
        if self.state == "dist" and self.points:
            path = QPainterPath()
            path.moveTo(self.points[0])
            path.lineTo(cursor)
            return path
        if self.state == "side" and self.source is not None:
            res = offset_entity(self.source, OffsetTool.distance, _pt(cursor))
            if res is not None:
                return entity_path(res)
        return QPainterPath()

    def finish(self):
        if self.state == "dist":
            self.state = "pick"
            self._hint_changed()
        else:
            self.view.request_select()

    def cancel(self):
        if self.state == "side":
            self.state = "pick"
            self.source = None
            self._hint_changed()
            self.refresh_preview()
            return True
        return super().cancel()


# --- paisagismo -----------------------------------------------------------

class PlantingTool(DrawTool):
    """Maciço: clique dentro de uma área fechada para plantá-la em malha."""

    name = "planting"
    layout = "triangular"

    def __init__(self, view, species_id: str):
        super().__init__(view)
        self.species = view.catalog.get(species_id)
        self.spacing = self.species.copa

    def hint(self):
        lay = PLANTING_LAYOUTS[PlantingTool.layout].split(" ")[0].lower()
        return tr("Maciço de {name} (espaçamento {spacing} m, {layout}): clique dentro de uma área fechada "
                  "[número = espaçamento; T = triangular, Q = quadrado]").format(
            name=self.species.nome_popular, spacing=fmt(self.spacing), layout=lay)

    def expects(self):
        return "point_value"

    def wants_snap(self):
        return False

    def input_value(self, v):
        if v <= 0:
            return False
        self.spacing = v
        self._hint_changed()
        return True

    def input_text(self, s):
        lay = {"T": "triangular", "Q": "square"}.get(s.upper())
        if lay is None:
            return False
        PlantingTool.layout = lay
        self._hint_changed()
        return True

    def add_point(self, p):
        loops = boundary_at(self.view, p)
        if not loops:
            self.message(tr("Maciço: nenhuma área fechada encontrada nesse ponto."))
            return
        pa = PlantingArea(loops=loops, species=self.species.id, spacing=self.spacing, layout=PlantingTool.layout)
        if pa.count == 0:
            self.message(tr("Maciço: a área é pequena demais para esse espaçamento."))
            return
        self.commit([pa], tr("Maciço de {name}").format(name=self.species.nome_popular))
        self.message(tr("Maciço: {count} mudas de {name} em {area} m² ({density} mudas/m²).").format(
            count=pa.count, name=self.species.nome_popular, area=fmt(pa.area), density=fmt(pa.density, 1)))

    def finish(self):
        self.view.request_select()


class PlantRowTool(DrawTool):
    """Plantas em linha ao longo de um caminho existente (cerca viva, alameda)."""

    name = "plantrow"
    from_ends = False

    def __init__(self, view, species_id: str):
        super().__init__(view)
        self.species = view.catalog.get(species_id)
        self.spacing = self.species.copa
        self.path_item = None

    def hint(self):
        if self.path_item is None:
            return tr("Plantas em linha ({name}): clique numa linha, polilinha, arco ou círculo").format(
                name=self.species.nome_popular)
        mode = tr("das pontas") if PlantRowTool.from_ends else tr("centralizado")
        n = len(self._positions())
        return tr("Plantas em linha: {n} × {name} a cada {spacing} m ({mode}). Enter confirma "
                  "[número = espaçamento; P = pontas/centralizado]").format(
            n=n, name=self.species.nome_popular, spacing=fmt(self.spacing), mode=mode)

    def expects(self):
        return "point" if self.path_item is None else "value"

    def wants_snap(self):
        return False

    def _positions(self):
        if self.path_item is None:
            return []
        return distribute_along(self.path_item.entity, self.spacing, PlantRowTool.from_ends)

    def add_point(self, p):
        if self.path_item is None:
            self.path_item = self.view.pick(p, PATH_KINDS)
        self.refresh_preview()

    def input_value(self, v):
        if self.path_item is None or v <= 0:
            return False
        self.spacing = v
        self._hint_changed()
        self.refresh_preview()
        return True

    def input_text(self, s):
        if s.upper() != "P" or self.path_item is None:
            return False
        PlantRowTool.from_ends = not PlantRowTool.from_ends
        self._hint_changed()
        self.refresh_preview()
        return True

    def refresh_preview(self):
        if self.preview is None:
            return
        path = QPainterPath()
        outline, _ = symbol_paths(self.species.simbolo, self.species.copa / 2, self.species.desenho_planta)
        for x, y in self._positions():
            path.addPath(outline.translated(x, y))
        self.preview.setPath(path)

    def finish(self):
        if self.path_item is None:
            self.view.request_select()
            return
        sp = self.species
        plants = [Plant(position=pos, species=sp.id, canopy=sp.copa, height=sp.altura) for pos in self._positions()]
        if plants:
            self.commit(plants, tr("{n} × {name} em linha").format(n=len(plants), name=sp.nome_popular))
            self.message(tr("Plantas em linha: {n} × {name}.").format(n=len(plants), name=sp.nome_popular))
        self.path_item = None
        self.reset()

    def cancel(self):
        if self.path_item is None:
            return False
        self.path_item = None
        self.reset()
        return True


class TrimTool(DrawTool):
    name = "trim"

    def hint(self):
        return tr("Aparar: clique no trecho a remover (repete; Enter encerra)")

    def wants_snap(self):
        return False

    def add_point(self, p):
        it = self.view.pick(p, TRIM_KINDS)
        if it is None:
            return
        cutters = _cutting_entities(self.view, it.sceneBoundingRect(), it)
        parts = trim_entity(it.entity, _pt(p), cutters)
        if parts is None:
            self.message(tr("Aparar: nenhuma interseção com outros objetos."))
            return
        replace_with(self.doc, it.entity, parts, tr("Aparar"))

    def finish(self):
        self.view.request_select()


class ExtendTool(DrawTool):
    name = "extend"

    def hint(self):
        return tr("Estender: clique perto da ponta a estender (repete; Enter encerra)")

    def wants_snap(self):
        return False

    def add_point(self, p):
        it = self.view.pick(p, EXTEND_KINDS)
        if it is None:
            return
        view_rect = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        new = extend_entity(it.entity, _pt(p), _cutting_entities(self.view, view_rect, it))
        if new is None:
            self.message(tr("Estender: nenhum limite visível nessa direção."))
            return
        self.doc.undo_stack.push(ReplaceEntities(self.doc, [new], tr("Estender")))

    def finish(self):
        self.view.request_select()


def replace_with(doc, old, parts, text):
    stack = doc.undo_stack
    stack.beginMacro(text)
    stack.push(RemoveEntities(doc, [old.id]))
    if parts:
        stack.push(AddEntities(doc, parts))
    stack.endMacro()


class LabelTool(EditTool):
    """Rótulo de plantas: texto com a quantidade e linhas de chamada."""

    name = "label"
    label = tr("Rótulo")

    def entities(self):
        return [e for e in super().entities() if isinstance(e, (Plant, PlantingArea))]

    def on_targets(self):
        if not self.entities():
            self.message(tr("Rótulo: selecione plantas ou maciços."))
            self.view.request_select()

    def step_hint(self):
        return tr("Rótulo: clique a posição do texto")

    def _lines(self) -> list[str]:
        counts: dict[str, int] = {}
        for e in self.entities():
            counts[e.species] = counts.get(e.species, 0) + (e.count if isinstance(e, PlantingArea) else 1)
        out = []
        for sid, n in counts.items():
            sp = self.view.catalog.get(sid)
            out.append(f"{n} {sp.nome_popular if sp else sid}")
        return out

    def _leaders(self, p: QPointF) -> list[tuple]:
        P = _pt(p)
        segs = []
        for e in self.entities():
            if isinstance(e, Plant):
                c, r = e.position, e.canopy / 2
                d = math.dist(c, P)
                if d <= r:
                    continue
                end = (c[0] + (P[0] - c[0]) * r / d, c[1] + (P[1] - c[1]) * r / d)
            else:
                end = min((nearest_on(pr, P) for pr in e.primitives()), key=lambda q: math.dist(q, P))
            segs.append((P, end))
        return segs

    def preview_path(self, cursor):
        path = QPainterPath()
        if self.selecting:
            return path
        for a, b in self._leaders(cursor):
            path.moveTo(*a)
            path.lineTo(*b)
        h = TextTool.height
        path.addPath(entity_fill(Text(position=(cursor.x() + h * 0.4, cursor.y() + h * 0.4),
                                      text="\n".join(self._lines()), height=h)))
        return path

    def add_point(self, p):
        h = TextTool.height
        ents = [Line(p1=a, p2=b) for a, b in self._leaders(p)]
        ents.append(Text(position=(p.x() + h * 0.4, p.y() + h * 0.4), text="\n".join(self._lines()), height=h))
        self.commit(ents, tr("Rótulo de plantas"))
        self.view.request_select()


# --- topografia -----------------------------------------------------------

class ContourTool(PolylineTool):
    """Curva de nível: como a polilinha, com cota. Digite um número para mudar a cota."""

    name = "contour"
    elevation = 0.0
    interval = 1.0  # equidistância: a próxima curva sobe esse tanto

    def hint(self):
        z = fmt(ContourTool.elevation)
        if not self.points:
            return tr("Curva de nível (cota {z} m): primeiro vértice [número = cota; próxima curva +{interval} m]"
                      ).format(z=z, interval=fmt(ContourTool.interval))
        return tr("Curva de nível (cota {z} m): próximo vértice [F = fechar] (Enter termina)").format(z=z)

    def expects(self):
        return "point_value" if not self.points else "point"

    def input_value(self, v):
        if self.points:
            return False
        ContourTool.elevation = v
        self._hint_changed()
        return True

    def _commit(self, closed: bool):
        pts = [_pt(q) for q in self.points]
        if len(pts) >= (3 if closed else 2):
            self.commit([Contour(vertices=pts, closed=closed, elevation=ContourTool.elevation)],
                        tr("Curva de nível {z}").format(z=fmt(ContourTool.elevation)))
            ContourTool.elevation += ContourTool.interval
        self.reset()


class SpotHeightTool(DrawTool):
    name = "spot"
    elevation = 0.0

    def hint(self):
        return tr("Cota de nível ({z} m): clique o ponto [número = cota]").format(z=fmt(SpotHeightTool.elevation))

    def expects(self):
        return "point_value"

    def base_point(self):
        return None

    def input_value(self, v):
        SpotHeightTool.elevation = v
        self._hint_changed()
        return True

    def add_point(self, p):
        self.commit([SpotHeight(position=_pt(p), elevation=SpotHeightTool.elevation)],
                    tr("Cota de nível {z}").format(z=fmt(SpotHeightTool.elevation)))

    def preview_path(self, cursor):
        sh = SpotHeight(position=_pt(cursor), elevation=SpotHeightTool.elevation)
        path = entity_path(sh)
        path.addPath(entity_fill(sh))
        return path


def next_view_name(doc) -> str:
    used = {e.name for e in doc.entities.values() if isinstance(e, ElevationView)}
    letters = [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    return next((n for n in letters if n not in used),
                next(f"V{i}" for i in range(1, len(used) + 2) if f"V{i}" not in used))


class ElevationTool(DrawTool):
    """Vista de frente: linha de corte, lado para onde olha (e profundidade) e posição do desenho."""

    name = "elevation"
    depth = 20.0

    def __init__(self, view):
        super().__init__(view)
        self.side = 1
        self._ghost = QPainterPath()
        self._ev: ElevationView | None = None

    def hint(self):
        n = len(self.points)
        if n == 0:
            return tr("Vista: primeiro ponto da linha de corte")
        if n == 1:
            return tr("Vista: segundo ponto da linha de corte")
        if n == 2:
            d = tr("sem limite") if ElevationTool.depth <= 0 else f"{fmt(ElevationTool.depth)} m"
            return tr("Vista: clique do lado para onde a vista olha "
                      "[profundidade {d}; número = profundidade, 0 = sem limite]").format(d=d)
        return tr("Vista: clique onde colocar o desenho (canto inferior esquerdo)")

    def expects(self):
        return "point_value" if len(self.points) == 2 else "point"

    def base_point(self):
        return self.points[0] if len(self.points) == 1 else None

    def input_value(self, v):
        if len(self.points) != 2:
            return False
        ElevationTool.depth = max(0.0, v)
        self._hint_changed()
        self.refresh_preview()
        return True

    def _side_of(self, p: QPointF) -> int:
        return 1 if point_side(_pt(self.points[0]), _pt(self.points[1]), _pt(p)) >= 0 else -1

    def _base_view(self, side: int) -> ElevationView:
        p1, p2 = _pt(self.points[0]), _pt(self.points[1])
        L = math.dist(p1, p2)
        th = max(0.25, round(L / 50 / 0.05) * 0.05)
        return ElevationView(p1=p1, p2=p2, side=side, depth=ElevationTool.depth, origin=(0.0, 0.0),
                             name=next_view_name(self.doc), text_height=th)

    def add_point(self, p):
        n = len(self.points)
        if n < 2:
            if n == 1 and QLineF(self.points[0], p).length() < MIN_SIZE:
                return
            self.points.append(p)
            return
        if n == 2:
            self.side = self._side_of(p)
            ev = self._base_view(self.side)
            data = elevation_data(self.doc, self.view.catalog, ev)
            low = min(q[1] for q in data.profile)
            ev = replace(ev, datum=low)  # o ponto mais baixo do perfil fica na base do desenho
            data = elevation_data(self.doc, self.view.catalog, ev)
            b = data.bounds()
            self._ev = replace(ev, extent=(b[3] - b[1]) if b else 10.0)
            ghost = QPainterPath()
            if data.profile:
                ghost.moveTo(*data.profile[0])
                for q in data.profile[1:]:
                    ghost.lineTo(*q)
            for pl in data.plants[-400:]:  # prévia leve: só as mais próximas
                for sh in pl.shapes:
                    if sh.closed:
                        ghost.addPath(shape_path(sh))
            ghost.addPath(elevation_box(self._ev, data))
            self._ghost = ghost
            self.points.append(p)
            return
        ev = replace(self._ev, origin=_pt(p))
        self.commit([ev], tr("Vista {name}").format(name=ev.name))
        n_plants = len(elevation_data(self.doc, self.view.catalog, ev).plants)
        self.message(tr("Vista {name}: {n} planta(s). Ajuste lado, profundidade e cota em Propriedades.").format(
            name=ev.name, n=n_plants))
        self.reset()

    def preview_path(self, cursor):
        n = len(self.points)
        path = QPainterPath()
        if n == 0:
            return path
        if n == 1:
            path.moveTo(self.points[0])
            path.lineTo(cursor)
            return path
        side = self._side_of(cursor) if n == 2 else self.side
        ev = self._base_view(side) if n == 2 else self._ev
        mk = marker_geometry(ev)
        path.moveTo(*ev.p1)
        path.lineTo(*ev.p2)
        for a, tip, b in mk["arrows"]:
            path.moveTo(*a)
            path.lineTo(*tip)
            path.lineTo(*b)
        if n == 2 and ElevationTool.depth > 0:  # faixa que entra na vista
            u, nn, _L = frame(ev)
            d = ElevationTool.depth
            far1 = (ev.p1[0] + nn[0] * d, ev.p1[1] + nn[1] * d)
            far2 = (ev.p2[0] + nn[0] * d, ev.p2[1] + nn[1] * d)
            path.moveTo(*ev.p1)
            path.lineTo(*far1)
            path.lineTo(*far2)
            path.lineTo(*ev.p2)
        if n == 3:
            path.addPath(self._ghost.translated(cursor))
        return path

    def reset(self):
        self._ev = None
        self._ghost = QPainterPath()
        super().reset()
