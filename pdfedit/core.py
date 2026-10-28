"""Cœur d'édition PDF, sans dépendance à Qt (donc testable seul).

Principe : le PDF est ouvert depuis la mémoire (pas verrouillé sur disque), chaque
modification prend d'abord un instantané pour l'annuler/rétablir.
"""
from __future__ import annotations

import functools
import os
import statistics
from dataclasses import dataclass, field

try:
    import pymupdf as fitz
except ImportError:  # anciennes versions de PyMuPDF
    import fitz  # type: ignore

# --------------------------------------------------------------------------- polices

BASE14 = {
    ("sans", False, False): "helv", ("sans", True, False): "hebo",
    ("sans", False, True): "heit", ("sans", True, True): "hebi",
    ("serif", False, False): "tiro", ("serif", True, False): "tibo",
    ("serif", False, True): "tiit", ("serif", True, True): "tibi",
    ("mono", False, False): "cour", ("mono", True, False): "cobo",
    ("mono", False, True): "coit", ("mono", True, True): "cobi",
}

# famille normalisée -> (normal, gras, italique, gras-italique)
SYSTEM_FONTS = {
    "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "timesnewroman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    "couriernew": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "segoeui": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    "tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
}


def _font_dirs() -> list[str]:
    dirs = []
    if os.name == "nt":
        dirs.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    dirs += ["/Library/Fonts", "/System/Library/Fonts/Supplemental",
             "/usr/share/fonts/truetype/msttcorefonts"]
    return [d for d in dirs if os.path.isdir(d)]


def _find_font_file(filename: str) -> str | None:
    for d in _font_dirs():
        p = os.path.join(d, filename)
        if os.path.isfile(p):
            return p
    return None


def style_of(font_name: str, flags: int) -> tuple[str, bool, bool]:
    """Déduit (famille, gras, italique) d'une police PDF."""
    n = font_name.split("+")[-1].lower()
    bold = bool(flags & 16) or any(k in n for k in ("bold", "black", "heavy"))
    italic = bool(flags & 2) or any(k in n for k in ("italic", "oblique"))
    if flags & 8 or any(k in n for k in ("courier", "mono", "consolas")):
        fam = "mono"
    elif flags & 4 or any(k in n for k in ("times", "serif", "georgia", "garamond", "cambria")):
        fam = "serif"
    else:
        fam = "sans"
    return fam, bold, italic


def resolve_font(font_name: str, flags: int) -> tuple[str, str | None]:
    """Retourne (nom, fichier_ttf|None). Police système proche si trouvée, sinon base-14."""
    fam, bold, italic = style_of(font_name, flags)
    norm = "".join(ch for ch in font_name.split("+")[-1].lower() if ch.isalnum())
    for key, files in SYSTEM_FONTS.items():
        if norm.startswith(key):
            path = _find_font_file(files[(1 if bold else 0) + (2 if italic else 0)])
            if path:
                return f"X{key}{int(bold)}{int(italic)}", path
    return BASE14[(fam, bold, italic)], None


@functools.lru_cache(maxsize=32)
def _font(fontname: str, fontfile: str | None):
    try:
        return fitz.Font(fontfile=fontfile) if fontfile else fitz.Font(fontname)
    except Exception:
        return None


def _sanitize(text: str, fontname: str, fontfile: str | None) -> str:
    """Remplace par « ? » les caractères que la police ne sait pas dessiner."""
    font = _font(fontname, fontfile)
    if font is None:
        return text
    return "".join(c if (c in "\n \t" or font.has_glyph(ord(c))) else "?" for c in text)


OVERFLOW = "Le texte dépasse de la boîte : agrandissez-la (poignées) ou réduisez la taille."


def text_fits(rect, text: str, fontname: str, fontfile: str | None, size: float,
              lineheight: float | None = None) -> bool:
    """Vrai si `text` tient dans `rect` (test sur une page jetable, rien n'est modifié)."""
    r = fitz.Rect(rect)
    if r.is_empty or r.width < 2:
        return False
    if not text.strip():
        return True
    tmp = fitz.open()
    try:
        page = tmp.new_page(width=max(r.x1 + 10, 50), height=max(r.y1 + 10, 50))
        rc = page.insert_textbox(r + (0, 0, 1, 1), _sanitize(text, fontname, fontfile), fontsize=size,
                                 fontname=fontname, fontfile=fontfile, lineheight=lineheight)
        return rc >= 0
    except Exception:
        return False
    finally:
        tmp.close()


