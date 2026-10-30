"""Interface façon Word : ruban à onglets, édition directe dans le texte de la page,
raccourcis Word (Ctrl+G/I/U, Ctrl+F, Ctrl+H…), barre d'état avec zoom."""
from __future__ import annotations

import bisect
import dataclasses
import os
import sys
from collections import OrderedDict

from PySide6.QtCore import QByteArray, QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontDatabase, QIcon, QImage, QKeySequence,
                           QPainter, QPen, QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
                               QDialog, QDockWidget, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QSlider, QTabWidget, QTextEdit,
                               QToolButton, QVBoxLayout, QWidget, QWidgetAction)

from .core import OVERFLOW, CStyle, EditError, PdfDoc, available_faces, char_index_at, fitz

APP = "PDF Édit"
MARGIN, GAP, CACHE_PAGES = 18, 14, 14
M, HANDLE = 7, 10  # marge autour d'une zone de texte (poignées / bord de déplacement)
PROP = 0x100001  # QTextFormat.UserProperty + 1 : id du style PDF de chaque caractère
UI_FONTS = {"sans": "Arial", "serif": "Times New Roman", "mono": "Courier New"}
WORD_BLUE = "#2b579a"
THEME_COLORS = ["#000000", "#404040", "#7f7f7f", "#ffffff", "#c00000", "#ff0000", "#ffc000", "#ffff00",
                "#92d050", "#00b050", "#00b0f0", "#0070c0", "#002060", "#7030a0", "#1f3864", "#833c0b"]
HIGHLIGHTS = [("Jaune", "#ffff00"), ("Vert vif", "#00ff00"), ("Turquoise", "#00ffff"), ("Rose", "#ff00ff"),
              ("Bleu", "#0000ff"), ("Rouge", "#ff0000"), ("Gris clair", "#c0c0c0")]
SIZES = ["8", "9", "10", "10,5", "11", "12", "14", "16", "18", "20", "22", "24", "28", "36", "48", "72"]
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


def rgb(c: QColor) -> tuple:
    return (c.redF(), c.greenF(), c.blueF())


def glyph_icon(text: str, color: str = WORD_BLUE, size: int = 32) -> QIcon:
    """Icône dessinée à partir d'un caractère (pas de fichiers d'images à livrer)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    f = QFont("Segoe UI Symbol")
    f.setPixelSize(int(size * 0.72))
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return QIcon(pm)


def color_icon(base: str, color: QColor | None, size: int = 20) -> QIcon:
    """Icône « A » (ou ✎) avec une barre de couleur dessous, comme dans Word."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont("Segoe UI")
    f.setPixelSize(int(size * 0.62))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("#222"))
    p.drawText(QRect(0, 0, size, size - 5), Qt.AlignmentFlag.AlignCenter, base)
    if color is not None:
        p.fillRect(QRect(2, size - 5, size - 4, 4), color)
    else:
        p.setPen(QPen(QColor("#999"), 1))
        p.drawRect(QRect(2, size - 5, size - 5, 3))
    p.end()
    return QIcon(pm)


# =============================================================================== zone d'édition

