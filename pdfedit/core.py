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
# Toutes les insertions passent par TextWriter avec une vraie police (Unicode complet) :
# apostrophes typographiques, guillemets, tirets, espaces insécables, œ, € … sont gérés.

BASE14 = {  # polices intégrées à PyMuPDF (dernier recours)
    ("sans", False, False): "helv", ("sans", True, False): "hebo",
    ("sans", False, True): "heit", ("sans", True, True): "hebi",
    ("serif", False, False): "tiro", ("serif", True, False): "tibo",
    ("serif", False, True): "tiit", ("serif", True, True): "tibi",
    ("mono", False, False): "cour", ("mono", True, False): "cobo",
    ("mono", False, True): "coit", ("mono", True, True): "cobi",
}

# famille normalisée -> fichiers (normal, gras, italique, gras-italique)
SYSTEM_FONTS = {
    "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "helvetica": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "cambria": ("cambria.ttc", "cambriab.ttf", "cambriai.ttf", "cambriaz.ttf"),
    "timesnewroman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "times": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    "couriernew": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "courier": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "segoeui": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    "tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
    "trebuchet": ("trebuc.ttf", "trebucbd.ttf", "trebucit.ttf", "trebucbi.ttf"),
    "garamond": ("GARA.TTF", "GARABD.TTF", "GARAIT.TTF", "GARABD.TTF"),
    "centurygothic": ("GOTHIC.TTF", "GOTHICB.TTF", "GOTHICI.TTF", "GOTHICBI.TTF"),
    "dejavusans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
}
DISPLAY = {"arial": "Arial", "helvetica": "Arial", "calibri": "Calibri", "cambria": "Cambria",
           "timesnewroman": "Times New Roman", "times": "Times New Roman", "verdana": "Verdana",
           "georgia": "Georgia", "couriernew": "Courier New", "courier": "Courier New",
           "segoeui": "Segoe UI", "tahoma": "Tahoma", "trebuchet": "Trebuchet MS",
           "garamond": "Garamond", "centurygothic": "Century Gothic", "dejavusans": "DejaVu Sans"}
GENERIC = {"sans": ("arial", "dejavusans"), "serif": ("timesnewroman",), "mono": ("couriernew",)}

# remplacements si la police n'a pas le caractère
SUBSTITUTES = {
    "\u202f": "\u00a0", "\u2009": " ", "\u2007": " ", "\u200b": "", "\u00ad": "",
    "\u2019": "'", "\u2018": "'", "\u201a": ",", "\u201c": '"', "\u201d": '"', "\u201e": '"',
    "\u00ab": '"', "\u00bb": '"', "\u2026": "...", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    "\u2022": "-", "\u0153": "oe", "\u0152": "OE", "\u20ac": "EUR", "\ufb00": "ff", "\ufb01": "fi",
    "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u00a0": " ",
}


def _font_dirs() -> list[str]:
    dirs = []
    if os.name == "nt":
        dirs.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(os.path.join(local, "Microsoft", "Windows", "Fonts"))
    dirs += ["/Library/Fonts", "/System/Library/Fonts/Supplemental",
             "/usr/share/fonts/truetype/msttcorefonts", "/usr/share/fonts/truetype/dejavu"]
    return [d for d in dirs if os.path.isdir(d)]


@functools.lru_cache(maxsize=256)
def _find_font_file(filename: str) -> str | None:
    for d in _font_dirs():
        for name in (filename, filename.lower(), filename.upper()):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def style_of(font_name: str, flags: int) -> tuple[str, bool, bool]:
    """Déduit (famille, gras, italique) d'une police PDF."""
    n = font_name.split("+")[-1].lower()
    bold = bool(flags & 16) or any(k in n for k in ("bold", "black", "heavy", "semibold", "demi"))
    italic = bool(flags & 2) or any(k in n for k in ("italic", "oblique"))
    if flags & 8 or any(k in n for k in ("courier", "mono", "consolas")):
        fam = "mono"
    elif flags & 4 or any(k in n for k in ("times", "serif", "georgia", "garamond", "cambria")):
        fam = "serif"
    else:
        fam = "sans"
    return fam, bold, italic