# --------------------------------------------------------------------------- données

@dataclass
class TextBlock:
    rect: "fitz.Rect"
    text: str
    font: str
    size: float
    color: tuple
    flags: int
    lineheight: float | None
    paragraph: bool


def _color_tuple(c: int) -> tuple:
    return (((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255)


def _build_block(b: dict) -> TextBlock | None:
    lines = [l for l in b.get("lines", []) if any(s["text"].strip() for s in l["spans"])]
    if not lines:
        return None
    spans = [s for l in lines for s in l["spans"] if s["text"].strip()]
    dom = max(spans, key=lambda s: len(s["text"]))
    rect = fitz.Rect(b["bbox"])
    texts = ["".join(s["text"] for s in l["spans"]).rstrip() for l in lines]

    paragraph = False
    lineheight = None
    if len(lines) > 1:
        rights = [fitz.Rect(l["bbox"]).x1 for l in lines[:-1]]
        full = sum(1 for x in rights if rect.x1 - x <= 0.08 * rect.width + 2)
        paragraph = full >= 0.7 * len(rights)
        ys = [l["spans"][0]["origin"][1] for l in lines]
        pitches = [b2 - a for a, b2 in zip(ys, ys[1:]) if b2 > a]
        if pitches and dom["size"] > 0:
            lineheight = statistics.median(pitches) / dom["size"]
    text = " ".join(texts) if paragraph else "\n".join(texts)
    return TextBlock(rect, text, dom["font"], dom["size"], _color_tuple(dom["color"]),
                     dom["flags"], lineheight, paragraph)


class History:
    def __init__(self, limit: int = 25, max_bytes: int = 400 * 1024 * 1024):
        self.undo_stack: list[bytes] = []
        self.redo_stack: list[bytes] = []
        self.limit, self.max_bytes = limit, max_bytes

    def push(self, data: bytes) -> None:
        self.undo_stack.append(data)
        self.redo_stack.clear()
        while len(self.undo_stack) > self.limit or (
                len(self.undo_stack) > 2 and sum(map(len, self.undo_stack)) > self.max_bytes):
            self.undo_stack.pop(0)

    def undo(self, current: bytes) -> bytes | None:
        if not self.undo_stack:
            return None
        self.redo_stack.append(current)
        return self.undo_stack.pop()

    def redo(self, current: bytes) -> bytes | None:
        if not self.redo_stack:
            return None
        self.undo_stack.append(current)
        return self.redo_stack.pop()


class EditError(Exception):
    """Erreur lisible à afficher à l'utilisateur."""


# --------------------------------------------------------------------------- document

@dataclass
class PdfDoc:
    doc: "fitz.Document"
    path: str | None = None
    dirty: bool = False
    history: History = field(default_factory=History)
    changed: set | None = field(default_factory=set)  # pages modifiées ; None = tout
    _blocks: dict = field(default_factory=dict)

    # ---- ouverture / sauvegarde
    @classmethod
    def open(cls, path: str, password: str | None = None) -> "PdfDoc":
        with open(path, "rb") as f:
            data = f.read()
        doc = fitz.open(stream=data, filetype="pdf")
        if doc.needs_pass and not (password and doc.authenticate(password)):
            doc.close()
            raise EditError("PASSWORD")
        return cls(doc, path)

    @classmethod
    def new_blank(cls) -> "PdfDoc":
        doc = fitz.open()
        doc.new_page(width=595, height=842)
        return cls(doc)

    def snapshot(self) -> bytes:
        return self.doc.tobytes()

    def save(self, path: str | None = None) -> str:
        path = path or self.path
        if not path:
            raise EditError("Aucun chemin de sauvegarde.")
        tmp = path + ".tmp"
        self.doc.save(tmp, garbage=3, deflate=True)
        os.replace(tmp, path)
        self.path, self.dirty = path, False
        return path

    # ---- historique
    def _checkpoint(self) -> None:
        self.history.push(self.snapshot())
        self.dirty = True

    def _touch(self, *pnos: int) -> None:
        if self.changed is not None:
            self.changed.update(pnos)
        for p in pnos:
            self._blocks.pop(p, None)

    def _touch_all(self) -> None:
        self.changed = None
        self._blocks.clear()

    def pop_changed(self) -> set | None:
        c, self.changed = self.changed, set()
        return c

    def _restore(self, data: bytes) -> None:
        self.doc.close()
        self.doc = fitz.open(stream=data, filetype="pdf")
        self.dirty = True
        self._touch_all()

    def undo(self) -> bool:
        data = self.history.undo(self.snapshot())
        if data is None:
            return False
        self._restore(data)
        return True

    def redo(self) -> bool:
        data = self.history.redo(self.snapshot())
        if data is None:
            return False
        self._restore(data)
        return True

    # ---- infos
    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def page_rect(self, pno: int) -> "fitz.Rect":
        return self.doc[pno].rect

    def render(self, pno: int, scale: float) -> "fitz.Pixmap":
        return self.doc[pno].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)

    def search(self, text: str) -> list[tuple[int, "fitz.Rect"]]:
        out = []
        for pno in range(self.page_count):
            out += [(pno, r) for r in self.doc[pno].search_for(text)]
        return out

    # ---- blocs de texte
    def text_blocks(self, pno: int) -> list[TextBlock]:
        if pno not in self._blocks:
            d = self.doc[pno].get_text("dict")
            blocks = [_build_block(b) for b in d["blocks"] if b.get("type") == 0]
            self._blocks[pno] = [b for b in blocks if b]
        return self._blocks[pno]

    def block_at(self, pno: int, pt) -> TextBlock | None:
        p = fitz.Point(pt)
        hits = [b for b in self.text_blocks(pno) if (b.rect + (-1, -1, 1, 1)).contains(p)]
        return min(hits, key=lambda b: b.rect.get_area()) if hits else None

    def _require_upright(self, pno: int) -> None:
        if self.doc[pno].rotation:
            raise EditError("Remettez d'abord la page à 0° (bouton Pivoter) pour y éditer du texte ou des images.")

    # ---- édition
    def _insert_text(self, page, rect, text, fontname, fontfile, size, color, lineheight) -> None:
        text = _sanitize(text, fontname, fontfile)
        rc = page.insert_textbox(fitz.Rect(rect) + (0, 0, 1, 1), text, fontsize=size, fontname=fontname,
                                 fontfile=fontfile, color=color, lineheight=lineheight)
        if rc < 0:
            raise EditError(OVERFLOW)

    def block_font(self, block: TextBlock) -> tuple[str, str | None]:
        return resolve_font(block.font, block.flags)

    def initial_rect(self, pno: int, block: TextBlock) -> "fitz.Rect":
        """Boîte de départ pour éditer un bloc : celle d'origine, agrandie juste assez
        pour que le texte actuel tienne avec la police de remplacement."""
        fontname, fontfile = self.block_font(block)
        page_r = self.doc[pno].rect
        r = fitz.Rect(block.rect)
        if not block.paragraph:  # étiquette / ligne isolée : on préfère élargir que passer à la ligne
            for _ in range(10):
                if text_fits(r, block.text, fontname, fontfile, block.size, block.lineheight) or r.x1 >= page_r.x1 - 4:
                    break
                r.x1 = min(page_r.x1 - 4, r.x1 + max(4.0, block.rect.width * 0.03))
        for _ in range(60):
            if text_fits(r, block.text, fontname, fontfile, block.size, block.lineheight) or r.y1 >= page_r.y1 - 2:
                break
            r.y1 = min(page_r.y1 - 2, r.y1 + block.size * 0.5)
        return r

    def replace_block(self, pno: int, block: TextBlock, new_text: str, rect=None, size: float | None = None) -> None:
        """Remplace le texte d'un bloc, dans la boîte `rect` (déplacée / redimensionnée par
        l'utilisateur, par défaut celle d'origine), en gardant police et couleur."""
        self._require_upright(pno)
        rect = fitz.Rect(rect) if rect is not None else fitz.Rect(block.rect)
        size = size or block.size
        if (new_text.strip() == block.text.strip() and abs(size - block.size) < 0.01
                and all(abs(a - b) < 0.5 for a, b in zip(rect, block.rect))):
            return
        page = self.doc[pno]
        fontname, fontfile = self.block_font(block)
        if new_text.strip() and not text_fits(rect, new_text, fontname, fontfile, size, block.lineheight):
            raise EditError(OVERFLOW)
        self._checkpoint()
        page.add_redact_annot(block.rect + (0.5, 0.5, -0.5, -0.5), fill=False, cross_out=False)
        page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                              graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0))
        if new_text.strip():
            self._insert_text(page, rect, new_text, fontname, fontfile, size, block.color, block.lineheight)
        self._touch(pno)

    def add_text(self, pno: int, rect, text: str, size: float = 12, color=(0, 0, 0),
                 family: str = "sans", bold: bool = False, italic: bool = False) -> None:
        """Ajoute du texte dans la boîte `rect` (coordonnées PDF)."""
        self._require_upright(pno)
        if not text.strip():
            return
        rect = fitz.Rect(rect)
        fontname = BASE14[(family, bold, italic)]
        if not text_fits(rect, text, fontname, None, size):
            raise EditError(OVERFLOW)
        self._checkpoint()
        self._insert_text(self.doc[pno], rect, text, fontname, None, size, color, None)
        self._touch(pno)

    def highlight(self, pno: int, rect, color=(1, 0.92, 0.2)) -> bool:
        page = self.doc[pno]
        r = fitz.Rect(rect) * page.derotation_matrix
        r.normalize()
        quads = [fitz.Rect(w[:4]).quad for w in page.get_text("words") if fitz.Rect(w[:4]).intersects(r)]
        if not quads:
            return False
        self._checkpoint()
        annot = page.add_highlight_annot(quads=quads)
        annot.set_colors(stroke=color)
        annot.update()
        self._touch(pno)
        return True

    def draw_rect(self, pno: int, rect, color=(0.85, 0.1, 0.1), width: float = 1.5) -> None:
        page = self.doc[pno]
        r = fitz.Rect(rect) * page.derotation_matrix
        r.normalize()
        self._checkpoint()
        page.draw_rect(r, color=color, width=width)
        self._touch(pno)

    def erase(self, pno: int, rect) -> None:
        """Gomme une zone : supprime le texte dessous et peint en blanc."""
        page = self.doc[pno]
        r = fitz.Rect(rect) * page.derotation_matrix
        r.normalize()
        self._checkpoint()
        page.add_redact_annot(r, fill=(1, 1, 1), cross_out=False)
        page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_PIXELS", 2))
        self._touch(pno)

    def add_image(self, pno: int, rect, image_path: str) -> None:
        self._require_upright(pno)
        r = fitz.Rect(rect)
        r.normalize()
        self._checkpoint()
        self.doc[pno].insert_image(r, filename=image_path, keep_proportion=True)
        self._touch(pno)

    # ---- pages
    def delete_pages(self, pnos: list[int]) -> None:
        if len(set(pnos)) >= self.page_count:
            raise EditError("Impossible de supprimer toutes les pages.")
        self._checkpoint()
        self.doc.delete_pages(sorted(set(pnos)))
        self._touch_all()

    def rotate_page(self, pno: int, delta: int = 90) -> None:
        self._checkpoint()
        page = self.doc[pno]
        page.set_rotation((page.rotation + delta) % 360)
        self._touch(pno)

    def duplicate_page(self, pno: int) -> None:
        self._checkpoint()
        self.doc.fullcopy_page(pno, pno + 1 if pno + 1 < self.page_count else -1)
        self._touch_all()

    def reorder(self, order: list[int]) -> None:
        if sorted(order) != list(range(self.page_count)):
            raise EditError("Ordre de pages invalide.")
        if order == list(range(self.page_count)):
            return
        self._checkpoint()
        self.doc.select(order)
        self._touch_all()

    def merge(self, other_path: str) -> int:
        other = fitz.open(other_path)
        n = other.page_count
        self._checkpoint()
        self.doc.insert_pdf(other)
        other.close()
        self._touch_all()
        return n

    def extract(self, pnos: list[int], out_path: str) -> None:
        tmp = fitz.open(stream=self.snapshot(), filetype="pdf")
        tmp.select(sorted(set(pnos)))
        tmp.save(out_path, garbage=3, deflate=True)
        tmp.close()