class TextFrame(QWidget):
    """Éditeur posé exactement sur le texte de la page.

    mode "block" : paragraphe(s) existant(s). Même police, taille, couleur, interligne et largeur
        que dans le PDF : on tape « dans » la page. Chaque caractère garde son style ; la mise en
        forme ne s'applique qu'à la sélection. À la validation, seul ce qui a changé est réécrit.
    mode "box" : nouvelle zone de texte, redimensionnable (poignées)."""
    done = Signal(bool)          # True = valider
    formatChanged = Signal()     # le style sous le curseur a changé (pour le ruban)

    def __init__(self, canvas: "Canvas", pno: int, rect, paras: list, styles: list, mode: str,
                 units=None, fit_fn=None, on_commit=None, block=None):
        super().__init__(canvas)
        self._block = block
        self.canvas, self.pno, self.mode = canvas, pno, mode
        self.r, self.r0 = fitz.Rect(rect), fitz.Rect(rect)
        self.units = units or []
        self.styles = list(styles)
        self.fit_fn, self.on_commit = fit_fn, on_commit
        counts: dict = {}
        for para in paras:
            for _, sid in para:
                counts[sid] = counts.get(sid, 0) + 1
        self.default_sid = max(counts, key=counts.get) if counts else 0
        self.overflow = False
        self.origin = None  # (page, rect) d'origine, estompé si le bloc est déplacé
        self._drag = None
        self._zoom = canvas.zoom
        self.setMouseTracking(True)

        self.edit = QTextEdit(self)
        self.edit.setAcceptRichText(False)
        self.edit.setFrameShape(QFrame.Shape.NoFrame)
        self.edit.document().setDocumentMargin(0)
        self.edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setStyleSheet("QTextEdit{background:white;selection-background-color:#9cc3f5;"
                                "selection-color:black;}")
        self._fill(paras)
        self.edit.installEventFilter(self)
        self.edit.textChanged.connect(self.schedule_check)
        self.edit.cursorPositionChanged.connect(self.formatChanged.emit)
        self.edit.selectionChanged.connect(self.formatChanged.emit)

        # petite poignée flottante : déplacer / valider / annuler
        self.chip = QFrame(canvas)
        self.chip.setObjectName("chip")
        lay = QHBoxLayout(self.chip)
        lay.setContentsMargins(4, 1, 2, 1)
        lay.setSpacing(2)
        self.grip = QLabel("✥ Déplacer")
        self.grip.setCursor(Qt.CursorShape.SizeAllCursor)
        self.grip.setToolTip("Déplacer tout le bloc" if mode == "block" else "Déplacer la zone de texte")
        self.grip.installEventFilter(self)
        self.state = QLabel("⚠ Le texte déborde : agrandissez la zone")
        ok, ko = QToolButton(), QToolButton()
        ok.setText("✓")
        ok.setToolTip("Valider (ou cliquez en dehors)")
        ok.clicked.connect(self.commit)
        ko.setText("✕")
        ko.setToolTip("Annuler les modifications (Échap)")
        ko.clicked.connect(lambda: self.done.emit(False))
        for w in (self.grip, self.state, ok, ko):
            lay.addWidget(w)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.check)
        self.check()
        self.show()
        self.chip.show()
        self.edit.setFocus()
        self.edit.moveCursor(QTextCursor.MoveOperation.End)

    # ---- styles <-> formats Qt
    def _sid(self, st: CStyle) -> int:
        try:
            return self.styles.index(st)
        except ValueError:
            self.styles.append(st)
            return len(self.styles) - 1

    def _fmt(self, sid: int) -> QTextCharFormat:
        st = self.styles[sid]
        fc = self.canvas.pdf.display_font(self.pno, st)
        f = QTextCharFormat()
        f.setFontFamilies([qt_family(fc, UI_FONTS.get(st.family, "Arial"))])
        f.setFontPointSize(max(2.0, st.size * self.canvas.zoom * 72.0 / max(1, self.canvas.logicalDpiY())))
        f.setFontWeight(700 if st.bold else 400)
        f.setFontItalic(st.italic)
        f.setFontUnderline(st.underline)
        f.setFontHintingPreference(QFont.HintingPreference.PreferNoHinting)  # largeurs fidèles au PDF
        f.setFontKerning(False)  # le PDF est écrit sans crénage : mêmes retours à la ligne qu'à l'écran
        f.setForeground(QColor.fromRgbF(*st.color))
        f.setBackground(QColor.fromRgbF(*st.highlight) if st.highlight else QBrush(Qt.BrushStyle.NoBrush))
        f.setProperty(PROP, sid)
        return f

    def _block_formats(self) -> list:
        """Mise en forme de paragraphe (retrait, interligne, espace avant) identique au PDF."""
        z = self.canvas.zoom
        out, prev_last = [], None
        for u in self.units:
            fmt = QTextBlockFormat()
            fmt.setLeftMargin((u.x_rest - self.r.x0) * z)
            fmt.setTextIndent((u.x_first - u.x_rest) * z)
            fmt.setLineHeight(u.pitch * z, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
            fmt.setNonBreakableLines(u.rigid)
            first_y = self._line_y(u.lines[0])
            if prev_last is not None:
                fmt.setTopMargin(max(0.0, (first_y - prev_last - u.pitch) * z))
            prev_last = self._line_y(u.lines[-1])
            out.append(fmt)
        return out

    def _line_y(self, li: int) -> float:
        line = self._block.lines[li]
        return next(c.y for c in line if c.c.strip())

    def _fill(self, paras: list) -> None:
        doc = self.edit.document()
        blocked = self.edit.blockSignals(True)
        doc.clear()
        cur = QTextCursor(doc)
        fmts = self._block_formats() if self.mode == "block" else []
        for i, para in enumerate(paras):
            if i:
                cur.insertBlock(fmts[min(i, len(fmts) - 1)] if fmts else QTextBlockFormat())
            elif fmts:
                cur.setBlockFormat(fmts[0])
            run, run_sid = "", None
            for c, sid in para:
                if run and sid != run_sid:
                    cur.insertText(run, self._fmt(run_sid))
                    run = ""
                run += c
                run_sid = sid
            if run:
                cur.insertText(run, self._fmt(run_sid))
        if doc.isEmpty() or not paras or not paras[0]:
            self.edit.setCurrentCharFormat(self._fmt(self.default_sid))
        self.edit.blockSignals(blocked)

    def paragraphs(self) -> list:
        """Contenu : un élément par paragraphe, [(caractère, id de style)]."""
        out = []
        blk = self.edit.document().begin()
        while blk.isValid():
            text = blk.text()
            sids = [None] * len(text)
            for fr in blk.textFormats():
                sid = fr.format.property(PROP)
                for j in range(fr.start, min(len(text), fr.start + fr.length)):
                    sids[j] = sid
            line, last = [], self.default_sid
            for c, sid in zip(text, sids):
                if not isinstance(sid, int) or not 0 <= sid < len(self.styles):
                    sid = last
                if c in "  ":  # saut de ligne manuel -> nouveau paragraphe
                    out.append(line)
                    line = []
                    continue
                line.append((c, sid))
                last = sid
            out.append(line)
            blk = blk.next()
        return out

    def _sid_at(self, cur: QTextCursor) -> int:
        c = QTextCursor(cur)
        if c.hasSelection():
            c.setPosition(min(c.selectionStart(), c.selectionEnd()) + 1)
        sid = c.charFormat().property(PROP)
        if not isinstance(sid, int):
            c.movePosition(QTextCursor.MoveOperation.NextCharacter)
            sid = c.charFormat().property(PROP)
        if not isinstance(sid, int):
            sid = self.edit.currentCharFormat().property(PROP)
        return sid if isinstance(sid, int) and 0 <= sid < len(self.styles) else self.default_sid

    def current_style(self) -> CStyle:
        return self.styles[self._sid_at(self.edit.textCursor())]

    # ---- mise en forme de la sélection
    def restyle(self, **chg) -> None:
        cur = self.edit.textCursor()

        def derive(sid):
            return self._sid(dataclasses.replace(self.styles[sid], **chg))

        if not cur.hasSelection():  # pas de sélection : s'applique au texte tapé ensuite
            self.edit.setCurrentCharFormat(self._fmt(derive(self._sid_at(cur))))
        else:
            c = QTextCursor(self.edit.document())
            c.beginEditBlock()
            for i in range(cur.selectionStart(), cur.selectionEnd()):
                c.setPosition(i)
                c.setPosition(i + 1, QTextCursor.MoveMode.KeepAnchor)
                sid = c.charFormat().property(PROP)
                if isinstance(sid, int) and 0 <= sid < len(self.styles):
                    c.setCharFormat(self._fmt(derive(sid)))
            c.endEditBlock()
        self.edit.setFocus()
        self.formatChanged.emit()
        self.schedule_check()

    def toggle(self, attr: str) -> None:
        self.restyle(**{attr: not getattr(self.current_style(), attr)})

    # ---- placement
    def px_rect(self) -> QRect:
        z, o = self.canvas.zoom, self.canvas.rects[self.pno].topLeft()
        x, y = int(o.x() + self.r.x0 * z), int(o.y() + self.r.y0 * z)
        w = max(8, round(self.r.width * z))
        h = max(8, round(self.r.height * z))
        if self.mode == "block":
            h = max(h, int(self.edit.document().size().height()) + 2)
        return QRect(x, y, w, h)

    def reposition(self) -> None:
        if abs(self._zoom - self.canvas.zoom) > 1e-6:  # zoom changé : tout remettre à l'échelle
            self._zoom = self.canvas.zoom
            pos = self.edit.textCursor().position()
            self._fill(self.paragraphs())
            c = self.edit.textCursor()
            c.setPosition(min(pos, self.edit.document().characterCount() - 1))
            self.edit.setTextCursor(c)
        if self.mode == "block":
            self.edit.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
            self.edit.setLineWrapColumnOrWidth(max(10, round(self.r.width * self.canvas.zoom)))
        else:
            self.edit.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        pr = self.px_rect()
        self.setGeometry(pr.adjusted(-M, -M, M, M))
        self.edit.setGeometry(M, M, pr.width(), pr.height())
        self._place_chip()
        self.update()
        self.canvas.update()

    def _place_chip(self) -> None:
        self.chip.adjustSize()
        g = self.geometry()
        y = g.top() - self.chip.height() + 3
        if y < self.canvas.area.verticalScrollBar().value():
            y = g.bottom() - 3
        x = max(0, min(g.right() - self.chip.width(), self.canvas.width() - self.chip.width() - 4))
        self.chip.move(x, y)
        self.chip.raise_()
        self.raise_()

    def dispose(self) -> None:
        self.timer.stop()
        self.hide()
        self.chip.hide()
        self.chip.deleteLater()
        self.deleteLater()

    def set_position(self, pos: int) -> None:
        """Place le curseur (là où l'on a cliqué, comme dans Word)."""
        c = self.edit.textCursor()
        c.setPosition(max(0, min(pos, self.edit.document().characterCount() - 1)))
        self.edit.setTextCursor(c)
        self.formatChanged.emit()

    # ---- contrôle
    def schedule_check(self) -> None:
        self.timer.start()

    def check(self) -> bool:
        if self.mode == "box":
            self.overflow = not self.fit_fn(self.paragraphs(), self.styles, fitz.Rect(self.r))
        self.state.setVisible(self.overflow)
        bg = "#c5221f" if self.overflow else WORD_BLUE
        self.chip.setStyleSheet(
            f"#chip{{background:{bg};border-radius:3px;}} QLabel{{color:white;font-size:11px;}}"
            "QToolButton{color:white;font-weight:bold;padding:0 5px;border:none;border-radius:2px;}"
            "QToolButton:hover{background:rgba(255,255,255,0.22);}")
        self.reposition()
        return not self.overflow

    def commit(self) -> bool:
        if not self.check():
            self.canvas.message.emit(OVERFLOW)
            self.edit.setFocus()
            return False
        self.done.emit(True)
        return True

    # ---- poignées / déplacement
    def _handles(self) -> dict:
        if self.mode == "block":
            return {}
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
        col = QColor("#d93025") if self.overflow else QColor(WORD_BLUE)
        p.setPen(QPen(col, 1.2, Qt.PenStyle.SolidLine if self.mode == "box" else Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(M - 2, M - 2, -(M - 1), -(M - 1)))
        p.setPen(QPen(col, 1.2))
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
            if kx == "l":
                r.x0 = min(max(0.0, r0.x0 + dx), r.x1 - 12)
            elif kx == "r":
                r.x1 = max(min(pw, r0.x1 + dx), r.x0 + 12)
            if ky == "t":
                r.y0 = min(max(0.0, r0.y0 + dy), r.y1 - 8)
            elif ky == "b":
                r.y1 = max(min(ph, r0.y1 + dy), r.y0 + 8)
        self.r = r
        self.reposition()
        self.schedule_check()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if obj is self.edit and t == QEvent.Type.KeyPress:
            if ev.key() == Qt.Key.Key_Escape:
                self.done.emit(False)
                return True
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self.commit()
                    return True
                if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:  # pas de saut de ligne « mou »
                    self.edit.textCursor().insertBlock()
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


# =============================================================================== zone des pages

class Canvas(QWidget):
    edited = Signal()
    message = Signal(str)
    error = Signal(str)
    pageChanged = Signal(int)
    frameChanged = Signal()   # éditeur ouvert / fermé / style sous le curseur
    warn = Signal(str)

    def __init__(self, area: QScrollArea):
        super().__init__()
        self.area = area
        self.pdf: PdfDoc | None = None
        self.zoom = 1.25
        self.tool = "select"
        self.show_zones = True
        face = "calibri" if any(k == "calibri" for k, _ in available_faces()) else ""
        self.opt = CStyle("", 0, 11.0, (0.0, 0.0, 0.0), False, False, "sans", face)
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

    def to_canvas(self, pno: int, x: float, y: float) -> QPoint:
        r = self.rects[pno]
        return QPoint(int(r.x() + x * self.zoom), int(r.y() + y * self.zoom))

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

    def fit_page(self) -> None:
        if self.sizes_pt:
            w, h = self.sizes_pt[self.current_page()]
            vp = self.area.viewport().size()
            self.set_zoom(min((vp.width() - 2 * MARGIN) / w, (vp.height() - 2 * MARGIN) / h))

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
        except Exception:  # page corrompue : page blanche plutôt qu'un plantage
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
        p.fillRect(ev.rect(), QColor("#e6e6e6"))
        if not self.pdf:
            p.setPen(QColor("#666"))
            f = p.font()
            f.setPointSize(12)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Ouvrez un PDF (Ctrl+O) ou glissez-déposez un fichier ici")
            return
        for pno in range(self.page_at(ev.rect().top()), self.page_at(ev.rect().bottom()) + 1):
            r = self.rects[pno]
            if not r.intersects(ev.rect()):
                continue
            p.fillRect(r.translated(2, 2), QColor(0, 0, 0, 45))
            p.drawPixmap(r, self.get_pixmap(pno))
            self._paint_overlays(p, pno, r)
        self._schedule_prefetch()

    def _px(self, pno: int, rect) -> QRectF:
        o, z = self.rects[pno].topLeft(), self.zoom
        return QRectF(o.x() + rect.x0 * z, o.y() + rect.y0 * z, rect.width * z, rect.height * z)

    def _paint_overlays(self, p: QPainter, pno: int, r: QRect) -> None:
        fr = self.frame
        if fr and fr.origin and fr.origin[0] == pno and (fr.r.x0, fr.r.y0) != (fr.r0.x0, fr.r0.y0):
            p.fillRect(self._px(pno, fr.origin[1]), QColor(255, 255, 255, 215))
        if self.tool == "select" and not self.pdf.doc[pno].rotation:
            if self.show_zones:
                p.setPen(QPen(QColor(43, 87, 154, 70), 1, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                for b in self.pdf.text_blocks(pno):
                    p.drawRect(self._px(pno, b.rect + (-2, -2, 2, 2)))
            if self.hover and self.hover[0] == pno and not fr:
                p.setPen(QPen(QColor(WORD_BLUE), 1))
                p.setBrush(QColor(43, 87, 154, 18))
                p.drawRect(self._px(pno, fitz.Rect(self.hover[1]) + (-2, -2, 2, 2)))
        for i, (hp, rects) in enumerate(self.hits):
            if hp == pno:
                col = QColor(255, 140, 0, 140) if i == self.hit_i else QColor(255, 235, 0, 110)
                for hr in rects:
                    p.fillRect(self._px(pno, hr), col)
        if self.drag and self.drag[0] == pno:
            color = {"highlight": QColor(255, 220, 0), "erase": QColor(150, 150, 150)}.get(
                self.tool, QColor(WORD_BLUE))
            fill = QColor(color)
            fill.setAlpha(60)
            p.setPen(QPen(color, 1.2, Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRect(QRectF(self.drag[1], self.drag[2]).normalized())

    # ------------------------------------------------------------------ souris
    def set_tool(self, tool: str) -> None:
        self.close_editor(True)
        self.tool = tool
        self.hover = None
        self.setCursor(Qt.CursorShape.CrossCursor if tool != "select" else Qt.CursorShape.ArrowCursor)
        self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.tool != "select":
            self.set_tool("select")
            self.message.emit("Retour à l'édition du texte.")
        else:
            super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if not self.pdf or e.button() != Qt.MouseButton.LeftButton:
            return
        had_frame = self.frame is not None
        if had_frame and not self.close_editor(True):  # clic en dehors = valider (comme Word)
            return
        pos = e.position().toPoint()
        hit = self.locate(pos)
        if hit is None:
            return
        pno, pt = hit
        if self.tool == "select":
            self.edit_at(pno, (pt.x(), pt.y()), pos, quiet=had_frame)
        else:
            self.drag = [pno, QPointF(pos), QPointF(pos)]

    def mouseDoubleClickEvent(self, e):
        """Double-clic dans une zone vide : zone de texte à cet endroit (« cliquer-taper » de Word)."""
        if not self.pdf or self.tool != "select" or self.frame:
            return
        hit = self.locate(e.position().toPoint())
        if hit and not self.pdf.block_at(hit[0], (hit[1].x(), hit[1].y())):
            pno, pt = hit
            w = max(80.0, min(360.0, self.sizes_pt[pno][0] - pt.x() - 30))
            self.new_text_box(pno, fitz.Rect(pt.x(), pt.y() - self.opt.size, pt.x() + w,
                                             pt.y() + self.opt.size * 0.6))

    def mouseMoveEvent(self, e):
        if not self.pdf:
            return
        pos = e.position().toPoint()
        if self.drag:
            r = self.rects[self.drag[0]]
            self.drag[2] = QPointF(min(max(pos.x(), r.left()), r.right()), min(max(pos.y(), r.top()), r.bottom()))
            self.update()
            return
        if self.tool != "select":
            return
        hit = self.locate(pos)
        b = self.pdf.block_at(hit[0], (hit[1].x(), hit[1].y())) if hit else None
        hover = (hit[0], tuple(b.rect)) if b else None
        if hover != self.hover:
            self.hover = hover
            self.update()
        if hover:
            self.setCursor(Qt.CursorShape.IBeamCursor)
        else:
            self.unsetCursor()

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
        if t == "textbox":
            if sel.width() < 8 or sel.height() < 8:  # simple clic : zone d'une ligne
                w = max(80.0, min(360.0, self.sizes_pt[pno][0] - rect.x0 - 30))
                rect = fitz.Rect(rect.x0, rect.y0, rect.x0 + w, rect.y0 + self.opt.size * 1.6)
            self.set_tool("select")
            self.new_text_box(pno, rect)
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
            self.set_tool("select")
            self._apply(lambda: self.pdf.draw_rect(pno, rect, self.opt.color))
        elif t == "erase":
            self._apply(lambda: self.pdf.erase(pno, rect))
        elif t == "image":
            self.set_tool("select")
            path, _ = QFileDialog.getOpenFileName(self, "Insérer une image", "",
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

    # ------------------------------------------------------------------ édition
    def edit_at(self, pno: int, pt, click_pos: QPoint | None = None, quiet: bool = False) -> bool:
        """Ouvre l'édition du paragraphe sous le point (coordonnées PDF), curseur à cet endroit."""
        if self.pdf.doc[pno].rotation:
            self.message.emit("Remettez la page à 0° (Pages > Pivoter) pour modifier son texte.")
            return False
        block = self.pdf.block_at(pno, pt)
        if not block:
            if not quiet:
                self.message.emit("Pas de texte ici. Double-cliquez pour ajouter une zone de texte "
                                  "(ou Insertion > Zone de texte).")
            return False
        if not block.units:
            self.message.emit("Texte orienté (vertical ou incliné) : édition non prise en charge.")
            return False
        self._edit_block(pno, block)
        if self.frame:
            self.frame.set_position(char_index_at(block, pt))
        return True

    def _open_frame(self, fr: TextFrame, size: float) -> TextFrame:
        fr.done.connect(lambda ok, f=fr: self._frame_done(f, ok))
        fr.formatChanged.connect(self.frameChanged.emit)
        self.frame = fr
        self.hover = None
        self.update()
        self.frameChanged.emit()
        QTimer.singleShot(0, lambda f=fr: self.frame is f and self.area.ensureWidgetVisible(f, 40, 60))
        return fr

    def _edit_block(self, pno, block) -> None:
        if block.size * self.zoom < 10:  # texte minuscule à l'écran : on zoome pour une saisie lisible
            self.set_zoom(min(4.0, 13.0 / max(block.size, 1.0)))
        pdf, units = self.pdf, block.units
        x0 = min(min(u.x_first, u.x_rest) for u in units)
        right = max(u.right for u in units)
        first = next(c for c in block.lines[units[0].lines[0]] if c.c.strip())
        st0 = block.styles[first.sid]
        asc = pdf.display_font(pno, st0).font.ascender * st0.size
        top = first.y - max(asc, 0.75 * st0.size)
        r0 = fitz.Rect(x0, top, right, block.rect.y1)
        fr = TextFrame(self, pno, r0, pdf.paragraphs(block), block.styles, "block", units, None,
                       lambda paras, sts, r: pdf.edit_block(pno, block, paras, sts, (r.x0 - r0.x0, r.y0 - r0.y0)),
                       block)
        fr.origin = (pno, fitz.Rect(block.rect))
        self._open_frame(fr, block.size)

    def new_text_box(self, pno, rect) -> None:
        if self.pdf.doc[pno].rotation:
            self.message.emit("Remettez la page à 0° (Pages > Pivoter) pour y ajouter du texte.")
            return
        pdf = self.pdf
        fr = TextFrame(self, pno, rect, [[]], [self.opt], "box", None,
                       lambda ps, sts, r: pdf.box_fits(pno, ps, sts, r),
                       lambda ps, sts, r: pdf.add_rich_text(pno, r, ps, sts))
        self._open_frame(fr, self.opt.size)

    def _frame_done(self, fr: TextFrame, ok: bool) -> None:
        if self.frame is not fr:
            return
        if ok:
            try:
                fr.on_commit(fr.paragraphs(), fr.styles, fitz.Rect(fr.r))
            except EditError as ex:  # la zone reste ouverte, rien n'est perdu
                self.error.emit(str(ex))
                return
            except Exception as ex:
                self.error.emit(f"Erreur : {ex}")
                return
        self.frame = None
        fr.dispose()
        self.update()
        self.frameChanged.emit()
        if ok:
            self.edited.emit()
            if getattr(self.pdf, "warning", ""):
                self.warn.emit(self.pdf.warning)

    def close_editor(self, commit: bool) -> bool:
        """Ferme l'éditeur en cours. Renvoie False s'il reste ouvert (texte qui déborde)."""
        fr = self.frame
        if fr is None:
            return True
        if commit:
            return fr.commit() and self.frame is None
        fr.done.emit(False)
        return True

    # ------------------------------------------------------------------ recherche
    def set_hits(self, hits: list, current: int = -1) -> None:
        self.hits, self.hit_i = hits, current
        if 0 <= current < len(hits) and hits[current][1]:
            pno, rects = hits[current]
            r = rects[0]
            top = self.tops[pno] + int(r.y0 * self.zoom)
            sb = self.area.verticalScrollBar()
            if not sb.value() + 40 < top < sb.value() + self.area.viewport().height() - 40:
                sb.setValue(max(0, top - self.area.viewport().height() // 3))
        self.update()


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


# =============================================================================== rechercher / remplacer

class FindDialog(QDialog):
    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Rechercher et remplacer")
        self.matches: list = []
        self.cur = -1
        g = QGridLayout(self)
        self.find = QLineEdit()
        self.repl = QLineEdit()
        self.case = QCheckBox("Respecter la casse")
        g.addWidget(QLabel("Rechercher :"), 0, 0)
        g.addWidget(self.find, 0, 1, 1, 3)
        g.addWidget(QLabel("Remplacer par :"), 1, 0)
        g.addWidget(self.repl, 1, 1, 1, 3)
        g.addWidget(self.case, 2, 1, 1, 3)
        self.info = QLabel("")
        self.info.setStyleSheet("color:#555")
        g.addWidget(self.info, 3, 0, 1, 4)
        buttons = [("Précédent", lambda: self.step(-1)), ("Suivant", lambda: self.step(1)),
                   ("Remplacer", self.replace_one), ("Tout remplacer", self.replace_all)]
        for i, (label, fn) in enumerate(buttons):
            b = QPushButton(label)
            b.clicked.connect(fn)
            g.addWidget(b, 4, i)
            if label == "Suivant":
                b.setDefault(True)
        self.find.textChanged.connect(self.refresh)
        self.case.toggled.connect(self.refresh)

    def open_for(self, replace: bool) -> None:
        self.win.canvas.close_editor(True)
        self.show()
        self.raise_()
        self.activateWindow()
        (self.repl if replace and self.find.text() else self.find).setFocus()
        self.find.selectAll()
        self.refresh()

    def refresh(self, *_):
        pdf = self.win.pdf
        self.matches = pdf.find(self.find.text(), self.case.isChecked()) if pdf else []
        self.cur = -1
        self._show()

    def _show(self):
        self.win.canvas.set_hits([(m[0], m[5]) for m in self.matches], self.cur)
        n = len(self.matches)
        if not self.find.text():
            self.info.setText("")
        elif not n:
            self.info.setText("Aucun résultat.")
        else:
            self.info.setText(f"Résultat {self.cur + 1} sur {n}" if self.cur >= 0 else f"{n} résultat(s)")

    def step(self, d: int) -> None:
        if not self.matches:
            return
        self.cur = (self.cur + d) % len(self.matches) if self.cur >= 0 else (0 if d > 0 else len(self.matches) - 1)
        self._show()

    def replace_one(self) -> None:
        if not self.matches:
            return
        if self.cur < 0:
            self.step(1)
            return
        m = self.matches[self.cur]
        try:
            self.win.pdf.replace_match(m, self.repl.text())
        except EditError as ex:
            QMessageBox.warning(self, APP, str(ex))
            return
        self.win.on_edited()
        key = (m[0], m[1], m[2], m[3] + len(self.repl.text()))
        self.refresh()
        nxt = [i for i, x in enumerate(self.matches) if (x[0], x[1], x[2], x[3]) >= key]
        self.cur = nxt[0] if nxt else (0 if self.matches else -1)
        self._show()

    def replace_all(self) -> None:
        try:
            n = self.win.pdf.replace_all(self.find.text(), self.repl.text(), self.case.isChecked())
        except EditError as ex:
            QMessageBox.warning(self, APP, str(ex))
            return
        self.win.on_edited()
        self.refresh()
        self.info.setText(f"{n} remplacement(s) effectué(s). Ctrl+Z pour annuler.")

    def closeEvent(self, e):
        self.win.canvas.set_hits([])
        super().closeEvent(e)


# =============================================================================== fenêtre principale

RIBBON_CSS = f"""
QTabWidget#ribbon::pane {{ border:none; border-bottom:1px solid #d4d4d4; background:#f5f6f7; }}
QTabWidget#ribbon > QTabBar {{ background:{WORD_BLUE}; }}
QTabWidget#ribbon > QTabBar::tab {{ background:{WORD_BLUE}; color:white; padding:6px 16px; border:none;
    font-size:12px; }}
QTabWidget#ribbon > QTabBar::tab:selected {{ background:#f5f6f7; color:{WORD_BLUE}; }}
QTabWidget#ribbon > QTabBar::tab:hover:!selected {{ background:#3c6ab4; }}
QFrame#group {{ border-right:1px solid #dadbdc; }}
QLabel#grouptitle {{ color:#666; font-size:11px; }}
QWidget#ribbonpage QToolButton {{ border:1px solid transparent; border-radius:2px; padding:2px; }}
QWidget#ribbonpage QToolButton:hover {{ background:#dde7f3; border-color:#c5d5ea; }}
QWidget#ribbonpage QToolButton:checked {{ background:#c5d5ea; border-color:#9ab6dd; }}
QWidget#qat QToolButton {{ border:none; color:white; padding:2px 4px; font-size:14px; }}
QWidget#qat QToolButton:hover {{ background:#3c6ab4; }}
"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.pdf: PdfDoc | None = None
        self.setAcceptDrops(True)
        self.resize(1360, 900)
        self.setStyleSheet(RIBBON_CSS)

        self.area = ScrollArea()
        self.area.setWidgetResizable(False)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.canvas = Canvas(self.area)
        self.area.setWidget(self.canvas)

        self.actions: dict = {}
        self._build_actions()
        self.ribbon = self._build_ribbon()
        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.ribbon)
        v.addWidget(self.area, 1)
        self.setCentralWidget(central)

        self.thumbs = Thumbs()
        self.thumbs.setIconSize(QSize(110, 150))
        self.thumbs.setSpacing(6)
        self.thumbs.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.thumbs.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.thumbs.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.thumbs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(self.thumb_menu)
        dock = QDockWidget("Navigation", self)
        dock.setWidget(self.thumbs)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        dock.setMinimumWidth(170)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        self._thumb_queue: list[int] = []
        self._build_status()

        self.find_dialog = FindDialog(self)
        self.canvas.edited.connect(self.on_edited)
        self.canvas.message.connect(lambda m: self.statusBar().showMessage(m, 6000))
        self.canvas.error.connect(lambda m: QMessageBox.warning(self, APP, m))
        self.canvas.warn.connect(self.show_warning)
        self.canvas.pageChanged.connect(self.on_page_changed)
        self.canvas.frameChanged.connect(self.sync_format)
        self.area.verticalScrollBar().valueChanged.connect(lambda _: self.canvas.update_current())
        self.thumbs.itemClicked.connect(lambda it: self.canvas.goto_page(self.thumbs.row(it)))
        self.thumbs.reordered.connect(self.on_thumbs_reordered)
        self.sync_format()
        self.update_ui()

    # ------------------------------------------------------------------ actions
    def _act(self, key, text, slot, shortcut=None, tip=None, checkable=False, glyph=None) -> QAction:
        a = QAction(text, self)
        if shortcut:
            shortcuts = shortcut if isinstance(shortcut, list) else [shortcut]
            a.setShortcuts([QKeySequence(s) for s in shortcuts])
            tip = f"{tip or text} ({shortcuts[0]})"
        a.setToolTip(tip or text)
        a.setStatusTip(tip or text)
        a.setCheckable(checkable)
        if glyph:
            a.setIcon(glyph_icon(glyph))
        a.triggered.connect(slot)
        self.addAction(a)  # raccourcis actifs partout dans la fenêtre
        self.actions[key] = a
        return a

    def _build_actions(self) -> None:
        c = self.canvas
        A = self._act
        A("new", "Nouveau", self.on_new, "Ctrl+N", "Nouveau document vierge", glyph="🗋")
        A("open", "Ouvrir", self.on_open, "Ctrl+O", "Ouvrir un PDF", glyph="📂")
        A("save", "Enregistrer", self.on_save, "Ctrl+S", glyph="💾")
        A("saveas", "Enregistrer sous", self.on_save_as, ["F12", "Ctrl+Shift+S"], glyph="🖫")
        A("undo", "Annuler", self.on_undo, "Ctrl+Z", glyph="↶")
        A("redo", "Rétablir", self.on_redo, "Ctrl+Y", glyph="↷")
        A("paste", "Coller", lambda: self._clip("paste"), tip="Coller dans le texte en cours", glyph="📋")
        A("cut", "Couper", lambda: self._clip("cut"), glyph="✂")
        A("copy", "Copier", lambda: self._clip("copy"), glyph="⧉")
        A("bold", "G", lambda: self.fmt_toggle("bold"), ["Ctrl+G", "Ctrl+B"], "Gras", True)
        A("italic", "I", lambda: self.fmt_toggle("italic"), "Ctrl+I", "Italique", True)
        A("underline", "S", lambda: self.fmt_toggle("underline"), "Ctrl+U", "Souligné", True)
        A("find", "Rechercher", lambda: self.find_dialog.open_for(False), "Ctrl+F", glyph="🔍")
        A("replace", "Remplacer", lambda: self.find_dialog.open_for(True), "Ctrl+H", glyph="⇄")
        A("textbox", "Zone de texte", lambda: self.pick_tool("textbox"), tip="Cliquez ou tracez la zone",
          glyph="🅰")
        A("image", "Image", lambda: self.pick_tool("image"), tip="Tracez la zone de l'image", glyph="🖼")
        A("rect", "Rectangle", lambda: self.pick_tool("rect"), tip="Tracez un rectangle", glyph="▭")
        A("highlight", "Surligneur", lambda: self.pick_tool("highlight"),
          tip="Surligner du texte (Échap pour arrêter)", checkable=True, glyph="🖍")
        A("erase", "Gomme", lambda: self.pick_tool("erase"),
          tip="Effacer une zone (Échap pour arrêter)", checkable=True, glyph="⌫")
        A("rotate", "Pivoter", self.on_rotate, "Ctrl+R", "Pivoter la page", glyph="⟳")
        A("dup", "Dupliquer", self.on_duplicate, tip="Dupliquer la page", glyph="⧉")
        A("blank", "Page blanche", self.on_blank, tip="Insérer une page blanche après la page courante",
          glyph="🗋")
        A("delete", "Supprimer", self.on_delete, "Ctrl+Shift+Del", "Supprimer la page", glyph="🗑")
        A("merge", "Fusionner", self.on_merge, tip="Ajouter un autre PDF à la fin", glyph="⊕")
        A("extract", "Extraire", self.on_extract, tip="Enregistrer les pages sélectionnées à part", glyph="⇪")
        A("zoomin", "Zoom +", lambda: c.set_zoom(c.zoom * 1.2), ["Ctrl++", "Ctrl+="], glyph="🔎")
        A("zoomout", "Zoom −", lambda: c.set_zoom(c.zoom / 1.2), "Ctrl+-", glyph="🔍")
        A("zoom100", "100 %", lambda: c.set_zoom(96 / 72), tip="Taille réelle", glyph="①")
        A("fitw", "Largeur de page", c.fit_width, "Ctrl+0", glyph="↔")
        A("fitp", "Page entière", c.fit_page, glyph="▯")
        A("zones", "Zones de texte", self.on_zones, tip="Afficher le contour des zones de texte modifiables",
          checkable=True, glyph="⬚")
        self.actions["zones"].setChecked(True)

    # ------------------------------------------------------------------ ruban
    def _btn(self, key: str, big: bool = True) -> QToolButton:
        b = QToolButton()
        b.setDefaultAction(self.actions[key])
        b.setAutoRaise(True)
        if big:
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setIconSize(QSize(30, 30))
            b.setMinimumWidth(56)
        else:
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setIconSize(QSize(16, 16))
        return b

    def _group(self, title: str, content: QWidget) -> QFrame:
        g = QFrame()
        g.setObjectName("group")
        v = QVBoxLayout(g)
        v.setContentsMargins(6, 3, 8, 2)
        v.setSpacing(1)
        v.addWidget(content, 1)
        t = QLabel(title)
        t.setObjectName("grouptitle")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(t)
        return g

    def _row(self, *widgets) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(2)
        for x in widgets:
            h.addWidget(x)
        h.addStretch(1)
        return w

    def _page(self, *groups) -> QWidget:
        w = QWidget()
        w.setObjectName("ribbonpage")
        h = QHBoxLayout(w)
        h.setContentsMargins(4, 2, 4, 0)
        h.setSpacing(0)
        for g in groups:
            h.addWidget(g)
        h.addStretch(1)
        w.setFixedHeight(96)
        return w

    def _palette_menu(self, colors, on_pick, more: bool, none_label: str | None = None) -> QMenu:
        menu = QMenu(self)
        grid = QWidget()
        g = QGridLayout(grid)
        g.setContentsMargins(6, 6, 6, 6)
        g.setSpacing(3)
        for i, (name, hexa) in enumerate(colors):
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setToolTip(name)
            b.setStyleSheet(f"QToolButton{{background:{hexa};border:1px solid #aaa;}}"
                            "QToolButton:hover{border:2px solid #f39c12;}")
            b.clicked.connect(lambda _=False, h=hexa: (menu.close(), on_pick(QColor(h))))
            g.addWidget(b, i // 8, i % 8)
        wa = QWidgetAction(menu)
        wa.setDefaultWidget(grid)
        menu.addAction(wa)
        if none_label:
            menu.addAction(none_label, lambda: on_pick(None))
        if more:
            def other():
                col = QColorDialog.getColor(QColor("#000000"), self, "Autres couleurs")
                if col.isValid():
                    on_pick(col)
            menu.addAction("Autres couleurs…", other)
        return menu

    def _build_ribbon(self) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setObjectName("ribbon")
        tabs.setDocumentMode(True)

        # barre d'accès rapide (à gauche des onglets, comme Word)
        qat = QWidget()
        qat.setObjectName("qat")
        h = QHBoxLayout(qat)
        h.setContentsMargins(6, 0, 10, 0)
        h.setSpacing(0)
        for key, txt in (("save", "💾"), ("undo", "↶"), ("redo", "↷")):
            b = QToolButton()
            b.setText(txt)
            b.setToolTip(self.actions[key].toolTip())
            b.clicked.connect(self.actions[key].trigger)
            h.addWidget(b)
        tabs.setCornerWidget(qat, Qt.Corner.TopLeftCorner)

        # --- Fichier
        tabs.addTab(self._page(
            self._group("Fichier", self._row(*(self._btn(k) for k in ("new", "open", "save", "saveas"))))),
            "Fichier")

        # --- Accueil
        clip = QWidget()
        cg = QGridLayout(clip)
        cg.setContentsMargins(0, 0, 0, 0)
        cg.setSpacing(0)
        cg.addWidget(self._btn("paste"), 0, 0, 2, 1)
        cg.addWidget(self._btn("cut", False), 0, 1)
        cg.addWidget(self._btn("copy", False), 1, 1)

        self.face_box = QComboBox()
        self.face_box.setMinimumWidth(170)
        self.face_box.setMaxVisibleItems(20)
        self.face_box.addItem("Police d'origine", "")
        for key, label in available_faces():
            self.face_box.addItem(label, key)
        self.face_box.setToolTip("Police")
        self.face_box.activated.connect(lambda i: self.fmt(face=self.face_box.itemData(i) or ""))
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        self.size_box.addItems(SIZES)
        self.size_box.setFixedWidth(62)
        self.size_box.setToolTip("Taille de police")
        self.size_box.activated.connect(lambda _: self.on_size_entered())
        self.size_box.lineEdit().editingFinished.connect(self.on_size_entered)
        grow, shrink = QToolButton(), QToolButton()
        grow.setText("A⁺")
        grow.setToolTip("Augmenter la taille (Ctrl+>)")
        grow.clicked.connect(lambda: self.bump_size(1))
        shrink.setText("A⁻")
        shrink.setToolTip("Réduire la taille (Ctrl+<)")
        shrink.clicked.connect(lambda: self.bump_size(-1))
        for key, seq in (("grow", "Ctrl+Shift+>"), ("shrink", "Ctrl+<")):
            a = QAction(self)
            a.setShortcut(QKeySequence(seq))
            a.triggered.connect(lambda _=False, d=(1 if key == "grow" else -1): self.bump_size(d))
            self.addAction(a)

        self.b_bold, self.b_italic, self.b_under = (self._btn(k, False) for k in ("bold", "italic", "underline"))
        for b, css in ((self.b_bold, "font-weight:bold;"), (self.b_italic, "font-style:italic;"),
                       (self.b_under, "text-decoration:underline;")):
            b.setStyleSheet(f"QToolButton{{{css}font-family:'Times New Roman';font-size:15px;min-width:22px;}}")
        self.font_color = QColor("#c00000")
        self.b_color = QToolButton()
        self.b_color.setToolTip("Couleur de police")
        self.b_color.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.b_color.clicked.connect(lambda: self.fmt(color=rgb(self.font_color)))
        self.b_color.setMenu(self._palette_menu([(h, h) for h in THEME_COLORS], self.pick_font_color, True))
        self.hl_color = QColor("#ffff00")
        self.b_hl = QToolButton()
        self.b_hl.setToolTip("Couleur de surbrillance du texte")
        self.b_hl.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.b_hl.clicked.connect(lambda: self.fmt(highlight=rgb(self.hl_color)))
        self.b_hl.setMenu(self._palette_menu(HIGHLIGHTS, self.pick_highlight, False, "Aucune couleur"))
        self._update_color_icons()
        font = QWidget()
        fg = QVBoxLayout(font)
        fg.setContentsMargins(0, 2, 0, 0)
        fg.setSpacing(3)
        fg.addWidget(self._row(self.face_box, self.size_box, grow, shrink))
        fg.addWidget(self._row(self.b_bold, self.b_italic, self.b_under, self.b_color, self.b_hl))

        edit = QWidget()
        eg = QVBoxLayout(edit)
        eg.setContentsMargins(0, 0, 0, 0)
        eg.setSpacing(0)
        eg.addWidget(self._btn("find", False))
        eg.addWidget(self._btn("replace", False))
        eg.addStretch(1)

        tabs.addTab(self._page(self._group("Presse-papiers", clip), self._group("Police", font),
                               self._group("Modification", edit)), "Accueil")
        tabs.addTab(self._page(
            self._group("Texte", self._row(self._btn("textbox"))),
            self._group("Illustrations", self._row(self._btn("image"), self._btn("rect"))),
            self._group("Annoter", self._row(self._btn("highlight"), self._btn("erase")))), "Insertion")
        tabs.addTab(self._page(
            self._group("Page courante / sélection",
                        self._row(*(self._btn(k) for k in ("rotate", "dup", "blank", "delete")))),
            self._group("Document", self._row(self._btn("merge"), self._btn("extract")))), "Pages")
        tabs.addTab(self._page(
            self._group("Zoom", self._row(*(self._btn(k) for k in ("zoomin", "zoomout", "zoom100", "fitw", "fitp")))),
            self._group("Afficher", self._row(self._btn("zones")))), "Affichage")
        tabs.setCurrentIndex(1)
        return tabs

    def _build_status(self) -> None:
        sb = self.statusBar()
        sb.setStyleSheet("QStatusBar{background:#f3f3f3;border-top:1px solid #d4d4d4;}")
        self.st_page = QLabel()
        self.st_words = QLabel()
        sb.addWidget(self.st_page)
        sb.addWidget(self.st_words)
        minus, plus = QToolButton(), QToolButton()
        minus.setText("−")
        plus.setText("+")
        minus.setAutoRaise(True)
        plus.setAutoRaise(True)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(25, 400)
        self.zoom_slider.setFixedWidth(140)
        self.zoom_label = QLabel("125 %")
        self.zoom_label.setFixedWidth(46)
        minus.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom / 1.1))
        plus.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom * 1.1))
        self.zoom_slider.valueChanged.connect(lambda v: self.canvas.set_zoom(v / 100))
        for w in (minus, self.zoom_slider, plus, self.zoom_label):
            sb.addPermanentWidget(w)
        self._words = 0

    def show_warning(self, msg: str) -> None:
        self.statusBar().setStyleSheet("QStatusBar{background:#fde7e9;border-top:1px solid #d4d4d4;}")
        self.statusBar().showMessage("⚠ " + msg, 15000)
        QTimer.singleShot(15000, lambda: self.statusBar().setStyleSheet(
            "QStatusBar{background:#f3f3f3;border-top:1px solid #d4d4d4;}"))

    # ------------------------------------------------------------------ mise en forme
    def _clip(self, op: str) -> None:
        fr = self.canvas.frame
        if fr:
            getattr(fr.edit, op)()
        else:
            self.statusBar().showMessage("Cliquez d'abord dans un texte.", 4000)

    def fmt(self, **chg) -> None:
        """Applique une mise en forme : à la sélection si on édite, sinon au prochain texte ajouté."""
        fr = self.canvas.frame
        if fr:
            fr.restyle(**chg)
        else:
            self.canvas.opt = dataclasses.replace(self.canvas.opt, **chg)
            self.statusBar().showMessage("Mise en forme retenue pour la prochaine zone de texte.", 4000)
        self.sync_format()

    def fmt_toggle(self, attr: str) -> None:
        fr = self.canvas.frame
        st = fr.current_style() if fr else self.canvas.opt
        self.fmt(**{attr: not getattr(st, attr)})

    def on_size_entered(self) -> None:
        try:
            v = float(self.size_box.currentText().replace(",", ".").replace("pt", "").strip())
        except ValueError:
            self.sync_format()
            return
        v = max(1.0, min(400.0, v))
        fr = self.canvas.frame
        st = fr.current_style() if fr else self.canvas.opt
        if abs(st.size - v) > 0.01:
            self.fmt(size=v)

    def bump_size(self, d: int) -> None:
        fr = self.canvas.frame
        st = fr.current_style() if fr else self.canvas.opt
        vals = [float(s.replace(",", ".")) for s in SIZES]
        if d > 0:
            v = next((x for x in vals if x > st.size + 0.01), st.size + 10)
        else:
            v = next((x for x in reversed(vals) if x < st.size - 0.01), max(1.0, st.size - 1))
        self.fmt(size=v)

    def pick_font_color(self, col: QColor) -> None:
        self.font_color = col
        self._update_color_icons()
        self.fmt(color=rgb(col))

    def pick_highlight(self, col: QColor | None) -> None:
        if col is not None:
            self.hl_color = col
            self._update_color_icons()
        self.fmt(highlight=rgb(col) if col is not None else None)

    def _update_color_icons(self) -> None:
        self.b_color.setIcon(color_icon("A", self.font_color))
        self.b_hl.setIcon(color_icon("✎", self.hl_color))

    def sync_format(self) -> None:
        """Le ruban affiche le style du texte sous le curseur (ou celui du prochain texte ajouté)."""
        fr = self.canvas.frame
        st = fr.current_style() if fr else self.canvas.opt
        for w in (self.face_box, self.size_box):
            w.blockSignals(True)
        if st.face:
            i = self.face_box.findData(st.face)
            self.face_box.setItemText(0, "Police d'origine")
            self.face_box.setCurrentIndex(max(0, i))
        else:
            label = "Police d'origine"
            if fr and st.font:
                label = f"{self.pdf.display_font(fr.pno, st).label} (police du PDF)"
            self.face_box.setItemText(0, label)
            self.face_box.setCurrentIndex(0)
        size = f"{st.size:g}".replace(".", ",")
        self.size_box.setEditText(size)
        for w in (self.face_box, self.size_box):
            w.blockSignals(False)
        self.actions["bold"].setChecked(st.bold)
        self.actions["italic"].setChecked(st.italic)
        self.actions["underline"].setChecked(st.underline)
        editing = fr is not None
        for k in ("paste", "cut", "copy"):
            self.actions[k].setEnabled(editing)

    # ------------------------------------------------------------------ outils
    def pick_tool(self, tool: str) -> None:
        if not self.pdf:
            return
        c = self.canvas
        if tool in ("highlight", "erase") and c.tool == tool:  # second clic = arrêter
            tool = "select"
        c.set_tool(tool)
        self.actions["highlight"].setChecked(c.tool == "highlight")
        self.actions["erase"].setChecked(c.tool == "erase")
        msgs = {"textbox": "Cliquez (ou tracez) l'emplacement de la zone de texte.",
                "image": "Tracez la zone où placer l'image.", "rect": "Tracez le rectangle.",
                "highlight": "Glissez sur le texte à surligner. Échap pour arrêter.",
                "erase": "Glissez sur la zone à effacer. Échap pour arrêter.",
                "select": "Cliquez dans un texte pour le modifier."}
        self.statusBar().showMessage(msgs[c.tool], 8000)

    def on_zones(self) -> None:
        self.canvas.show_zones = self.actions["zones"].isChecked()
        self.canvas.update()

    # ------------------------------------------------------------------ état
    def update_ui(self) -> None:
        has = self.pdf is not None
        for k, a in self.actions.items():
            if k not in ("new", "open"):
                a.setEnabled(has)
        if has:
            self.actions["undo"].setEnabled(bool(self.pdf.history.undo_stack) or self.canvas.frame is not None)
            self.actions["redo"].setEnabled(bool(self.pdf.history.redo_stack) or self.canvas.frame is not None)
        name = os.path.basename(self.pdf.path) if has and self.pdf.path else "Document sans titre"
        self.setWindowTitle(f"{name}{' *' if has and self.pdf.dirty else ''} - {APP}" if has else APP)
        n = self.pdf.page_count if has else 0
        self.st_page.setText(f"  Page {self.canvas.current_page() + 1} sur {n}  " if has else "")
        self.st_words.setText(f"  {self._words} mots  " if has else "")
        z = int(round(self.canvas.zoom * 100))
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(z)
        self.zoom_slider.blockSignals(False)
        self.zoom_label.setText(f"{z} %")
        self.sync_format()

    def count_words(self) -> None:
        if not self.pdf:
            return
        if self.pdf.page_count > 80 and self._words:  # gros document : compté une seule fois
            return
        n = 0
        for i in range(min(self.pdf.page_count, 300)):
            n += len(self.pdf.doc[i].get_text("words"))
        self._words = n
        self.update_ui()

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
        QTimer.singleShot(50, self.count_words)
        self.update_ui()

    # ------------------------------------------------------------------ miniatures
    def rebuild_thumbs(self) -> None:
        self.thumbs.clear()
        n = self.pdf.page_count if self.pdf else 0
        for i in range(n):
            it = QListWidgetItem(f"{i + 1}")
            it.setData(Qt.ItemDataRole.UserRole, i)
            it.setSizeHint(QSize(150, 180))
            it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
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
                pix = self.pdf.render(i, 110.0 / w)
                img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
                self.thumbs.item(i).setIcon(QIcon(QPixmap.fromImage(img)))
        QTimer.singleShot(8, self._thumb_tick)

    def thumb_menu(self, pos) -> None:
        if not self.pdf:
            return
        m = QMenu(self)
        for k in ("rotate", "dup", "blank", "delete", "extract"):
            m.addAction(self.actions[k])
        m.exec(self.thumbs.mapToGlobal(pos))

    def selected_pages(self) -> list[int]:
        sel = sorted(self.thumbs.row(it) for it in self.thumbs.selectedItems())
        return sel or [self.canvas.current_page()]

    def on_thumbs_reordered(self) -> None:
        order = [self.thumbs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.thumbs.count())]
        try:
            self.pdf.reorder(order)
        except EditError as ex:
            QMessageBox.warning(self, APP, str(ex))
        self.on_edited()

    # ------------------------------------------------------------------ fichiers
    def maybe_save(self) -> bool:
        if not self.canvas.close_editor(True):
            return False
        if not (self.pdf and self.pdf.dirty):
            return True
        name = os.path.basename(self.pdf.path) if self.pdf.path else "ce document"
        r = QMessageBox.question(self, APP, f"Voulez-vous enregistrer les modifications apportées à {name} ?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.on_save()
        return r == QMessageBox.StandardButton.Discard

    def on_new(self, *_):
        if self.maybe_save():
            self._set_doc(PdfDoc.new_blank())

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
                    QMessageBox.warning(self, APP, str(ex))
                    return
                pw, ok = QInputDialog.getText(self, "PDF protégé", "Mot de passe :",
                                              echo=QLineEdit.EchoMode.Password)
                if not ok:
                    return
            except Exception as ex:
                QMessageBox.critical(self, APP, f"Impossible d'ouvrir ce fichier :\n{ex}")
                return
        self._set_doc(pdf)

    def _set_doc(self, pdf: PdfDoc) -> None:
        self.find_dialog.hide()
        self._words = 0
        self.pdf = pdf
        self.canvas.set_doc(pdf)
        self.rebuild_thumbs()
        self.canvas.fit_width()
        QTimer.singleShot(0, lambda: self.area.verticalScrollBar().setValue(0))
        self.count_words()
        self.update_ui()

    def on_save(self, *_) -> bool:
        if not self.canvas.close_editor(True) or not self.pdf:
            return False
        if not self.pdf.path:
            return self.on_save_as()
        return self._save(self.pdf.path)

    def on_save_as(self, *_) -> bool:
        if not self.canvas.close_editor(True) or not self.pdf:
            return False
        path, _ = QFileDialog.getSaveFileName(self, "Enregistrer sous", self.pdf.path or "", "PDF (*.pdf)")
        if not path:
            return False
        return self._save(path if path.lower().endswith(".pdf") else path + ".pdf")

    def _save(self, path: str) -> bool:
        try:
            self.pdf.save(path)
        except Exception as ex:
            QMessageBox.critical(self, APP, f"Échec de l'enregistrement :\n{ex}")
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
            QMessageBox.warning(self, APP, str(ex))
            return
        except Exception as ex:
            QMessageBox.critical(self, APP, f"Erreur : {ex}")
            return
        self.on_edited()

    def on_undo(self, *_):
        fr = self.canvas.frame
        if fr:  # pendant la saisie : annule la frappe, comme Word
            fr.edit.undo()
            return
        if self.pdf and self.pdf.undo():
            self.on_edited()

    def on_redo(self, *_):
        fr = self.canvas.frame
        if fr:
            fr.edit.redo()
            return
        if self.pdf and self.pdf.redo():
            self.on_edited()

    def on_rotate(self, *_):
        pages = self.selected_pages()
        self._run(lambda: [self.pdf.rotate_page(p) for p in pages])

    def on_duplicate(self, *_):
        p = self.selected_pages()[-1]
        self._run(lambda: self.pdf.duplicate_page(p))

    def on_blank(self, *_):
        p = self.selected_pages()[-1]
        self._run(lambda: self.pdf.insert_blank(p))

    def on_delete(self, *_):
        if self.canvas.frame:
            return
        pages = self.selected_pages()
        r = QMessageBox.question(self, APP, f"Supprimer {len(pages)} page(s) ?")
        if r == QMessageBox.StandardButton.Yes:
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

    # ------------------------------------------------------------------ captures (CI)
    def screenshot_steps(self):
        """Scénario de démonstration utilisé par tools/screenshots.py."""
        c = self.canvas
        state = {}

        def open_para():
            hits = self.pdf.find("glissières")
            pno, rect = hits[0][0], hits[0][5][0]
            c.edit_at(pno, (rect.x0 + 1, (rect.y0 + rect.y1) / 2))
            state["frame"] = c.frame

        def type_words():
            c.frame.edit.insertPlainText("nouvelles ")

        def bold_red():
            fr = c.frame
            doc_text = fr.edit.toPlainText()
            i = doc_text.index("mardi")
            cur = fr.edit.textCursor()
            cur.setPosition(i)
            cur.setPosition(i + len("mardi 14 octobre"), QTextCursor.MoveMode.KeepAnchor)
            fr.edit.setTextCursor(cur)
            self.fmt(underline=True)
            self.pick_font_color(QColor("#c00000"))
            self.pick_highlight(QColor("#ffff00"))

        def commit():
            c.close_editor(True)

        def reopen():
            hits = self.pdf.find("Points à suivre")
            pno, rect = hits[0][0], hits[0][5][0]
            c.edit_at(pno, (rect.x0 + 2, (rect.y0 + rect.y1) / 2))

        def find():
            c.close_editor(True)
            self.find_dialog.open_for(True)
            self.find_dialog.find.setText("PR")
            self.find_dialog.step(1)

        def insertion_tab():
            self.find_dialog.hide()
            c.set_hits([])
            self.ribbon.setCurrentIndex(2)

        return [("02_clic_dans_le_texte.png", open_para), ("03_saisie.png", type_words),
                ("04_mise_en_forme_selection.png", bold_red), ("05_valide.png", commit),
                ("06_reedition.png", reopen), ("07_rechercher_remplacer.png", find),
                ("08_onglet_insertion.png", insertion_tab)]


def main(argv: list[str] | None = None) -> None:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName(APP)
    win = MainWindow()
    win.show()
    args = app.arguments()
    if len(args) > 1 and os.path.isfile(args[1]):
        win.open_path(args[1])
    sys.exit(app.exec())
