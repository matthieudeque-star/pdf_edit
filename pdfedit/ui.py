"""Interface graphique PySide6 : canvas fluide (rendu à la demande + cache), outils, miniatures."""
from __future__ import annotations

import bisect
import os
import sys
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont, QIcon, QImage, QKeySequence,
                           QPainter, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QColorDialog, QComboBox,
                               QDockWidget, QDoubleSpinBox, QFileDialog, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                               QPlainTextEdit, QScrollArea, QToolBar, QWidget)

from .core import EditError, PdfDoc, fitz, style_of

MARGIN, GAP, CACHE_PAGES = 18, 14, 14
UI_FONTS = {"sans": "Arial", "serif": "Times New Roman", "mono": "Courier New"}
TOOLS = {  # id -> (libellé, raccourci, aide)
    "edit": ("Éditer le texte", "Ctrl+1", "Cliquez sur un bloc de texte pour le modifier (Ctrl+Entrée ou clic ailleurs = valider, Échap = annuler)."),
    "text": ("Ajouter du texte", "Ctrl+2", "Cliquez où placer le texte."),
    "highlight": ("Surligner", "Ctrl+3", "Glissez sur le texte à surligner."),
    "rect": ("Rectangle", "Ctrl+4", "Glissez pour dessiner un rectangle (couleur choisie)."),
    "erase": ("Gomme", "Ctrl+5", "Glissez sur une zone à effacer (le texte dessous est supprimé)."),
    "image": ("Image", "Ctrl+6", "Glissez la zone, puis choisissez l'image."),
}


class InlineEditor(QPlainTextEdit):
    """Zone de saisie posée sur la page ; valide à la perte du focus ou Ctrl+Entrée."""
    done = Signal(str, bool)  # texte, validé ?

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._finished = False
        self.document().setDocumentMargin(2)
        self.textChanged.connect(self.fit)

    def finish(self, commit: bool) -> None:
        if self._finished:
            return
        self._finished = True
        self.done.emit(self.toPlainText(), commit)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.finish(False)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.finish(True)
        else:
            super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.finish(True)

    def fit(self) -> None:
        h = int(self.document().size().height()) + 8
        self.setFixedHeight(max(self.minimumHeight(), h))


