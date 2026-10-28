"""Interface graphique PySide6 : canvas fluide (rendu à la demande + cache), outils, miniatures."""
from __future__ import annotations

import bisect
import os
import sys
from collections import OrderedDict

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont, QFontDatabase, QIcon, QImage, QKeySequence,
                           QPainter, QPen, QPixmap, QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QColorDialog, QComboBox,
                               QDockWidget, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
                               QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                               QPlainTextEdit, QScrollArea, QToolBar, QToolButton, QWidget)

from .core import OVERFLOW, EditError, PdfDoc, fitz, style_of, text_fits

MARGIN, GAP, CACHE_PAGES = 18, 14, 14
UI_FONTS = {"sans": "Arial", "serif": "Times New Roman", "mono": "Courier New"}
TOOLS = {  # id -> (libellé, raccourci, aide)
    "edit": ("Éditer le texte", "Ctrl+1", "Cliquez un bloc pour le modifier. Poignées = redimensionner, bord ou ✥ = déplacer. Ctrl+Entrée / ✓ / clic ailleurs = valider, Échap = annuler."),
    "text": ("Ajouter du texte", "Ctrl+2", "Cliquez (ou glissez pour tracer la boîte), puis tapez. Poignées = redimensionner, ✥ = déplacer."),
    "highlight": ("Surligner", "Ctrl+3", "Glissez sur le texte à surligner."),
    "rect": ("Rectangle", "Ctrl+4", "Glissez pour dessiner un rectangle (couleur choisie)."),
    "erase": ("Gomme", "Ctrl+5", "Glissez sur une zone à effacer (le texte dessous est supprimé)."),
    "image": ("Image", "Ctrl+6", "Glissez la zone, puis choisissez l'image."),
}


M, HANDLE = 7, 10  # marge autour de la boîte (poignées / bord de déplacement)
CURSORS = {
    ("l", "t"): Qt.CursorShape.SizeFDiagCursor, ("r", "b"): Qt.CursorShape.SizeFDiagCursor,
    ("r", "t"): Qt.CursorShape.SizeBDiagCursor, ("l", "b"): Qt.CursorShape.SizeBDiagCursor,
    ("c", "t"): Qt.CursorShape.SizeVerCursor, ("c", "b"): Qt.CursorShape.SizeVerCursor,
    ("l", "m"): Qt.CursorShape.SizeHorCursor, ("r", "m"): Qt.CursorShape.SizeHorCursor,
    "move": Qt.CursorShape.SizeAllCursor,
}


_QT_FAMILIES: dict = {}


def qt_family(choice, fallback: str) -> str:
    """Charge dans Qt la police réellement utilisée dans le PDF (d'origine ou système)."""
    if choice.key not in _QT_FAMILIES:
        fid = -1
        try:
            if choice.buffer:
                fid = QFontDatabase.addApplicationFontFromData(QByteArray(choice.buffer))
            elif choice.file:
                fid = QFontDatabase.addApplicationFont(choice.file)
        except Exception:
            fid = -1
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        _QT_FAMILIES[choice.key] = fams[0] if fams else None
    return _QT_FAMILIES[choice.key] or fallback


