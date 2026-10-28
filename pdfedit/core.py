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


# --------------------------------------------------------------------------- données

@dataclass(frozen=True)
class CStyle:
    """Style d'un caractère. `font` = nom de la police PDF d'origine ("" pour du texte ajouté)."""
    font: str = ""
    flags: int = 0
    size: float = 12.0
    color: tuple = (0.0, 0.0, 0.0)
    bold: bool = False
    italic: bool = False
    family: str = "sans"

    @property
    def original(self) -> bool:
        """Vrai si on peut réutiliser la police d'origine (style gras / italique inchangé)."""
        return bool(self.font) and style_of(self.font, self.flags)[1:] == (self.bold, self.italic)


@dataclass
class Char:
    c: str
    x: float          # origine (ligne de base)
    y: float
    bbox: "fitz.Rect"
    sid: int          # index du style dans TextBlock.styles

    @property
    def adv(self) -> float:
        return self.bbox.x1 - self.x


@dataclass
class TextBlock:
    rect: "fitz.Rect"
    lines: list        # list[list[Char]]
    styles: list       # list[CStyle]
    pitch: float       # interligne (pt)
    horizontal: bool = True

    @property
    def text(self) -> str:
        return "\n".join("".join(ch.c for ch in line) for line in self.lines)

    @property
    def main_style(self) -> CStyle:
        counts: dict = {}
        for line in self.lines:
            for ch in line:
                counts[ch.sid] = counts.get(ch.sid, 0) + 1
        return self.styles[max(counts, key=counts.get)] if counts else CStyle()

    @property
    def size(self) -> float:
        return self.main_style.size


# extraction : ligatures développées (ﬁ -> f + i) pour pouvoir éditer chaque lettre
_EXTRACT_FLAGS = getattr(fitz, "TEXTFLAGS_RAWDICT", getattr(fitz, "TEXTFLAGS_DICT", 0)) \
    & ~getattr(fitz, "TEXT_PRESERVE_LIGATURES", 0)