def _norm(name: str) -> str:
    return "".join(ch for ch in name.split("+")[-1].lower() if ch.isalnum())


@dataclass
class FontChoice:
    font: "fitz.Font"
    key: str               # identifiant unique (cache)
    label: str             # nom affiché à l'utilisateur
    file: str | None = None
    buffer: bytes | None = None
    original: bool = False  # police intégrée au PDF d'origine


@functools.lru_cache(maxsize=64)
def system_font(hint: str, family: str, bold: bool, italic: bool) -> FontChoice:
    """Police système la plus proche de `hint` (nom de police PDF), sinon générique."""
    idx = (1 if bold else 0) + (2 if italic else 0)
    norm = _norm(hint)
    keys = [k for k in SYSTEM_FONTS if norm.startswith(k)] + list(GENERIC.get(family, ("arial",)))
    for k in keys:
        path = _find_font_file(SYSTEM_FONTS[k][idx])
        if path:
            try:
                label = DISPLAY.get(k, k) + (" gras" if bold else "") + (" italique" if italic else "")
                return FontChoice(fitz.Font(fontfile=path), path, label, file=path)
            except Exception:
                continue
    name = BASE14[(family, bold, italic)]
    return FontChoice(fitz.Font(name), name, {"sans": "Helvetica", "serif": "Times", "mono": "Courier"}[family])


def has_glyphs(font: "fitz.Font", text: str) -> bool:
    return all(c in "\n\t" or font.has_glyph(ord(c)) for c in text)


def sanitize(text: str, font: "fitz.Font") -> str:
    """Remplace les caractères absents de la police (équivalent proche, sinon « ? »)."""
    out = []
    for c in text:
        if c in "\n\t" or font.has_glyph(ord(c)):
            out.append(c)
            continue
        sub = SUBSTITUTES.get(c)
        if sub == "\u00a0" and not font.has_glyph(0xA0):
            sub = " "
        out.append(sub if sub is not None else "?")
    return "".join(out)


OVERFLOW = "Le texte dépasse de la boîte : agrandissez-la (poignées) ou réduisez la taille."