class TextFrame(QWidget):
    """Boîte d'écriture posée sur la page, à la taille exacte du futur texte PDF, avec la même
    police : poignées pour redimensionner, bord ou ✥ pour déplacer, barre avec taille / gras /
    italique / couleur / valider / annuler, bordure rouge si le texte déborde."""
    done = Signal(bool)  # True = valider

    def __init__(self, canvas: "Canvas", pno: int, rect, text: str, size: float, color, bold: bool,
                 italic: bool, family: str, nowrap: bool, lineheight, font_fn, on_commit):
        super().__init__(canvas)
        self.canvas, self.pno, self.r = canvas, pno, fitz.Rect(rect)
        self.size, self.color, self.bold, self.italic = size, tuple(color), bold, italic
        self.family, self.nowrap, self.lineheight = family, nowrap, lineheight
        self.font_fn, self.on_commit = font_fn, on_commit
        self.choice = None
        self.overflow = False
        self.origin = None  # (page, rect) du bloc d'origine, estompé pendant l'édition
        self._drag = None  # (mode, position globale de départ, rect de départ)
        self.setMouseTracking(True)

        self.edit = QPlainTextEdit(self)
        self.edit.setFrameShape(QFrame.Shape.NoFrame)
        self.edit.document().setDocumentMargin(0)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap if nowrap
                                  else QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setPlainText(text)
        self.edit.installEventFilter(self)
        self.edit.textChanged.connect(self.schedule_check)

        self.bar = QFrame(canvas)
        self.bar.setObjectName("bar")
        lay = QHBoxLayout(self.bar)
        lay.setContentsMargins(6, 2, 3, 2)
        lay.setSpacing(4)
        self.grip = QLabel("✥ Déplacer")
        self.grip.setCursor(Qt.CursorShape.SizeAllCursor)
        self.grip.installEventFilter(self)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(4, 144)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(0.5)
        self.spin.setSuffix(" pt")
        self.spin.setValue(round(size, 1))
        self.spin.setToolTip("Taille du texte")
        self.spin.valueChanged.connect(self.on_size)
        self.b_bold, self.b_italic, self.b_color = QToolButton(), QToolButton(), QToolButton()
        self.b_bold.setText("G")
        self.b_bold.setToolTip("Gras")
        self.b_italic.setText("I")
        self.b_italic.setToolTip("Italique")
        for btn, val in ((self.b_bold, bold), (self.b_italic, italic)):
            btn.setCheckable(True)
            btn.setChecked(val)
            btn.toggled.connect(self.on_style)
        self.b_color.setToolTip("Couleur du texte")
        self.b_color.clicked.connect(self.on_color)
        self.font_label = QLabel()
        self.font_label.setObjectName("font")
        self.state = QLabel("⚠ Déborde : agrandissez la boîte")
        ok, ko = QToolButton(), QToolButton()
        ok.setText("✓ Valider")
        ok.setToolTip("Valider (Ctrl+Entrée)")
        ok.clicked.connect(self.commit)
        ko.setText("✕")
        ko.setToolTip("Annuler (Échap)")
        ko.clicked.connect(lambda: self.done.emit(False))
        for w in (self.grip, self.spin, self.b_bold, self.b_italic, self.b_color, self.font_label,
                  self.state, ok, ko):
            lay.addWidget(w)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.check)
        self._update_color()
        self.check()
        self.show()
        self.bar.show()
        self.edit.setFocus()
        self.edit.moveCursor(QTextCursor.MoveOperation.End)

    # ---- style
    def _update_color(self) -> None:
        c = QColor.fromRgbF(*self.color)
        pm = QPixmap(14, 14)
        pm.fill(c)
        self.b_color.setIcon(QIcon(pm))
        ink = c.name() if c.lightnessF() < 0.6 else "#111111"  # texte clair -> affiché foncé pour rester lisible
        self.edit.setStyleSheet(f"QPlainTextEdit{{background:#fffff4;color:{ink};"
                                "selection-background-color:#4c8bf5;selection-color:white;}")

    def on_style(self, *_):
        self.bold, self.italic = self.b_bold.isChecked(), self.b_italic.isChecked()
        self.check()

    def on_color(self, *_):
        col = QColorDialog.getColor(QColor.fromRgbF(*self.color), self, "Couleur du texte")
        if col.isValid():
            self.color = (col.redF(), col.greenF(), col.blueF())
            self._update_color()
        self.edit.setFocus()

    def style(self) -> dict:
        return {"size": self.size, "color": self.color, "bold": self.bold, "italic": self.italic}

    # ---- placement
    def px_rect(self) -> QRect:
        z, o = self.canvas.zoom, self.canvas.rects[self.pno].topLeft()
        return QRect(int(o.x() + self.r.x0 * z), int(o.y() + self.r.y0 * z),
                     max(8, round(self.r.width * z)), max(8, round(self.r.height * z)))

    def reposition(self) -> None:
        pr = self.px_rect()
        self.setGeometry(pr.adjusted(-M, -M, M, M))
        self.edit.setGeometry(M, M, pr.width(), pr.height())
        self._apply_font()
        self._place_bar()
        self.update()
        self.canvas.update()

    def _apply_font(self) -> None:
        fam = qt_family(self.choice, UI_FONTS.get(self.family, "Arial")) if self.choice else \
            UI_FONTS.get(self.family, "Arial")
        f = QFont(fam)
        f.setPointSizeF(max(2.0, self.size * self.canvas.zoom * 72.0 / max(1, self.canvas.logicalDpiY())))
        f.setBold(self.bold)
        f.setItalic(self.italic)
        f.setKerning(True)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)  # largeurs fidèles au PDF
        self.edit.setFont(f)

    def _place_bar(self) -> None:
        self.bar.adjustSize()
        g = self.geometry()
        y = g.top() - self.bar.height() - 2
        if y < self.canvas.area.verticalScrollBar().value():  # pas de place visible au-dessus
            y = g.bottom() + 3
        x = max(0, min(g.left(), self.canvas.width() - self.bar.width() - 4))
        self.bar.move(x, y)
        self.bar.raise_()
        self.raise_()

    def dispose(self) -> None:
        self.timer.stop()
        self.hide()
        self.bar.hide()
        self.bar.deleteLater()
        self.deleteLater()

    # ---- débordement
    def schedule_check(self) -> None:
        self.timer.start()

    def check(self) -> bool:
        text = self.edit.toPlainText()
        choice = self.font_fn(self.bold, self.italic, text)
        if self.choice is None or choice.key != self.choice.key:
            self.choice = choice
            self.reposition()
        self.font_label.setText(f"  {choice.label}  ")
        self.font_label.setToolTip("Police utilisée dans le PDF" + (
            "" if choice.original else " (la police d'origine ne contient pas tous vos caractères, "
                                       "ou le style a changé)"))
        self.overflow = not text_fits(self.r, text, choice.font, self.size, self.lineheight, self.nowrap)
        self.state.setVisible(self.overflow)
        bg = "#c5221f" if self.overflow else "#2b5fb8"
        self.bar.setStyleSheet(
            f"#bar{{background:{bg};border-radius:4px;}} QLabel{{color:white;font-weight:bold;}}"
            "QLabel#font{color:#dfe8ff;font-weight:normal;}"
            "QToolButton{color:white;font-weight:bold;padding:2px 6px;border:none;border-radius:3px;}"
            "QToolButton:hover{background:rgba(255,255,255,0.18);}"
            "QToolButton:checked{background:rgba(255,255,255,0.35);}")
        self._place_bar()
        self.update()
        return not self.overflow

    def on_size(self, v: float) -> None:
        self.size = float(v)
        self.reposition()
        self.schedule_check()

    def commit(self) -> bool:
        if not self.check():
            self.canvas.message.emit(OVERFLOW)
            self.edit.setFocus()
            return False
        self.done.emit(True)
        return True

    # ---- poignées / déplacement
    def _handles(self) -> dict:
        w, h, s = self.width(), self.height(), HANDLE
        xs = {"l": 0, "c": (w - s) // 2, "r": w - s}
        ys = {"t": 0, "m": (h - s) // 2, "b": h - s}
        return {(kx, ky): QRect(x, y, s, s) for ky, y in ys.items() for kx, x in xs.items()
                if (kx, ky) != ("c", "m")}

    def _hit(self, pos):
        for k, r in self._handles().items():
            if r.adjusted(-3, -3, 3, 3).contains(pos):
                return k
        return "move"

    def paintEvent(self, e):
        p = QPainter(self)
        col = QColor("#d93025") if self.overflow else QColor("#2b5fb8")
        p.setPen(QPen(col, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(M - 2, M - 2, -(M - 1), -(M - 1)))
        p.setPen(QPen(col, 1.5))
        p.setBrush(QColor("white"))
        for r in self._handles().values():
            p.drawRect(r.adjusted(1, 1, -1, -1))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = (self._hit(e.position().toPoint()), e.globalPosition(), fitz.Rect(self.r))

    def mouseMoveEvent(self, e):
        if self._drag:
            self._drag_to(e.globalPosition())
        else:
            self.setCursor(CURSORS[self._hit(e.position().toPoint())])

    def mouseReleaseEvent(self, e):
        self._drag = None

    def _drag_to(self, gpos) -> None:
        mode, start, r0 = self._drag
        z = self.canvas.zoom
        dx, dy = (gpos.x() - start.x()) / z, (gpos.y() - start.y()) / z
        pw, ph = self.canvas.sizes_pt[self.pno]
        r = fitz.Rect(r0)
        if mode == "move":
            dx = min(max(dx, -r0.x0), pw - r0.x1)
            dy = min(max(dy, -r0.y0), ph - r0.y1)
            r = r0 + (dx, dy, dx, dy)
        else:
            kx, ky = mode
            min_w, min_h = 12.0, self.size * 1.2
            if kx == "l":
                r.x0 = min(max(0.0, r0.x0 + dx), r.x1 - min_w)
            elif kx == "r":
                r.x1 = max(min(pw, r0.x1 + dx), r.x0 + min_w)
            if ky == "t":
                r.y0 = min(max(0.0, r0.y0 + dy), r.y1 - min_h)
            elif ky == "b":
                r.y1 = max(min(ph, r0.y1 + dy), r.y0 + min_h)
        self.r = r
        self.reposition()
        self.schedule_check()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if obj is self.edit and t == QEvent.Type.KeyPress:
            if ev.key() == Qt.Key.Key_Escape:
                self.done.emit(False)
                return True
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                    ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.commit()
                return True
        elif obj is self.grip:
            if t == QEvent.Type.MouseButtonPress and ev.button() == Qt.MouseButton.LeftButton:
                self._drag = ("move", ev.globalPosition(), fitz.Rect(self.r))
                return True
            if t == QEvent.Type.MouseMove and self._drag:
                self._drag_to(ev.globalPosition())
                return True
            if t == QEvent.Type.MouseButtonRelease:
                self._drag = None
                return True
        return super().eventFilter(obj, ev)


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
        self.frame: TextFrame | None = None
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
        if self.frame:
            self.frame.reposition()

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

        fr = self.frame
        if fr and fr.origin and fr.origin[0] == pno:  # l'ancien emplacement, qui sera effacé
            p.fillRect(px(fr.origin[1]), QColor(255, 255, 255, 215))
        if self.tool == "edit" and not self.pdf.doc[pno].rotation:
            p.setPen(QPen(QColor(76, 139, 245, 120), 1, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for b in self.pdf.text_blocks(pno):
                p.drawRect(px(b.rect))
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
        had_frame = self.frame is not None
        if had_frame and not self.close_editor(True):  # clic hors de la boîte = valider
            return
        pos = e.position().toPoint()
        hit = self.locate(pos)
        if hit is None:
            return
        pno, pt = hit
        if self.tool == "edit":
            if self.pdf.doc[pno].rotation:
                self.message.emit("Remettez la page à 0° (Pivoter) pour éditer son texte.")
                return
            block = self.pdf.block_at(pno, (pt.x(), pt.y()))
            if block:
                self._edit_block(pno, block)
            elif not had_frame:
                self.message.emit("Pas de texte à cet endroit (page scannée ? utilisez « Ajouter du texte »).")
        elif self.tool == "text" and had_frame:
            return  # ce clic servait juste à valider la boîte précédente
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
        o, z = self.rects[pno].topLeft(), self.zoom
        rect = fitz.Rect((sel.left() - o.x()) / z, (sel.top() - o.y()) / z,
                         (sel.right() - o.x()) / z, (sel.bottom() - o.y()) / z)
        t = self.tool
        if t == "text":
            if self.pdf.doc[pno].rotation:
                self.message.emit("Remettez la page à 0° (Pivoter) pour y ajouter du texte.")
                return
            if sel.width() < 8 or sel.height() < 8:  # simple clic : boîte d'une ligne par défaut
                x, y = rect.x0, rect.y0
                w = max(60.0, min(320.0, self.sizes_pt[pno][0] - x - 12))
                rect = fitz.Rect(x, y, x + w, y + self.opt_size * 1.5)
            self._new_text(pno, rect)
            return
        if sel.width() < 4 or sel.height() < 4:
            return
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

    # ------------------------------------------------------------------ boîte d'écriture
    def _open_frame(self, pno, rect, text, size, color, bold, italic, family, nowrap, lineheight,
                    font_fn, on_commit) -> TextFrame:
        if size * self.zoom < 13:  # texte trop petit à l'écran : on zoome pour une saisie lisible
            self.set_zoom(min(4.0, 15.0 / max(size, 1.0)))
        fr = TextFrame(self, pno, rect, text, size, color, bold, italic, family, nowrap, lineheight,
                       font_fn, on_commit)
        fr.done.connect(lambda ok, f=fr: self._frame_done(f, ok))
        self.frame = fr
        self.hover = None
        self.update()
        QTimer.singleShot(0, lambda f=fr: self.frame is f and self.area.ensureWidgetVisible(f, 60, 90))
        return fr

    def _frame_done(self, fr: TextFrame, ok: bool) -> None:
        if self.frame is not fr:
            return
        if ok:
            try:
                fr.on_commit(fr.edit.toPlainText(), fitz.Rect(fr.r), fr.style())
            except EditError as ex:  # la boîte reste ouverte, rien n'est perdu
                self.error.emit(str(ex))
                return
            except Exception as ex:
                self.error.emit(f"Erreur : {ex}")
                return
        self.frame = None
        fr.dispose()
        self.update()
        if ok:
            self.edited.emit()

    def close_editor(self, commit: bool) -> bool:
        """Ferme la boîte en cours. Renvoie False si elle reste ouverte (texte qui déborde)."""
        fr = self.frame
        if fr is None:
            return True
        if commit:
            return fr.commit() and self.frame is None
        fr.done.emit(False)
        return True

    def _edit_block(self, pno, block) -> None:
        fam, bold, italic = style_of(block.font, block.flags)
        pdf = self.pdf
        fr = self._open_frame(
            pno, pdf.initial_rect(pno, block), block.text, block.size, block.color, bold, italic, fam,
            not block.paragraph, block.lineheight,
            lambda b, i, t: pdf.font_for(pno, block, fam, b, i, t),
            lambda t, r, st: pdf.replace_block(pno, block, t, r, **st))
        fr.origin = (pno, fitz.Rect(block.rect))

    def _new_text(self, pno, rect) -> None:
        fam = self.opt_family
        pdf = self.pdf
        self._open_frame(
            pno, rect, "", self.opt_size, self.opt_color, self.opt_bold, self.opt_italic, fam, False, None,
            lambda b, i, t: pdf.font_for(pno, None, fam, b, i, t),
            lambda t, r, st: pdf.add_text(pno, r, t, family=fam, **st))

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
        self.canvas.hover = None
        self.canvas.update()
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
        if not self.canvas.close_editor(True):
            return False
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
        if not self.canvas.close_editor(True):
            return False
        if not self.pdf:
            return False
        if not self.pdf.path:
            return self.on_save_as()
        return self._save(self.pdf.path)

    def on_save_as(self, *_) -> bool:
        if not self.canvas.close_editor(True):
            return False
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
        if not self.canvas.close_editor(True) or not self.pdf:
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
        if self.canvas.frame:  # Ctrl+Suppr pendant la saisie ne doit jamais supprimer une page
            return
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