class Canvas(QWidget):
    edited = Signal()
    message = Signal(str)
    error = Signal(str)
    pageChanged = Signal(int)

    def __init__(self, area: QScrollArea):
        super().__init__()
        self.area = area
        self.pdf: PdfDoc | None = None
        self.zoom = 1.25
        self.tool = "edit"
        self.opt_family, self.opt_size = "sans", 12.0
        self.opt_bold = self.opt_italic = False
        self.opt_color = (0.0, 0.0, 0.0)
        self.sizes_pt: list[tuple[float, float]] = []
        self.tops: list[int] = []
        self.rects: list[QRect] = []
        self.cache: OrderedDict = OrderedDict()
        self.drag = None
        self.hover = None
        self.editor: InlineEditor | None = None
        self.hits: list = []
        self.hit_i = -1
        self._cur_page = -1
        self._prefetch_pending = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    # ------------------------------------------------------------------ document
    def set_doc(self, pdf: PdfDoc | None) -> None:
        self.close_editor(False)
        self.pdf, self.hits, self.hit_i = pdf, [], -1
        self.cache.clear()
        self.refresh_sizes()
        self.relayout()
        self.area.verticalScrollBar().setValue(0)
        self.update_current()

    def refresh_sizes(self) -> None:
        self.sizes_pt = [(r.width, r.height) for r in
                         (self.pdf.page_rect(i) for i in range(self.pdf.page_count))] if self.pdf else []

    def invalidate(self, pages: set | None) -> None:
        """Appelé après une modification : None = tout le document."""
        self.close_editor(False)
        if pages is None:
            self.cache.clear()
        else:
            for k in [k for k in self.cache if k[0] in pages]:
                del self.cache[k]
        self.refresh_sizes()
        self.relayout()
        self.hover = None
        self.update()

    # ------------------------------------------------------------------ géométrie
    def relayout(self) -> None:
        vp = self.area.viewport().size()
        if not self.pdf or not self.sizes_pt:
            self.tops, self.rects = [], []
            self.resize(vp)
            return
        z = self.zoom
        width = max(int(max(w for w, _ in self.sizes_pt) * z) + 2 * MARGIN, vp.width())
        y, self.tops, self.rects = MARGIN, [], []
        for w, h in self.sizes_pt:
            pw, ph = int(round(w * z)), int(round(h * z))
            self.rects.append(QRect((width - pw) // 2, y, pw, ph))
            self.tops.append(y)
            y += ph + GAP
        self.resize(width, y - GAP + MARGIN)

    def page_at(self, y: int) -> int:
        return max(0, min(bisect.bisect_right(self.tops, y) - 1, len(self.tops) - 1))

    def locate(self, pos):
        if not self.rects:
            return None
        pno = self.page_at(pos.y())
        r = self.rects[pno]
        if not r.contains(pos):
            return None
        return pno, QPointF((pos.x() - r.x()) / self.zoom, (pos.y() - r.y()) / self.zoom)

    def update_current(self) -> None:
        if not self.tops:
            return
        sb = self.area.verticalScrollBar()
        p = self.page_at(sb.value() + self.area.viewport().height() // 3)
        if p != self._cur_page:
            self._cur_page = p
            self.pageChanged.emit(p)

    def current_page(self) -> int:
        return max(0, self._cur_page)

    def goto_page(self, pno: int, y_pt: float = 0.0) -> None:
        if 0 <= pno < len(self.tops):
            y = self.tops[pno] + int(y_pt * self.zoom) - 60
            self.area.verticalScrollBar().setValue(max(0, y))

    # ------------------------------------------------------------------ zoom
    def set_zoom(self, z: float) -> None:
        z = max(0.25, min(5.0, z))
        if not self.pdf or abs(z - self.zoom) < 1e-3:
            return
        self.close_editor(True)
        sb, vph = self.area.verticalScrollBar(), self.area.viewport().height()
        yc = sb.value() + vph // 2
        pno = self.page_at(yc)
        frac = (yc - self.tops[pno]) / max(1, self.rects[pno].height())
        self.zoom = z
        self.cache.clear()
        self.relayout()
        QTimer.singleShot(0, lambda: sb.setValue(int(self.tops[pno] + frac * self.rects[pno].height() - vph // 2)))
        self.update()
        self.message.emit(f"Zoom {int(z * 100)} %")

    def fit_width(self) -> None:
        if self.sizes_pt:
            avail = self.area.viewport().width() - 2 * MARGIN
            self.set_zoom(avail / max(w for w, _ in self.sizes_pt))

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self.zoom * (1.1 ** (e.angleDelta().y() / 120)))
            e.accept()
        else:
            e.ignore()

    # ------------------------------------------------------------------ rendu
    def get_pixmap(self, pno: int) -> QPixmap:
        key = (pno, round(self.zoom * 1000))
        pm = self.cache.get(key)
        if pm is not None:
            self.cache.move_to_end(key)
            return pm
        dpr = self.devicePixelRatioF()
        try:
            pix = self.pdf.render(pno, self.zoom * dpr)
            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
            pm = QPixmap.fromImage(img)
        except Exception:  # page corrompue : on affiche une page blanche plutôt que de planter
            r = self.rects[pno]
            pm = QPixmap(int(r.width() * dpr), int(r.height() * dpr))
            pm.fill(QColor("white"))
        pm.setDevicePixelRatio(dpr)
        self.cache[key] = pm
        while len(self.cache) > CACHE_PAGES:
            self.cache.popitem(last=False)
        return pm

    def _schedule_prefetch(self) -> None:
        if not self._prefetch_pending:
            self._prefetch_pending = True
            QTimer.singleShot(40, self._prefetch)

    def _prefetch(self) -> None:
        self._prefetch_pending = False
        if not self.pdf or not self.tops:
            return
        sb = self.area.verticalScrollBar()
        lo, hi = self.page_at(sb.value()), self.page_at(sb.value() + self.area.viewport().height())
        for p in (hi + 1, lo - 1, hi + 2):
            if 0 <= p < len(self.tops) and (p, round(self.zoom * 1000)) not in self.cache:
                self.get_pixmap(p)
                self._schedule_prefetch()
                return

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(ev.rect(), QColor("#3a3d42"))
        if not self.pdf:
            p.setPen(QColor("#aab"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Ouvrez un PDF (Ctrl+O) ou glissez-déposez un fichier ici")
            return
        top, bottom = ev.rect().top(), ev.rect().bottom()
        for pno in range(self.page_at(top), self.page_at(bottom) + 1):
            r = self.rects[pno]
            if not r.intersects(ev.rect()):
                continue
            p.fillRect(r.translated(3, 3), QColor(0, 0, 0, 70))
            p.drawPixmap(r, self.get_pixmap(pno))
            self._paint_overlays(p, pno, r)
        self._schedule_prefetch()

    def _paint_overlays(self, p: QPainter, pno: int, r: QRect) -> None:
        z, o = self.zoom, r.topLeft()

        def px(rect):
            return QRectF(o.x() + rect.x0 * z, o.y() + rect.y0 * z, rect.width * z, rect.height * z)

        for i, (hp, hr) in enumerate(self.hits):
            if hp == pno:
                p.fillRect(px(hr), QColor(255, 140, 0, 130) if i == self.hit_i else QColor(255, 235, 0, 110))
        if self.hover and self.hover[0] == pno:
            p.setPen(QPen(QColor("#4c8bf5"), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(QColor(76, 139, 245, 40))
            p.drawRect(px(fitz.Rect(self.hover[1])))
        if self.drag and self.drag[0] == pno:
            color = {"highlight": QColor(255, 220, 0), "erase": QColor(200, 200, 200)}.get(
                self.tool, QColor.fromRgbF(*self.opt_color))
            fill = QColor(color)
            fill.setAlpha(70)
            p.setPen(QPen(color, 1.5, Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRect(QRectF(self.drag[1], self.drag[2]).normalized())

    # ------------------------------------------------------------------ souris
    def mousePressEvent(self, e):
        if not self.pdf or e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        hit = self.locate(pos)
        if hit is None:
            return
        pno, pt = hit
        if self.tool == "edit":
            block = self.pdf.block_at(pno, (pt.x(), pt.y()))
            if block:
                self._edit_block(pno, block)
            else:
                self.message.emit("Pas de texte à cet endroit (page scannée ? utilisez « Ajouter du texte »).")
        elif self.tool == "text":
            self._new_text(pno, pt)
        else:
            self.drag = [pno, QPointF(pos), QPointF(pos)]

    def mouseMoveEvent(self, e):
        if not self.pdf:
            return
        pos = e.position().toPoint()
        if self.drag:
            r = self.rects[self.drag[0]]
            self.drag[2] = QPointF(min(max(pos.x(), r.left()), r.right()), min(max(pos.y(), r.top()), r.bottom()))
            self.update()
            return
        hover = None
        if self.tool == "edit":
            hit = self.locate(pos)
            b = self.pdf.block_at(hit[0], (hit[1].x(), hit[1].y())) if hit else None
            hover = (hit[0], tuple(b.rect)) if b else None
        if hover != self.hover:
            self.hover = hover
            self.update()
        if self.tool == "text" or (self.tool == "edit" and hover):
            self.setCursor(Qt.CursorShape.IBeamCursor)
        elif self.tool == "edit":
            self.unsetCursor()
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, e):
        if not self.drag:
            return
        pno, a, b = self.drag
        self.drag = None
        self.update()
        sel = QRectF(a, b).normalized()
        if sel.width() < 4 or sel.height() < 4:
            return
        o, z = self.rects[pno].topLeft(), self.zoom
        rect = fitz.Rect((sel.left() - o.x()) / z, (sel.top() - o.y()) / z,
                         (sel.right() - o.x()) / z, (sel.bottom() - o.y()) / z)
        t = self.tool
        if t == "highlight":
            def op():
                if not self.pdf.highlight(pno, rect):
                    self.message.emit("Aucun texte dans la zone sélectionnée.")
                    return False
            self._apply(op)
        elif t == "rect":
            self._apply(lambda: self.pdf.draw_rect(pno, rect, self.opt_color))
        elif t == "erase":
            self._apply(lambda: self.pdf.erase(pno, rect))
        elif t == "image":
            path, _ = QFileDialog.getOpenFileName(self, "Choisir une image", "",
                                                  "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
            if path:
                self._apply(lambda: self.pdf.add_image(pno, rect, path))

    def _apply(self, fn) -> None:
        try:
            if fn() is not False:
                self.edited.emit()
        except EditError as ex:
            self.error.emit(str(ex))
        except Exception as ex:  # erreur inattendue de PyMuPDF
            self.error.emit(f"Erreur : {ex}")

    # ------------------------------------------------------------------ éditeur en ligne
    def _start_editor(self, pno, rect, text, size, color, family, bold, italic, on_done) -> None:
        self.close_editor(True)
        z, o = self.zoom, self.rects[pno].topLeft()
        ed = InlineEditor(self)
        font = QFont(UI_FONTS.get(family, "Arial"))
        font.setPixelSize(max(6, int(size * z)))
        font.setBold(bold)
        font.setItalic(italic)
        ed.setFont(font)
        c = QColor.fromRgbF(*color)
        ed.setStyleSheet(f"QPlainTextEdit{{background:#fffef2;color:{c.name()};"
                         "border:2px solid #4c8bf5;}")
        ed.setPlainText(text)
        ed.setMinimumHeight(int(rect.height * z) + 6)
        ed.setGeometry(int(o.x() + rect.x0 * z) - 3, int(o.y() + rect.y0 * z) - 3,
                       max(int(rect.width * z) + 14, 140), int(rect.height * z) + 6)
        ed.fit()
        ed.done.connect(lambda txt, ok: self._editor_done(ed, txt, ok, on_done))
        self.editor = ed
        ed.show()
        ed.setFocus()

    def _editor_done(self, ed: InlineEditor, text: str, ok: bool, on_done) -> None:
        if self.editor is ed:
            self.editor = None
        ed.hide()
        ed.deleteLater()
        if ok:
            self._apply(lambda: on_done(text))

    def close_editor(self, commit: bool) -> None:
        if self.editor:
            self.editor.finish(commit)

    def _edit_block(self, pno, block) -> None:
        fam, bold, italic = style_of(block.font, block.flags)
        self._start_editor(pno, block.rect, block.text, block.size, block.color, fam, bold, italic,
                           lambda txt: self.pdf.replace_block(pno, block, txt))

    def _new_text(self, pno, pt) -> None:
        w = max(60.0, min(320.0, self.sizes_pt[pno][0] - pt.x() - 12))
        rect = fitz.Rect(pt.x(), pt.y(), pt.x() + w, pt.y() + self.opt_size * 1.4)
        fam, size, bold, italic, color = (self.opt_family, self.opt_size, self.opt_bold,
                                          self.opt_italic, self.opt_color)
        self._start_editor(pno, rect, "", size, color, fam, bold, italic,
                           lambda txt: self.pdf.add_text(pno, (pt.x(), pt.y()), txt, size, color, fam, bold, italic, w))

    # ------------------------------------------------------------------ recherche
    def set_hits(self, hits: list) -> None:
        self.hits, self.hit_i = hits, -1
        self.update()

    def step_hit(self, delta: int) -> None:
        if not self.hits:
            return
        self.hit_i = (self.hit_i + delta) % len(self.hits)
        pno, r = self.hits[self.hit_i]
        self.goto_page(pno, r.y0)
        self.update()
        self.message.emit(f"Résultat {self.hit_i + 1} / {len(self.hits)}")


class ScrollArea(QScrollArea):
    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.widget()
        if isinstance(w, Canvas):
            w.relayout()


class Thumbs(QListWidget):
    reordered = Signal()

    def dropEvent(self, e):
        super().dropEvent(e)
        QTimer.singleShot(0, self.reordered.emit)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.pdf: PdfDoc | None = None
        self.setAcceptDrops(True)
        self.resize(1280, 860)

        self.area = ScrollArea()
        self.area.setWidgetResizable(False)
        self.canvas = Canvas(self.area)
        self.area.setWidget(self.canvas)
        self.setCentralWidget(self.area)

        self.thumbs = Thumbs()
        self.thumbs.setIconSize(QSize(96, 128))
        self.thumbs.setSpacing(4)
        self.thumbs.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.thumbs.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.thumbs.setDefaultDropAction(Qt.DropAction.MoveAction)
        dock = QDockWidget("Pages", self)
        dock.setWidget(self.thumbs)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        dock.setMinimumWidth(170)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        self._thumb_queue: list[int] = []

        self.status = QLabel()
        self.statusBar().addPermanentWidget(self.status)
        self._build_actions()

        self.canvas.edited.connect(self.on_edited)
        self.canvas.message.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self.canvas.error.connect(lambda m: QMessageBox.warning(self, "PDF Édit", m))
        self.canvas.pageChanged.connect(self.on_page_changed)
        self.area.verticalScrollBar().valueChanged.connect(lambda _: self.canvas.update_current())
        self.thumbs.itemClicked.connect(lambda it: self.canvas.goto_page(self.thumbs.row(it)))
        self.thumbs.reordered.connect(self.on_thumbs_reordered)
        self.select_tool("edit")
        self.update_ui()

    # ------------------------------------------------------------------ actions
    def _act(self, text, slot, shortcut=None, checkable=False, tip=None) -> QAction:
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        if tip:
            a.setStatusTip(tip)
            a.setToolTip(f"{tip}")
        a.triggered.connect(slot)
        return a

    def _build_actions(self) -> None:
        tb = QToolBar("Principal")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.a_open = self._act("Ouvrir", self.on_open, "Ctrl+O")
        self.a_save = self._act("Enregistrer", self.on_save, "Ctrl+S")
        self.a_saveas = self._act("Enregistrer sous…", self.on_save_as, "Ctrl+Shift+S")
        self.a_undo = self._act("Annuler", self.on_undo, "Ctrl+Z")
        self.a_redo = self._act("Rétablir", self.on_redo, "Ctrl+Y")
        for a in (self.a_open, self.a_save, self.a_saveas, self.a_undo, self.a_redo):
            tb.addAction(a)
        tb.addSeparator()

        self.tool_group = QActionGroup(self)
        self.tool_actions = {}
        for tid, (label, sc, tip) in TOOLS.items():
            a = self._act(label, lambda _=False, t=tid: self.select_tool(t), sc, True, tip)
            self.tool_group.addAction(a)
            self.tool_actions[tid] = a
            tb.addAction(a)

        tb2 = QToolBar("Options")
        tb2.setMovable(False)
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb2)
        self.font_box = QComboBox()
        self.font_box.addItems(["Sans", "Serif", "Mono"])
        self.size_box = QDoubleSpinBox()
        self.size_box.setRange(6, 120)
        self.size_box.setValue(12)
        self.size_box.setSuffix(" pt")
        self.a_bold = self._act("G", self.on_opts, None, True, "Gras (nouveau texte)")
        self.a_italic = self._act("I", self.on_opts, None, True, "Italique (nouveau texte)")
        self.a_color = self._act("Couleur…", self.on_color, None, False, "Couleur du texte / rectangle")
        self.font_box.currentIndexChanged.connect(self.on_opts)
        self.size_box.valueChanged.connect(self.on_opts)
        tb2.addWidget(QLabel(" Nouveau texte : "))
        tb2.addWidget(self.font_box)
        tb2.addWidget(self.size_box)
        tb2.addAction(self.a_bold)
        tb2.addAction(self.a_italic)
        tb2.addAction(self.a_color)
        tb2.addSeparator()
        self.a_zoom_in = self._act("Zoom +", lambda: self.canvas.set_zoom(self.canvas.zoom * 1.2), "Ctrl+=")
        self.a_zoom_out = self._act("Zoom −", lambda: self.canvas.set_zoom(self.canvas.zoom / 1.2), "Ctrl+-")
        self.a_fit = self._act("Ajuster largeur", self.canvas.fit_width, "Ctrl+0")
        for a in (self.a_zoom_in, self.a_zoom_out, self.a_fit):
            tb2.addAction(a)
        tb2.addSeparator()
        self.a_find = self._act("Rechercher…", self.on_find, "Ctrl+F")
        self.a_next = self._act("Suivant", lambda: self.canvas.step_hit(1), "F3")
        self.a_prev = self._act("Précédent", lambda: self.canvas.step_hit(-1), "Shift+F3")
        for a in (self.a_find, self.a_next, self.a_prev):
            tb2.addAction(a)

        tb3 = QToolBar("Pages")
        tb3.setMovable(False)
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb3)
        self.a_rotate = self._act("Pivoter la page", self.on_rotate, "Ctrl+R", tip="Pivote la page courante ou les miniatures sélectionnées")
        self.a_dup = self._act("Dupliquer la page", self.on_duplicate)
        self.a_del = self._act("Supprimer la page", self.on_delete, "Ctrl+Del")
        self.a_merge = self._act("Fusionner un PDF…", self.on_merge)
        self.a_extract = self._act("Extraire les pages…", self.on_extract)
        for a in (self.a_rotate, self.a_dup, self.a_del, self.a_merge, self.a_extract):
            tb3.addAction(a)
        tb3.addWidget(QLabel("   (glissez les miniatures pour réordonner)"))

    # ------------------------------------------------------------------ état
    def select_tool(self, tid: str) -> None:
        self.canvas.close_editor(True)
        self.canvas.tool = tid
        self.tool_actions[tid].setChecked(True)
        self.statusBar().showMessage(TOOLS[tid][2], 8000)

    def on_opts(self, *_):
        c = self.canvas
        c.opt_family = ("sans", "serif", "mono")[self.font_box.currentIndex()]
        c.opt_size = self.size_box.value()
        c.opt_bold, c.opt_italic = self.a_bold.isChecked(), self.a_italic.isChecked()

    def on_color(self, *_):
        col = QColorDialog.getColor(QColor.fromRgbF(*self.canvas.opt_color), self, "Couleur")
        if col.isValid():
            self.canvas.opt_color = (col.redF(), col.greenF(), col.blueF())

    def update_ui(self) -> None:
        has = self.pdf is not None
        for a in (self.a_save, self.a_saveas, self.a_rotate, self.a_dup, self.a_del, self.a_merge,
                  self.a_extract, self.a_find, self.a_zoom_in, self.a_zoom_out, self.a_fit, *self.tool_actions.values()):
            a.setEnabled(has)
        self.a_undo.setEnabled(has and bool(self.pdf.history.undo_stack))
        self.a_redo.setEnabled(has and bool(self.pdf.history.redo_stack))
        name = os.path.basename(self.pdf.path) if has and self.pdf.path else "Sans titre"
        self.setWindowTitle(f"{name}{' *' if has and self.pdf.dirty else ''} — PDF Édit" if has else "PDF Édit")
        n = self.pdf.page_count if has else 0
        self.status.setText(f"Page {self.canvas.current_page() + 1} / {n}   •   {int(self.canvas.zoom * 100)} %" if has else "")

    def on_page_changed(self, p: int) -> None:
        for i in range(self.thumbs.count()):
            f = self.thumbs.item(i).font()
            f.setBold(i == p)
            self.thumbs.item(i).setFont(f)
        if 0 <= p < self.thumbs.count():
            self.thumbs.scrollToItem(self.thumbs.item(p))
        self.update_ui()

    def on_edited(self) -> None:
        changed = self.pdf.pop_changed()
        self.canvas.invalidate(changed)
        if changed is None:
            self.rebuild_thumbs()
        else:
            for p in changed:
                self._thumb_queue.insert(0, p)
            QTimer.singleShot(0, self._thumb_tick)
        self.update_ui()

    # ------------------------------------------------------------------ miniatures
    def rebuild_thumbs(self) -> None:
        self.thumbs.clear()
        n = self.pdf.page_count if self.pdf else 0
        for i in range(n):
            it = QListWidgetItem(f"Page {i + 1}")
            it.setData(Qt.ItemDataRole.UserRole, i)
            it.setSizeHint(QSize(150, 150))
            self.thumbs.addItem(it)
        self._thumb_queue = list(range(n))
        self._thumb_tick()
        self.on_page_changed(self.canvas.current_page())

    def _thumb_tick(self) -> None:
        for _ in range(3):
            if not self._thumb_queue:
                return
            i = self._thumb_queue.pop(0)
            if self.pdf and i < self.thumbs.count() and i < self.pdf.page_count:
                w = max(1.0, self.pdf.page_rect(i).width)
                pix = self.pdf.render(i, 96.0 / w)
                img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
                self.thumbs.item(i).setIcon(QIcon(QPixmap.fromImage(img)))
        QTimer.singleShot(8, self._thumb_tick)

    def selected_pages(self) -> list[int]:
        sel = sorted(self.thumbs.row(it) for it in self.thumbs.selectedItems())
        return sel or [self.canvas.current_page()]

    def on_thumbs_reordered(self) -> None:
        order = [self.thumbs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.thumbs.count())]
        try:
            self.pdf.reorder(order)
        except EditError as ex:
            QMessageBox.warning(self, "PDF Édit", str(ex))
        self.on_edited()

    # ------------------------------------------------------------------ fichiers
    def maybe_save(self) -> bool:
        """True si on peut continuer (fermer / ouvrir un autre fichier)."""
        self.canvas.close_editor(True)
        if not (self.pdf and self.pdf.dirty):
            return True
        r = QMessageBox.question(self, "PDF Édit", "Enregistrer les modifications ?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.on_save()
        return r == QMessageBox.StandardButton.Discard

    def on_open(self, *_):
        if not self.maybe_save():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Ouvrir un PDF", "", "PDF (*.pdf)")
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> None:
        pw = None
        while True:
            try:
                pdf = PdfDoc.open(path, pw)
                break
            except EditError as ex:
                if str(ex) != "PASSWORD":
                    QMessageBox.warning(self, "PDF Édit", str(ex))
                    return
                pw, ok = QInputDialog.getText(self, "PDF protégé", "Mot de passe :", echo=QLineEdit.EchoMode.Password)
                if not ok:
                    return
            except Exception as ex:
                QMessageBox.critical(self, "PDF Édit", f"Impossible d'ouvrir ce fichier :\n{ex}")
                return
        self.pdf = pdf
        self.canvas.set_doc(pdf)
        self.rebuild_thumbs()
        QTimer.singleShot(0, self.canvas.fit_width)
        self.update_ui()

    def on_save(self, *_) -> bool:
        self.canvas.close_editor(True)
        if not self.pdf:
            return False
        if not self.pdf.path:
            return self.on_save_as()
        return self._save(self.pdf.path)

    def on_save_as(self, *_) -> bool:
        self.canvas.close_editor(True)
        if not self.pdf:
            return False
        path, _ = QFileDialog.getSaveFileName(self, "Enregistrer sous", self.pdf.path or "", "PDF (*.pdf)")
        if not path:
            return False
        return self._save(path if path.lower().endswith(".pdf") else path + ".pdf")

    def _save(self, path: str) -> bool:
        try:
            self.pdf.save(path)
        except Exception as ex:
            QMessageBox.critical(self, "PDF Édit", f"Échec de l'enregistrement :\n{ex}")
            return False
        self.statusBar().showMessage(f"Enregistré : {path}", 5000)
        self.update_ui()
        return True

    # ------------------------------------------------------------------ opérations
    def _run(self, fn) -> None:
        self.canvas.close_editor(True)
        if not self.pdf:
            return
        try:
            fn()
        except EditError as ex:
            QMessageBox.warning(self, "PDF Édit", str(ex))
            return
        except Exception as ex:
            QMessageBox.critical(self, "PDF Édit", f"Erreur : {ex}")
            return
        self.on_edited()

    def on_undo(self, *_):
        self.canvas.close_editor(False)
        if self.pdf and self.pdf.undo():
            self.on_edited()

    def on_redo(self, *_):
        self.canvas.close_editor(False)
        if self.pdf and self.pdf.redo():
            self.on_edited()

    def on_rotate(self, *_):
        pages = self.selected_pages()
        self._run(lambda: [self.pdf.rotate_page(p) for p in pages])

    def on_duplicate(self, *_):
        p = self.selected_pages()[-1]
        self._run(lambda: self.pdf.duplicate_page(p))

    def on_delete(self, *_):
        pages = self.selected_pages()
        self._run(lambda: self.pdf.delete_pages(pages))

    def on_merge(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "PDF à ajouter à la fin", "", "PDF (*.pdf)")
        if path:
            self._run(lambda: self.pdf.merge(path))

    def on_extract(self, *_):
        pages = self.selected_pages()
        path, _ = QFileDialog.getSaveFileName(self, "Enregistrer les pages extraites", "", "PDF (*.pdf)")
        if path:
            self._run(lambda: self.pdf.extract(pages, path if path.lower().endswith(".pdf") else path + ".pdf"))
            self.statusBar().showMessage(f"{len(pages)} page(s) extraite(s).", 5000)

    def on_find(self, *_):
        text, ok = QInputDialog.getText(self, "Rechercher", "Texte à chercher :")
        if ok and text and self.pdf:
            hits = self.pdf.search(text)
            self.canvas.set_hits(hits)
            self.statusBar().showMessage(f"{len(hits)} résultat(s)." if hits else "Aucun résultat.", 5000)
            self.canvas.step_hit(1)

    # ------------------------------------------------------------------ événements
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith(".pdf") for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.toLocalFile().lower().endswith(".pdf") and self.maybe_save():
                self.open_path(u.toLocalFile())
                break

    def closeEvent(self, e):
        if self.maybe_save():
            e.accept()
        else:
            e.ignore()


def main(argv: list[str] | None = None) -> None:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    args = app.arguments()
    if len(args) > 1 and os.path.isfile(args[1]):
        win.open_path(args[1])
    sys.exit(app.exec())