def text_fits(rect, text: str, font: "fitz.Font", size: float, lineheight: float | None = None,
              nowrap: bool = False) -> bool:
    """Vrai si `text` tient dans `rect`. nowrap : chaque ligne doit tenir sans retour à la ligne."""
    r = fitz.Rect(rect) + (0, 0, 1, 1)
    if r.is_empty or r.width < 2:
        return False
    if not text.strip():
        return True
    text = sanitize(text, font)
    if nowrap and any(font.text_length(line, fontsize=size) > r.width for line in text.split("\n")):
        return False
    try:
        tw = fitz.TextWriter(fitz.Rect(0, 0, r.x1 + 10, r.y1 + 10))
        rest = tw.fill_textbox(r, text, font=font, fontsize=size, lineheight=lineheight)
        return not rest
    except Exception:
        return False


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
    _embedded: dict = field(default_factory=dict)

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
        self._embedded.clear()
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
            flags = getattr(fitz, "TEXTFLAGS_DICT", 0) & ~getattr(fitz, "TEXT_PRESERVE_LIGATURES", 0)
            d = self.doc[pno].get_text("dict", flags=flags)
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

    # ---- polices
    def embedded_font(self, pno: int, font_name: str) -> FontChoice | None:
        """Police intégrée au PDF (souvent un sous-ensemble : seuls les caractères utilisés)."""
        key = (pno, font_name)
        if key not in self._embedded:
            choice = None
            target = font_name.split("+")[-1]
            try:
                for f in self.doc[pno].get_fonts():
                    xref, ext, basefont = f[0], f[1], f[3]
                    if ext == "n/a" or basefont.split("+")[-1] != target:
                        continue
                    buf = self.doc.extract_font(xref)[3]
                    if buf:
                        choice = FontChoice(fitz.Font(fontbuffer=buf), f"emb:{xref}:{len(buf)}",
                                            f"{target} (d'origine)", buffer=buf, original=True)
                        break
            except Exception:
                choice = None
            self._embedded[key] = choice
        return self._embedded[key]

    def font_for(self, pno: int, block: TextBlock | None, family: str, bold: bool, italic: bool,
                 text: str) -> FontChoice:
        """Police d'origine si elle contient tous les caractères du texte et que le style
        n'a pas changé ; sinon police système équivalente (Calibri, Arial, Times…)."""
        hint = ""
        if block is not None:
            hint = block.font
            if style_of(block.font, block.flags)[1:] == (bold, italic):
                emb = self.embedded_font(pno, block.font)
                if emb and emb.font.has_glyph(32) and has_glyphs(emb.font, text):
                    return emb
        return system_font(hint, family, bold, italic)

    # ---- édition
    def _write(self, page, rect, text: str, choice: FontChoice, size: float, color, lineheight) -> None:
        tw = fitz.TextWriter(page.rect)
        tw.fill_textbox(fitz.Rect(rect) + (0, 0, 1, 1), sanitize(text, choice.font), font=choice.font,
                        fontsize=size, lineheight=lineheight)
        tw.write_text(page, color=color)

    def initial_rect(self, pno: int, block: TextBlock) -> "fitz.Rect":
        """Boîte de départ pour éditer un bloc : celle d'origine, élargie pour que chaque
        ligne tienne sur une ligne, et allongée juste assez pour tout le texte."""
        fam, bold, italic = style_of(block.font, block.flags)
        font = self.font_for(pno, block, fam, bold, italic, block.text).font
        page_r = self.doc[pno].rect
        r = fitz.Rect(block.rect)
        if not block.paragraph:
            need = max(font.text_length(sanitize(l, font), fontsize=block.size) for l in block.text.split("\n"))
            r.x1 = max(r.x1, min(page_r.x1 - 2, r.x0 + need + 2))
        for _ in range(80):
            if text_fits(r, block.text, font, block.size, block.lineheight, not block.paragraph) \
                    or r.y1 >= page_r.y1 - 2:
                break
            r.y1 = min(page_r.y1 - 2, r.y1 + block.size * 0.5)
        return r

    def replace_block(self, pno: int, block: TextBlock, new_text: str, rect=None, size: float | None = None,
                      color=None, bold: bool | None = None, italic: bool | None = None) -> None:
        """Remplace le texte d'un bloc dans la boîte `rect` (déplacée / redimensionnée par
        l'utilisateur), avec taille, couleur, gras et italique éventuellement modifiés."""
        self._require_upright(pno)
        fam, b0, i0 = style_of(block.font, block.flags)
        rect = fitz.Rect(rect) if rect is not None else fitz.Rect(block.rect)
        size = size or block.size
        color = tuple(color) if color is not None else block.color
        bold = b0 if bold is None else bold
        italic = i0 if italic is None else italic
        unchanged = (new_text.strip() == block.text.strip() and abs(size - block.size) < 0.01
                     and (bold, italic) == (b0, i0)
                     and all(abs(a - b) < 0.004 for a, b in zip(color, block.color))
                     and all(abs(a - b) < 0.5 for a, b in zip(rect, block.rect)))
        if unchanged:
            return
        choice = self.font_for(pno, block, fam, bold, italic, new_text)
        if new_text.strip() and not text_fits(rect, new_text, choice.font, size, block.lineheight,
                                              not block.paragraph):
            raise EditError(OVERFLOW)
        page = self.doc[pno]
        self._checkpoint()
        page.add_redact_annot(block.rect + (0.5, 0.5, -0.5, -0.5), fill=False, cross_out=False)
        page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                              graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0))
        if new_text.strip():
            self._write(page, rect, new_text, choice, size, color, block.lineheight)
        self._touch(pno)

    def add_text(self, pno: int, rect, text: str, size: float = 12, color=(0, 0, 0),
                 family: str = "sans", bold: bool = False, italic: bool = False) -> None:
        """Ajoute du texte dans la boîte `rect` (coordonnées PDF), retour à la ligne automatique."""
        self._require_upright(pno)
        if not text.strip():
            return
        rect = fitz.Rect(rect)
        choice = self.font_for(pno, None, family, bold, italic, text)
        if not text_fits(rect, text, choice.font, size):
            raise EditError(OVERFLOW)
        self._checkpoint()
        self._write(self.doc[pno], rect, text, choice, size, color, None)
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