def _color_tuple(c: int) -> tuple:
    return (((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255)


def _build_block(b: dict) -> TextBlock | None:
    styles: list = []
    index: dict = {}
    lines = []
    horizontal = True
    for l in b.get("lines", []):
        d = l.get("dir", (1, 0))
        if abs(d[1]) > 1e-3 or d[0] <= 0:
            horizontal = False
        chars = []
        for sp in l["spans"]:
            fam, bold, italic = style_of(sp["font"], sp["flags"])
            st = CStyle(sp["font"], sp["flags"], round(sp["size"], 2), _color_tuple(sp["color"]), bold, italic, fam)
            if st not in index:
                index[st] = len(styles)
                styles.append(st)
            for ch in sp.get("chars", []):
                chars.append(Char(ch["c"], ch["origin"][0], ch["origin"][1], fitz.Rect(ch["bbox"]), index[st]))
        if any(ch.c.strip() for ch in chars):
            lines.append(chars)
    if not lines:
        return None
    ys = [line[0].y for line in lines]
    pitches = [b2 - a for a, b2 in zip(ys, ys[1:]) if b2 - a > 1]
    size = max((st.size for st in styles), default=12.0)
    pitch = statistics.median(pitches) if pitches else size * 1.2
    return TextBlock(fitz.Rect(b["bbox"]), lines, styles, pitch, horizontal)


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
            d = self.doc[pno].get_text("rawdict", flags=_EXTRACT_FLAGS)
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

    def display_font(self, pno: int, st: CStyle) -> FontChoice:
        """Police à afficher pour un style (d'origine si possible)."""
        if st.original:
            emb = self.embedded_font(pno, st.font)
            if emb:
                return emb
        return system_font(st.font, st.family, st.bold, st.italic)

    def char_font(self, pno: int, st: CStyle, c: str) -> FontChoice:
        """Police pour écrire le caractère c : d'origine si elle le contient, sinon équivalente."""
        if st.original:
            emb = self.embedded_font(pno, st.font)
            if emb and emb.font.has_glyph(ord(c)):
                return emb
        return system_font(st.font, st.family, st.bold, st.italic)

    def _glyph(self, pno: int, st: CStyle, c: str) -> tuple[FontChoice, str, float]:
        """(police, texte réellement écrit, largeur) pour un caractère."""
        fc = self.char_font(pno, st, c)
        t = sanitize(c, fc.font)
        return fc, t, fc.font.text_length(t, fontsize=st.size) if t else 0.0

    def _width(self, pno: int, styles: list, chars) -> float:
        return sum(self._glyph(pno, styles[sid], c)[2] for c, sid in chars)

    def _write_chars(self, page, pno: int, styles: list, placed, flows) -> None:
        """placed : [(x, y, c, sid)] à position fixe ; flows : [(x, y, [(c, sid)])] écrits à la suite."""
        writers: dict = {}

        def put(x, y, c, sid):
            st = styles[sid]
            fc, t, w = self._glyph(pno, st, c)
            if t.strip():
                tw = writers.setdefault(st.color, fitz.TextWriter(page.rect))
                tw.append((x, y), t, font=fc.font, fontsize=st.size)
            return x + w

        for x, y, c, sid in placed:
            put(x, y, c, sid)
        for x, y, chars in flows:
            for c, sid in chars:
                x = put(x, y, c, sid)
        for color, tw in writers.items():
            tw.write_text(page, color=color)

    @staticmethod
    def _redact_rect(ch: Char, full: bool = False) -> "fitz.Rect":
        b = ch.bbox
        if full:
            return fitz.Rect(b)
        h = max(1.0, b.height)
        w = b.width
        # bande verticale autour de la ligne de base, rognée sur les côtés : n'attrape pas les voisins
        return fitz.Rect(b.x0 + 0.15 * w, max(b.y0, ch.y - 0.75 * h), b.x1 - 0.15 * w, min(b.y1, ch.y + 0.2 * h))

    def _page_chars(self, pno: int) -> dict:
        found: dict = {}
        d = self.doc[pno].get_text("rawdict", flags=_EXTRACT_FLAGS)
        for b in d["blocks"]:
            for l in b.get("lines", []):
                for sp in l["spans"]:
                    for ch in sp.get("chars", []):
                        k = (ch["c"], round(ch["origin"][0]), round(ch["origin"][1]))
                        found[k] = found.get(k, 0) + 1
        return found

    @staticmethod
    def _present(found: dict, ch: Char) -> bool:
        return any(found.get((ch.c, round(ch.x) + dx, round(ch.y) + dy), 0)
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1))

    # ---- édition
    def apply_block_edit(self, pno: int, block: TextBlock, new_lines: list, styles: list,
                         offset=(0.0, 0.0)) -> bool:
        """Applique l'édition d'un bloc en ne touchant QUE les caractères modifiés.

        new_lines : lignes de l'éditeur, chacune [(caractère, id de style)] ; les ids < len(block.styles)
        sont ceux d'origine. Pour chaque ligne, le début et la fin communs sont laissés intacts ; seul
        le milieu modifié est effacé puis réécrit (la fin de ligne est décalée si la largeur change).
        offset : déplacement du bloc entier (tout est alors réécrit, positions relatives conservées).
        Renvoie False si rien n'a changé."""
        self._require_upright(pno)
        if not block.horizontal:
            raise EditError("Ce bloc contient du texte orienté (vertical ou incliné) : édition non prise en charge.")
        dx, dy = offset
        moved = abs(dx) > 0.01 or abs(dy) > 0.01
        old = [[(ch.c, ch.sid) for ch in line] for line in block.lines]
        if not moved and [list(l) for l in new_lines] == old:
            return False

        redact, keep, placed, flows = [], [], [], []
        last_y = block.lines[-1][0].y
        left = block.lines[0][0].x
        for i in range(max(len(block.lines), len(new_lines))):
            O = block.lines[i] if i < len(block.lines) else []
            N = list(new_lines[i]) if i < len(new_lines) else []
            k = 0
            while k < min(len(O), len(N)) and (O[k].c, O[k].sid) == N[k]:
                k += 1
            m = 0
            while m < min(len(O), len(N)) - k and (O[-1 - m].c, O[-1 - m].sid) == N[-1 - m]:
                m += 1
            P, X, T = O[:k], O[k:len(O) - m], O[len(O) - m:]
            ins = N[k:len(N) - m]
            if not moved and not X and not ins:
                continue
            if k < len(O):
                sx, sy = O[k].x, O[k].y
            elif k > 0:
                sx, sy = O[k - 1].x + O[k - 1].adv, O[k - 1].y
            elif O:
                sx, sy = O[0].x, O[0].y
            else:  # nouvelle ligne sous le bloc
                sx, sy = left, last_y + block.pitch * (i - len(block.lines) + 1)
            delta = (sx + self._width(pno, styles, ins)) - T[0].x if T else 0.0
            shift_tail = bool(T) and (moved or abs(delta) > 0.05)
            redact += X + (T if shift_tail else []) + (P if moved else [])
            keep += ([] if moved else P) + ([] if shift_tail else T)
            if moved:
                placed += [(ch.x + dx, ch.y + dy, ch.c, ch.sid) for ch in P]
            if ins:
                flows.append((sx + dx, sy + dy, ins))
            if shift_tail:
                placed += [(ch.x + delta + dx, ch.y + dy, ch.c, ch.sid) for ch in T]
        if not (redact or placed or flows):
            return False

        page = self.doc[pno]
        self._checkpoint()
        ink = [ch for ch in redact if ch.c.strip()]
        for full in (False, True):  # 2e passe (zone complète) seulement pour ce qui a résisté
            if not ink:
                break
            for ch in ink:
                page.add_redact_annot(self._redact_rect(ch, full), fill=False, cross_out=False)
            page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                                  graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0))
            found = self._page_chars(pno)
            ink = [ch for ch in ink if self._present(found, ch)]
        found = self._page_chars(pno)
        for ch in keep:  # un voisin emporté par l'effacement est réécrit à l'identique
            if ch.c.strip() and not self._present(found, ch):
                placed.append((ch.x, ch.y, ch.c, ch.sid))
        self._write_chars(page, pno, styles, placed, flows)
        self._touch(pno)
        return True

    def layout_box(self, pno: int, paras: list, styles: list, rect):
        """Met en page du texte riche dans une boîte (retour à la ligne aux espaces).
        Renvoie ([(x, y, c, sid)], hauteur utilisée)."""
        rect = fitz.Rect(rect)
        out, top, last_size = [], rect.y0, 12.0

        def words(para):
            ws, w = [], []
            for c, sid in para:
                w.append((c, sid))
                if c == " ":
                    ws.append(w)
                    w = []
            if w:
                ws.append(w)
            return ws

        for para in paras:
            lines, cur, curw = [], [], 0.0
            for w in words(para):
                ww = self._width(pno, styles, w)
                core_w = self._width(pno, styles, [x for x in w if x[0] != " "])
                if cur and curw + core_w > rect.width:
                    lines.append(cur)
                    cur, curw = [], 0.0
                if ww <= rect.width or not w:
                    cur += w
                    curw += ww
                    continue
                for c, sid in w:  # mot plus large que la boîte : coupé
                    cw = self._width(pno, styles, [(c, sid)])
                    if cur and curw + cw > rect.width:
                        lines.append(cur)
                        cur, curw = [], 0.0
                    cur.append((c, sid))
                    curw += cw
            lines.append(cur)
            for line in lines:
                sizes = [styles[sid].size for _, sid in line] or [last_size]
                last_size = sizes[-1]
                asc = max([self._glyph(pno, styles[sid], c)[0].font.ascender * styles[sid].size
                           for c, sid in line] or [0.9 * last_size])
                base = top + asc
                x = rect.x0
                for c, sid in line:
                    out.append((x, base, c, sid))
                    x += self._width(pno, styles, [(c, sid)])
                top += 1.2 * max(sizes)
        return out, top - rect.y0

    def box_fits(self, pno: int, paras: list, styles: list, rect) -> bool:
        if not any(c.strip() for para in paras for c, _ in para):
            return True
        return self.layout_box(pno, paras, styles, rect)[1] <= fitz.Rect(rect).height + 1

    def add_rich_text(self, pno: int, rect, paras: list, styles: list) -> None:
        """Ajoute du texte riche (style par caractère) dans la boîte `rect`."""
        self._require_upright(pno)
        if not any(c.strip() for para in paras for c, _ in para):
            return
        placed, h = self.layout_box(pno, paras, styles, rect)
        if h > fitz.Rect(rect).height + 1:
            raise EditError(OVERFLOW)
        self._checkpoint()
        self._write_chars(self.doc[pno], pno, styles, placed, [])
        self._touch(pno)

    # ---- raccourcis (texte brut)
    def add_text(self, pno: int, rect, text: str, size: float = 12, color=(0, 0, 0),
                 family: str = "sans", bold: bool = False, italic: bool = False) -> None:
        st = [CStyle("", 0, size, tuple(color), bold, italic, family)]
        self.add_rich_text(pno, rect, [[(c, 0) for c in line] for line in text.split("\n")], st)

    def replace_text(self, pno: int, block: TextBlock, new_text: str, offset=(0.0, 0.0)) -> bool:
        """Remplace le texte d'un bloc ; chaque caractère garde le style de celui qu'il remplace."""
        lines = []
        for i, line in enumerate(new_text.split("\n")):
            o = block.lines[min(i, len(block.lines) - 1)]
            lines.append([(c, o[min(j, len(o) - 1)].sid) for j, c in enumerate(line)])
        return self.apply_block_edit(pno, block, lines, list(block.styles), offset)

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
