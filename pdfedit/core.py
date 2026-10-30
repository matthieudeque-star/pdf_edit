"""Cœur d'édition PDF, sans dépendance à Qt (donc testable seul).

Principe : le PDF est ouvert depuis la mémoire (pas verrouillé sur disque), chaque
modification prend d'abord un instantané pour l'annuler/rétablir.

Édition de texte « façon Word » : le texte est regroupé par position sur la page (lignes,
blocs, paragraphes). Quand on modifie un paragraphe, seuls les caractères qui changent sont
effacés puis réécrits ; si une ligne devient trop longue, les mots glissent sur les lignes
suivantes de CE paragraphe uniquement. Le reste de la page ne bouge pas.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import statistics
import unicodedata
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

# clé -> (nom affiché, fichiers (normal, gras, italique, gras-italique))
SYSTEM_FONTS = {
    "arial": ("Arial", ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf")),
    "arialnarrow": ("Arial Narrow", ("ARIALN.TTF", "ARIALNB.TTF", "ARIALNI.TTF", "ARIALNBI.TTF")),
    "bookantiqua": ("Book Antiqua", ("BKANT.TTF", "ANTQUAB.TTF", "ANTQUAI.TTF", "ANTQUABI.TTF")),
    "calibri": ("Calibri", ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf")),
    "cambria": ("Cambria", ("cambria.ttc", "cambriab.ttf", "cambriai.ttf", "cambriaz.ttf")),
    "candara": ("Candara", ("Candara.ttf", "Candarab.ttf", "Candarai.ttf", "Candaraz.ttf")),
    "centurygothic": ("Century Gothic", ("GOTHIC.TTF", "GOTHICB.TTF", "GOTHICI.TTF", "GOTHICBI.TTF")),
    "comicsansms": ("Comic Sans MS", ("comic.ttf", "comicbd.ttf", "comici.ttf", "comicz.ttf")),
    "consolas": ("Consolas", ("consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf")),
    "constantia": ("Constantia", ("constan.ttf", "constanb.ttf", "constani.ttf", "constanz.ttf")),
    "corbel": ("Corbel", ("corbel.ttf", "corbelb.ttf", "corbeli.ttf", "corbelz.ttf")),
    "couriernew": ("Courier New", ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf")),
    "garamond": ("Garamond", ("GARA.TTF", "GARABD.TTF", "GARAIT.TTF", "GARABD.TTF")),
    "georgia": ("Georgia", ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf")),
    "segoeui": ("Segoe UI", ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf")),
    "tahoma": ("Tahoma", ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf")),
    "timesnewroman": ("Times New Roman", ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf")),
    "trebuchetms": ("Trebuchet MS", ("trebuc.ttf", "trebucbd.ttf", "trebucit.ttf", "trebucbi.ttf")),
    "verdana": ("Verdana", ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf")),
    "liberationsans": ("Liberation Sans", ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf",
                                           "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf")),
    "liberationserif": ("Liberation Serif", ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf",
                                             "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf")),
    "liberationmono": ("Liberation Mono", ("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf",
                                           "LiberationMono-Italic.ttf", "LiberationMono-BoldItalic.ttf")),
    "dejavusans": ("DejaVu Sans", ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf",
                                   "DejaVuSans-BoldOblique.ttf")),
    "dejavuserif": ("DejaVu Serif", ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf", "DejaVuSerif-Italic.ttf",
                                     "DejaVuSerif-BoldItalic.ttf")),
}
ALIASES = {"helvetica": "arial", "times": "timesnewroman", "courier": "couriernew",
           "nimbussans": "arial", "nimbusroman": "timesnewroman", "nimbusmono": "couriernew",
           "liberationsansnarrow": "arialnarrow", "carlito": "calibri", "caladea": "cambria",
           "trebuchet": "trebuchetms", "segoe": "segoeui", "comicsans": "comicsansms"}
GENERIC = {"sans": ("arial", "liberationsans", "dejavusans"),
           "serif": ("timesnewroman", "liberationserif", "dejavuserif"),
           "mono": ("couriernew", "liberationmono")}

# remplacements si la police n'a pas le caractère
SUBSTITUTES = {
    "\u202f": "\u00a0", "\u2009": " ", "\u2007": " ", "\u200b": "", "\u00ad": "",
    "\u2019": "'", "\u2018": "'", "\u201a": ",", "\u201c": '"', "\u201d": '"', "\u201e": '"',
    "\u00ab": '"', "\u00bb": '"', "\u2026": "...", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    "\u2022": "-", "\u0153": "oe", "\u0152": "OE", "\u20ac": "EUR", "\ufb00": "ff", "\ufb01": "fi",
    "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u00a0": " ",
}
BULLETS = "•▪◦●○■□➢►"  # (un tiret en début de ligne peut venir du retour à la ligne)


def _font_dirs() -> list[str]:
    dirs = []
    if os.name == "nt":
        dirs.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(os.path.join(local, "Microsoft", "Windows", "Fonts"))
    dirs += ["/Library/Fonts", "/System/Library/Fonts/Supplemental",
             "/usr/share/fonts/truetype/msttcorefonts", "/usr/share/fonts/truetype/liberation",
             "/usr/share/fonts/truetype/liberation2", "/usr/share/fonts/truetype/dejavu"]
    return [d for d in dirs if os.path.isdir(d)]


@functools.lru_cache(maxsize=512)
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
    elif "sans" in n or any(k in n for k in ("arial", "helvetica", "calibri", "verdana", "segoe", "tahoma")):
        fam = "sans"
    elif flags & 4 or any(k in n for k in ("times", "serif", "georgia", "garamond", "cambria")):
        fam = "serif"
    else:
        fam = "sans"
    return fam, bold, italic


def _norm(name: str) -> str:
    return "".join(ch for ch in name.split("+")[-1].lower() if ch.isalnum())


def match_face(font_name: str) -> str:
    """Clé SYSTEM_FONTS correspondant à un nom de police PDF ("" si inconnue)."""
    n = _norm(font_name)
    for alias, key in ALIASES.items():
        if n.startswith(alias) and not any(n.startswith(k) for k in SYSTEM_FONTS if len(k) > len(alias)):
            return key
    for key in sorted(SYSTEM_FONTS, key=len, reverse=True):
        if n.startswith(key):
            return key
    return ""


@functools.lru_cache(maxsize=1)
def available_faces() -> list[tuple[str, str]]:
    """Polices installées utilisables : [(clé, nom affiché)], triées par nom."""
    out, seen = [], set()
    for key, (label, files) in SYSTEM_FONTS.items():
        if label not in seen and _find_font_file(files[0]):
            out.append((key, label))
            seen.add(label)
    return sorted(out, key=lambda kv: kv[1].lower())


@dataclass
class FontChoice:
    font: "fitz.Font"
    key: str               # identifiant unique (cache)
    label: str             # nom affiché à l'utilisateur
    file: str | None = None
    buffer: bytes | None = None
    original: bool = False  # police intégrée au PDF d'origine
    face: str = ""


@functools.lru_cache(maxsize=128)
def system_font(hint: str, family: str, bold: bool, italic: bool, face: str = "") -> FontChoice:
    """Police système : `face` si donnée, sinon la plus proche de `hint` (nom PDF), sinon générique."""
    idx = (1 if bold else 0) + (2 if italic else 0)
    keys = [k for k in (face, match_face(hint)) if k] + list(GENERIC.get(family, GENERIC["sans"]))
    for k in keys:
        label, files = SYSTEM_FONTS[k]
        path = _find_font_file(files[idx]) or (idx and _find_font_file(files[0]))
        if path:
            try:
                return FontChoice(fitz.Font(fontfile=path), path, label, file=path, face=k)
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
    """Style d'un caractère. `font` = nom de la police PDF d'origine ("" pour du texte ajouté),
    `face` = police système choisie par l'utilisateur (prioritaire)."""
    font: str = ""
    flags: int = 0
    size: float = 12.0
    color: tuple = (0.0, 0.0, 0.0)
    bold: bool = False
    italic: bool = False
    family: str = "sans"
    face: str = ""
    underline: bool = False
    highlight: tuple | None = None

    @property
    def original(self) -> bool:
        """Vrai si on peut réutiliser la police d'origine (police et gras / italique inchangés)."""
        return bool(self.font) and not self.face and style_of(self.font, self.flags)[1:] == (self.bold, self.italic)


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
class Unit:
    """Paragraphe (ou ligne « rigide » : tableau, colonnes) à l'intérieur d'un bloc."""
    lines: list        # indices dans TextBlock.lines
    rigid: bool
    x_first: float     # début de la 1re ligne (retrait)
    x_rest: float      # début des lignes suivantes
    right: float       # marge droite pour le retour à la ligne
    pitch: float       # interligne


@dataclass
class TextBlock:
    rect: "fitz.Rect"
    lines: list        # list[list[Char]] (triés par x)
    styles: list       # list[CStyle] (partagée par tous les blocs de la page)
    pitch: float       # interligne (pt)
    horizontal: bool = True
    units: list = field(default_factory=list)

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


def _canon(c: str) -> str:
    """Caractère relu -> forme canonique (Windows relit « ; » en U+037E et l'espace en insécable
    quand plusieurs caractères partagent le même dessin dans la police)."""
    if c in "\u00a0\u202f\u2007":
        return " "
    return unicodedata.normalize("NFC", c) if len(c) == 1 else c


def _color_tuple(c: int) -> tuple:
    return (((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255)


def _rstrip(line: list) -> list:
    n = len(line)
    while n and not line[n - 1].c.strip():
        n -= 1
    return line[:n]


def _page_decorations(page) -> tuple[list, list]:
    """Traits fins (soulignés) et rectangles de couleur (surlignage) dessinés sur la page."""
    unders, fills = [], []
    try:
        if len(page.read_contents()) > 3_000_000:  # plans très lourds : on ne cherche pas
            return unders, fills
        for p in page.get_drawings():
            r = fitz.Rect(p.get("rect"))
            if r.width < 2:
                continue
            fill, stroke = p.get("fill"), p.get("color")
            if r.height <= 1.8 and (fill or stroke):
                unders.append(r)
            elif fill and 3 < r.height < 60 and not all(v > 0.97 for v in fill[:3]):
                fills.append((r, tuple(fill[:3])))
    except Exception:
        pass
    return unders, fills


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def build_blocks(page) -> list[TextBlock]:
    """Regroupe le texte de la page en blocs par POSITION (et non par ordre dans le fichier),
    pour qu'un paragraphe déjà modifié reste un seul bloc."""
    d = page.get_text("rawdict", flags=_EXTRACT_FLAGS)
    unders, fills = _page_decorations(page)
    styles: list = []
    sindex: dict = {}
    frags = []  # (raw block idx, horizontal, [Char])
    for bi, b in enumerate(d["blocks"]):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            dx, dy = l.get("dir", (1, 0))
            horizontal = abs(dy) < 1e-3 and dx > 0
            chars = []
            for sp in l["spans"]:
                fam, bold, italic = style_of(sp["font"], sp["flags"])
                base = CStyle(sp["font"], sp["flags"], round(sp["size"], 2), _color_tuple(sp["color"]),
                              bold, italic, fam)
                for ch in sp.get("chars", []):
                    bb = fitz.Rect(ch["bbox"])
                    ox, oy = ch["origin"]
                    st = base
                    if (unders or fills) and ch["c"].strip():
                        cx = (bb.x0 + bb.x1) / 2
                        ul = any(u.x0 <= cx <= u.x1 and oy - 1 <= u.y0 <= oy + 0.35 * base.size for u in unders)
                        hl = next((c for r, c in fills if r.x0 <= cx <= r.x1 and r.y0 <= (bb.y0 + bb.y1) / 2 <= r.y1
                                   and r.height <= 2.5 * base.size), None)
                        if ul or hl:
                            st = dataclasses.replace(base, underline=ul, highlight=hl)
                    if st not in sindex:
                        sindex[st] = len(styles)
                        styles.append(st)
                    chars.append(Char(_canon(ch["c"]), ox, oy, bb, sindex[st]))
            if any(c.c.strip() for c in chars):
                frags.append((bi, horizontal, chars))
    if not frags:
        return []

    def fsize(chars):
        return max(styles[c.sid].size for c in chars if c.c.strip())

    info = []
    for bi, hz, chars in frags:
        ink = [c for c in chars if c.c.strip()]
        info.append({"y": statistics.median(c.y for c in ink), "x0": min(c.bbox.x0 for c in ink),
                     "x1": max(c.bbox.x1 for c in ink), "size": fsize(chars)})

    # Regroupement purement géométrique : l'ordre et le découpage internes du fichier changent
    # après chaque modification et ne sont pas fiables.
    uf = _UF(len(frags))
    for i, (_, hz, _) in enumerate(frags):
        if not hz:  # texte orienté : on garde le regroupement du lecteur
            for j in range(i):
                if not frags[j][1] and frags[j][0] == frags[i][0]:
                    uf.union(i, j)
                    break
    # même ligne de base et proches horizontalement -> même bloc (texte réécrit après coup)
    order = sorted(range(len(frags)), key=lambda i: (info[i]["y"], info[i]["x0"]))
    for a_pos, a in enumerate(order):
        if not frags[a][1]:
            continue
        for b in order[a_pos + 1:]:
            if info[b]["y"] - info[a]["y"] > 0.3 * info[a]["size"]:
                break
            if not frags[b][1] or abs(info[b]["y"] - info[a]["y"]) > 0.3 * min(info[a]["size"], info[b]["size"]):
                continue
            s = max(info[a]["size"], info[b]["size"])
            gap = max(info[a]["x0"], info[b]["x0"]) - min(info[a]["x1"], info[b]["x1"])
            if gap < 1.2 * s:
                uf.union(a, b)
    # lignes qui se suivent (même colonne, même taille, interligne normal) -> même bloc
    groups: dict = {}
    for i in range(len(frags)):
        groups.setdefault(uf.find(i), []).append(i)
    gl = []
    for root, idxs in groups.items():
        if not all(frags[i][1] for i in idxs):
            continue
        ys = sorted({round(info[i]["y"], 1) for i in idxs})
        pitches = [b - a for a, b in zip(ys, ys[1:]) if b - a > 1]
        top = min(idxs, key=lambda i: info[i]["y"])
        bot = max(idxs, key=lambda i: info[i]["y"])
        gl.append({"root": root, "top": top, "bot": bot,
                   "x0": min(info[i]["x0"] for i in idxs), "x1": max(info[i]["x1"] for i in idxs),
                   "pitch": statistics.median(pitches) if pitches else None})
    if len(gl) < 1500:
        gl.sort(key=lambda g: info[g["top"]]["y"])
        gpitch: dict = {}  # interligne du groupe déjà reconstitué (racine -> pitch)
        for i, A in enumerate(gl):
            sa = info[A["bot"]]["size"]
            pa = gpitch.get(uf.find(A["root"]), A["pitch"])
            # ligne suivante à l'interligne exact du paragraphe (c'est ainsi que l'appli écrit)
            lo, hi = ((0.92 * pa, 1.08 * pa) if pa else (0.95 * sa, 1.6 * sa))
            for B in gl[i + 1:]:
                dy = info[B["top"]]["y"] - info[A["bot"]]["y"]
                if dy > hi:
                    if dy > 6 * hi:
                        break
                    continue
                sb = info[B["top"]]["size"]
                if lo <= dy and 0.85 <= sb / sa <= 1.18 and abs(B["x0"] - A["x0"]) < 2 * sa \
                        and B["x0"] < A["x1"]:
                    uf.union(A["root"], B["root"])
                    gpitch[uf.find(A["root"])] = pa or dy
                    break

    final: dict = {}
    for i in range(len(frags)):
        final.setdefault(uf.find(i), []).append(i)
    blocks = []
    for idxs in final.values():
        horizontal = all(frags[i][1] for i in idxs)
        idxs.sort(key=lambda i: (info[i]["y"], info[i]["x0"]))
        lines: list = []
        line_y: list = []
        for i in idxs:
            if horizontal and lines and abs(info[i]["y"] - line_y[-1]) < 0.3 * info[i]["size"]:
                lines[-1].extend(frags[i][2])
            else:
                lines.append(list(frags[i][2]))
                line_y.append(info[i]["y"])
        if horizontal:
            for line in lines:
                line.sort(key=lambda c: c.x)
        rect = fitz.Rect()
        for line in lines:
            for c in line:
                if c.c.strip():
                    rect |= c.bbox
        ys = [statistics.median(c.y for c in line if c.c.strip()) for line in lines]
        pitches = [b - a for a, b in zip(ys, ys[1:]) if b - a > 1]
        size = max(fsize(line) for line in lines)
        pitch = statistics.median(pitches) if pitches else size * 1.2
        blocks.append(TextBlock(rect, lines, styles, pitch, horizontal))
    blocks.sort(key=lambda b: (round(b.rect.y0), b.rect.x0))
    # marge droite du texte : la plus à droite des blocs, et au moins ~1,5 cm du bord de la page
    page_right = max([b.rect.x1 for b in blocks] + [page.rect.x1 - 0.1 * page.rect.width])
    for b in blocks:
        b.units = _segment(b, page_right)
    return blocks


def _segment(block: TextBlock, page_right: float) -> list[Unit]:
    """Découpe un bloc en paragraphes (ou lignes rigides pour les tableaux / colonnes)."""
    if not block.horizontal:
        return []
    st = block.styles
    L = []
    for line in block.lines:
        ink = [c for c in line if c.c.strip()]
        size = max(st[c.sid].size for c in ink)
        gaps = [b.bbox.x0 - a.bbox.x1 for a, b in zip(ink, ink[1:])]
        fw_end = next((i for i, c in enumerate(line) if i > 0 and not c.c.strip() and line[i - 1].c.strip()),
                      len(line))
        first_word = [c for c in line[:fw_end] if c.c.strip()]
        L.append({"x0": ink[0].x, "x1": ink[-1].bbox.x1, "y": ink[0].y, "size": size,
                  "rigid": any(g > 1.5 * size for g in gaps), "first": ink[0].c,
                  "fw": (first_word[-1].bbox.x1 - first_word[0].x) if first_word else 0.0})
    col_left = min(l["x0"] for l in L)
    col_right = max(l["x1"] for l in L)
    # Marge du bloc fiable si au moins 2 lignes ont été coupées « par manque de place »
    # (le 1er mot de la ligne suivante n'y tenait pas) ; sinon marge droite de la page.
    def full(a, b):  # le 1er mot de b aurait-il tenu au bout de a ? (même tolérance que la mise en page)
        return a["x1"] + 0.25 * a["size"] + b["fw"] >= col_right - max(2.0, 0.4 * a["size"])

    forced = sum(1 for a, b in zip(L, L[1:]) if full(a, b))
    if forced < 2:
        col_right = max(col_right, page_right)
    units: list = []
    cur: list = []
    for i, l in enumerate(L):
        new = not cur
        if cur:
            p = L[cur[-1]]
            if p["rigid"] or l["rigid"] or l["y"] - p["y"] > 1.5 * max(block.pitch, 1.25 * p["size"]) \
                    or abs(l["size"] - p["size"]) > 0.15 * p["size"] \
                    or not full(p, l) \
                    or l["first"] in BULLETS:
                new = True
            elif len(cur) >= 2 and abs(l["x0"] - L[cur[1]]["x0"]) > l["size"]:
                new = True
        if new and cur:
            units.append(cur)
            cur = []
        cur.append(i)
    if cur:
        units.append(cur)
    out = []
    multi = any(len(u) > 1 for u in units)
    for u in units:
        ls = [L[i] for i in u]
        ys = [l["y"] for l in ls]
        pitches = [b - a for a, b in zip(ys, ys[1:]) if b - a > 1]
        pitch = statistics.median(pitches) if pitches else (block.pitch if len(block.lines) > 1 else 1.2 * ls[0]["size"])
        if len(u) > 1:
            right = max(col_right, max(l["x1"] for l in ls))
        elif multi:
            right = max(col_right, ls[0]["x1"])
        else:
            right = max(page_right, ls[0]["x1"])
        out.append(Unit(u, ls[0]["rigid"], ls[0]["x0"], ls[1]["x0"] if len(ls) > 1 else ls[0]["x0"],
                        right, pitch))
    return out


def unit_flat(block: TextBlock, unit: Unit) -> tuple[list, list]:
    """Texte d'un paragraphe en une seule suite [(car, style)] (lignes jointes par une espace)
    et, pour chaque élément, le Char d'origine (None pour une espace de jonction ajoutée)."""
    seq, refs = [], []
    for k, li in enumerate(unit.lines):
        line = block.lines[li]
        core = _rstrip(line)
        for c in core:
            seq.append((c.c, c.sid))
            refs.append(c)
        if k < len(unit.lines) - 1 and core and core[-1].c not in "-\u2010\u00ad":
            trail = line[len(core)] if len(line) > len(core) else None
            seq.append((" ", trail.sid if trail else core[-1].sid))
            refs.append(trail)
    return seq, refs


def char_index_at(block: TextBlock, pt) -> int:
    """Position dans le texte éditable (paragraphes séparés par un retour) la plus proche du point
    cliqué, calculée sur la position réelle des lettres du PDF."""
    x, y = pt
    best, best_d, base = 0, None, 0
    for u in block.units:
        seq, refs = unit_flat(block, u)
        for i, r in enumerate(refs):
            if r is None:
                continue
            b = r.bbox
            dy = 0 if b.y0 <= y <= b.y1 else min(abs(y - b.y0), abs(y - b.y1))
            dx = 0 if b.x0 <= x <= b.x1 else min(abs(x - b.x0), abs(x - b.x1))
            d = (dy * 4 + dx)
            if best_d is None or d < best_d:
                best_d = d
                best = base + i + (1 if x > (b.x0 + b.x1) / 2 else 0)
        base += len(seq) + 1
    return best


def unit_starts(block: TextBlock, unit: Unit) -> list[int]:
    starts, n = [], 0
    for k, li in enumerate(unit.lines):
        starts.append(n)
        core = _rstrip(block.lines[li])
        n += len(core) + (1 if k < len(unit.lines) - 1 and core and core[-1].c not in "-\u2010\u00ad" else 0)
    return starts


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
    _in_batch: bool = False
    warning: str = ""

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
        if self._in_batch:  # dans un lot : un seul instantané au début
            self.dirty = True
            return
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
            self._blocks[pno] = build_blocks(self.doc[pno])
        return self._blocks[pno]

    def block_at(self, pno: int, pt) -> TextBlock | None:
        p = fitz.Point(pt)
        hits = [b for b in self.text_blocks(pno) if (b.rect + (-1, -1, 1, 1)).contains(p)]
        return min(hits, key=lambda b: b.rect.get_area()) if hits else None

    def page_text(self, pno: int) -> str:
        """Texte de la page, paragraphe par paragraphe (ordre visuel)."""
        out = []
        for b in self.text_blocks(pno):
            if not b.units:
                out.append(b.text)
            for u in b.units:
                out.append("".join(c for c, _ in unit_flat(b, u)[0]))
        return "\n".join(out)

    def paragraphs(self, block: TextBlock) -> list:
        """Contenu éditable d'un bloc : un paragraphe par élément, [(car, id de style)]."""
        return [unit_flat(block, u)[0] for u in block.units]

    def _require_upright(self, pno: int) -> None:
        if self.doc[pno].rotation:
            raise EditError("Remettez d'abord la page à 0° (bouton Pivoter) pour y éditer du texte ou des images.")

    @contextlib.contextmanager
    def batch(self):
        """Plusieurs modifications = une seule étape d'annulation (rétablie en cas d'erreur)."""
        if self._in_batch:
            yield
            return
        before = len(self.history.undo_stack)
        self._checkpoint()
        self._in_batch = True
        try:
            yield
        except Exception:
            self._in_batch = False
            if len(self.history.undo_stack) > before:
                self._restore(self.history.undo_stack.pop())
            raise
        finally:
            self._in_batch = False

    # ---- polices
    def embedded_font(self, pno: int, font_name: str) -> FontChoice | None:
        """Police intégrée au PDF (souvent un sous-ensemble : seuls les caractères utilisés)."""
        key = (pno, font_name)
        if key not in self._embedded:
            choice = None
            target = font_name.split("+")[-1]
            want = _norm(font_name)
            try:
                for f in self.doc[pno].get_fonts():
                    xref, ext, basefont = f[0], f[1], f[3]
                    if ext == "n/a" or _norm(basefont) != want:  # « Nimbus Sans » = « NimbusSans »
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
        """Police utilisée pour écrire ce style : la police installée équivalente (Calibri, Arial,
        Times New Roman…). Les polices intégrées aux PDF sont souvent partielles et mal indexées
        (lettres fausses ou mélangées) : on ne s'en sert jamais pour écrire."""
        return system_font(st.font, st.family, st.bold, st.italic, st.face)

    def char_font(self, pno: int, st: CStyle, c: str) -> FontChoice:
        return self.display_font(pno, st)

    def _glyph(self, pno: int, st: CStyle, c: str) -> tuple[FontChoice, str, float]:
        """(police, texte réellement écrit, largeur) pour un caractère."""
        fc = self.char_font(pno, st, c)
        t = sanitize(c, fc.font)
        return fc, t, fc.font.text_length(t, fontsize=st.size) if t else 0.0

    def _width(self, pno: int, styles: list, chars) -> float:
        return sum(self._glyph(pno, styles[sid], c)[2] for c, sid in chars)

    def _write_chars(self, page, pno: int, styles: list, placed, flows) -> None:
        """placed : [(x, y, c, sid)] à position fixe ; flows : [(x, y, [(c, sid)])] écrits à la suite."""
        items = []
        prev_end = prev_y = None
        for x, y, c, sid in sorted(placed, key=lambda t: (round(t[1], 1), t[0])):
            # lettres voisines remises à la suite (sinon une ligature fi/fl éclatée laisse un trou)
            if prev_y is not None and abs(y - prev_y) < 0.3 and abs(x - prev_end) <= 1.5:
                x = prev_end
            items.append((x, y, c, sid))
            prev_end, prev_y = x + self._glyph(pno, styles[sid], c)[2], y
        for x, y, chars in flows:
            for c, sid in chars:
                items.append((x, y, c, sid))
                x += self._glyph(pno, styles[sid], c)[2]
        runs_hl: dict = {}
        runs_ul: dict = {}
        runs: list = []  # [(couleur, TextWriter)] dans l'ordre de lecture : ligne par ligne, de gauche à droite
        cur_color = cur_y = None
        for x, y, c, sid in sorted(items, key=lambda t: (round(t[1], 1), t[0])):
            st = styles[sid]
            fc, t, w = self._glyph(pno, st, c)
            if st.highlight:
                r = fitz.Rect(x, y - 0.9 * st.size, x + w, y + 0.25 * st.size)
                key = (round(y, 1), st.highlight)
                lst = runs_hl.setdefault(key, [])
                if lst and abs(lst[-1].x1 - r.x0) < 0.6:
                    lst[-1] |= r
                else:
                    lst.append(r)
            if st.underline:
                key = (round(y, 1), st.color, round(st.size, 1))
                lst = runs_ul.setdefault(key, [])
                if lst and abs(lst[-1][1] - x) < 0.6:
                    lst[-1][1] = x + w
                else:
                    lst.append([x, x + w])
            if not t:
                continue
            same_line = cur_y is not None and abs(y - cur_y) < 0.3
            # une espace reste dans le passage en cours (couleur sans importance) : pas d'espace isolée
            if not (same_line and (cur_color == st.color or not t.strip())):
                runs.append((st.color, fitz.TextWriter(page.rect)))
                cur_color, cur_y = st.color, y
            runs[-1][1].append((x, y), t, font=fc.font, fontsize=st.size)
        for (_, color), rects in runs_hl.items():
            for r in rects:
                page.draw_rect(r, color=None, fill=color, width=0, overlay=True)
        for color, tw in runs:
            tw.write_text(page, color=color)
        for (y, color, size), segs in runs_ul.items():
            for x0, x1 in segs:
                yy = y + 0.13 * size
                page.draw_line((x0, yy), (x1, yy), color=color, width=max(0.5, 0.06 * size))

    @staticmethod
    def _redact_rect(ch: Char, full: bool = False, size: float = 0.0) -> "fitz.Rect":
        """Zone d'effacement d'une lettre : limitée à la hauteur réelle des lettres autour de la
        ligne de base (les boîtes du PDF incluent l'interligne et touchent les lignes voisines)."""
        b = ch.bbox
        s = size or 0.7 * b.height
        if full:
            return fitz.Rect(b.x0, ch.y - 0.62 * s, b.x1, ch.y + 0.08 * s)
        w = b.width
        return fitz.Rect(b.x0 + 0.15 * w, ch.y - 0.5 * s, b.x1 - 0.15 * w, ch.y + 0.04 * s)

    def _page_chars(self, pno: int) -> dict:
        found: dict = {}
        d = self.doc[pno].get_text("rawdict", flags=_EXTRACT_FLAGS)
        for b in d["blocks"]:
            for l in b.get("lines", []):
                for sp in l["spans"]:
                    for ch in sp.get("chars", []):
                        k = (_canon(ch["c"]), round(ch["origin"][0]), round(ch["origin"][1]))
                        found[k] = found.get(k, 0) + 1
        return found

    @staticmethod
    def _present(found: dict, ch: Char) -> bool:
        return any(found.get((ch.c, round(ch.x) + dx, round(ch.y) + dy), 0)
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1))

    def _page_glyphs(self, pno: int) -> list:
        out = []
        for b in self.doc[pno].get_text("rawdict", flags=_EXTRACT_FLAGS)["blocks"]:
            for l in b.get("lines", []):
                for sp in l["spans"]:
                    for ch in sp.get("chars", []):
                        if ch["c"].strip():
                            out.append((_canon(ch["c"]), round(ch["origin"][0]), round(ch["origin"][1]),
                                        fitz.Rect(ch["bbox"]), ch["origin"]))
        return out

    def _erase_chars(self, pno: int, chars: list, styles: list) -> None:
        """Efface précisément ces caractères (et leur soulignement / surlignage)."""
        page = self.doc[pno]
        before: dict = {}
        for c, x, y, _, _ in self._page_glyphs(pno):
            before[(c, x, y)] = before.get((c, x, y), 0) + 1
        ink = list(chars)  # espaces comprises : une espace oubliée couperait un mot réécrit
        for full in (False, True):  # 2e passe (largeur complète) seulement pour ce qui a résisté
            if not ink:
                break
            for ch in ink:
                size = styles[ch.sid].size if ch.sid < len(styles) else 0.0
                page.add_redact_annot(self._redact_rect(ch, full, size), fill=False, cross_out=False)
            page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                                  graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0))
            found = self._page_chars(pno)
            # les espaces « déduites » par le lecteur ne sont pas des caractères : on ne s'y acharne pas
            ink = [ch for ch in ink if ch.c.strip() and self._present(found, ch)]
        # L'effacement peut DÉCALER une lettre restante du même passage de texte (particularité du
        # moteur PDF avec certaines polices) : toute lettre apparue à une nouvelle position est
        # retirée ; l'original est ensuite réécrit à sa place par l'appelant.
        for _ in range(3):
            ghosts = []
            seen: dict = {}
            for c, x, y, bb, (ox, oy) in self._page_glyphs(pno):
                seen[(c, x, y)] = seen.get((c, x, y), 0) + 1
                if seen[(c, x, y)] > before.get((c, x, y), 0):
                    ghosts.append((bb, ox, oy))
            if not ghosts:
                break
            for bb, ox, oy in ghosts:
                h = max(1.0, bb.height)
                page.add_redact_annot(fitz.Rect(bb.x0 + 0.2 * bb.width, oy - 0.6 * h, bb.x1 - 0.2 * bb.width, oy + 0.1 * h),
                                      fill=False, cross_out=False)
            page.apply_redactions(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                                  graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0))
        deco = []
        for ch in chars:
            st = styles[ch.sid] if ch.sid < len(styles) else None
            if st and (st.underline or st.highlight):
                r = fitz.Rect(ch.bbox.x0 - 0.6, ch.y - 0.95 * st.size, ch.bbox.x1 + 0.6, ch.y + 0.35 * st.size)
                if deco and abs(deco[-1].y0 - r.y0) < 0.5 and r.x0 <= deco[-1].x1 + 0.5:
                    deco[-1] |= r
                else:
                    deco.append(r)
        if deco:  # trait / fond supprimés seulement s'ils sont entièrement sous le texte effacé
            for r in deco:
                page.add_redact_annot(r, fill=False, cross_out=False)
            kw = dict(images=getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0),
                      graphics=getattr(fitz, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 1))
            try:
                page.apply_redactions(text=getattr(fitz, "PDF_REDACT_TEXT_NONE", 1), **kw)
            except TypeError:
                page.apply_redactions(**kw)

    # ---- édition d'un bloc
    def apply_lines(self, pno: int, block: TextBlock, targets: list, styles: list, offset=(0.0, 0.0)) -> bool:
        """Applique le nouvel état des lignes d'un bloc en ne touchant QUE ce qui change.

        targets : [(indice de l'ancienne ligne ou None, x de départ, y de base, [(car, style)])].
        Pour une ligne qui garde sa place, début et fin communs restent intacts ; seul le milieu
        modifié est effacé puis réécrit (la fin est décalée si la largeur change). Les anciennes
        lignes absentes de targets sont effacées. offset : déplacement de tout le bloc."""
        self._require_upright(pno)
        if not block.horizontal:
            raise EditError("Ce bloc contient du texte orienté (vertical ou incliné) : édition non prise en charge.")
        dx, dy = offset
        moved = abs(dx) > 0.01 or abs(dy) > 0.01
        redact, keep, placed, flows = [], [], [], []
        used = set()
        for li, tx, ty, new in targets:
            N = list(new)
            while N and not N[-1][0].strip():
                N.pop()
            if li is None:
                if N:
                    flows.append((tx + dx, ty + dy, N))
                continue
            used.add(li)
            O = _rstrip(block.lines[li])
            if not O:
                if N:
                    flows.append((tx + dx, ty + dy, N))
                continue
            ly = ty - O[0].y  # la ligne change de hauteur (paragraphe qui s'allonge / raccourcit)
            shift = moved or abs(ly) > 0.05
            k = 0
            while k < min(len(O), len(N)) and (O[k].c, O[k].sid) == N[k]:
                k += 1
            m = 0
            while m < min(len(O), len(N)) - k and (O[-1 - m].c, O[-1 - m].sid) == N[-1 - m]:
                m += 1
            if k < len(O) or k < len(N) or m:
                # les espaces au bord d'une modification sont réécrites pour de vrai (une espace
                # « déduite » par le lecteur disparaîtrait quand le mot voisin bouge)
                while k > 0 and not O[k - 1].c.strip():
                    k -= 1
                while m > 0 and not O[len(O) - m].c.strip():
                    m -= 1
            P, X, T = O[:k], O[k:len(O) - m], O[len(O) - m:]
            ins = N[k:len(N) - m]
            if not shift and not X and not ins:
                continue
            sx = O[k].x if k < len(O) else O[k - 1].x + O[k - 1].adv
            sy = O[0].y
            delta = (sx + self._width(pno, styles, ins)) - T[0].x if T else 0.0
            shift_tail = bool(T) and (shift or abs(delta) > 0.05)
            redact += X + (T if shift_tail else []) + (P if shift else [])
            keep += ([] if shift else P) + ([] if shift_tail else T)
            # ce qui est réécrit l'est « à la suite » (largeurs réelles) : pas de trou au milieu
            # d'un mot (ligatures fi/fl éclatées, crénage), comme le ferait un traitement de texte
            if shift:
                if P:
                    flows.append((P[0].x + dx, sy + ly + dy, [(ch.c, ch.sid) for ch in P]))
                sx = (P[0].x + self._width(pno, styles, [(c.c, c.sid) for c in P])) if P else sx
            if ins:
                flows.append((sx + dx, sy + ly + dy, ins))
            if shift_tail:
                tx0 = sx + self._width(pno, styles, ins) if (ins or shift) else T[0].x + delta
                flows.append((tx0 + dx, sy + ly + dy, [(ch.c, ch.sid) for ch in T]))
        for li, line in enumerate(block.lines):
            if li not in used:
                redact += _rstrip(line)
        if not (redact or placed or flows):
            return False
        page = self.doc[pno]
        def key(ch):  # par position : les blocs peuvent avoir été relus depuis (remplacer tout)
            return ch.c, round(ch.x, 1), round(ch.y, 1)

        gone = {key(ch) for ch in redact}
        others = [(ch, b) for b in self.text_blocks(pno) for line in b.lines for ch in line
                  if key(ch) not in gone and ch.c.strip()]
        self._checkpoint()
        self._erase_chars(pno, redact, styles)
        found = self._page_chars(pno)
        for ch in keep:  # un voisin (lettre ou espace) emporté par l'effacement est réécrit à l'identique
            if not self._present(found, ch):
                placed.append((ch.x, ch.y, ch.c, ch.sid))
        restore: dict = {}
        kept = {key(ch) for ch in keep}
        for ch, b in others:  # filet de sécurité : rien d'autre sur la page ne doit disparaître
            if key(ch) not in kept and not self._present(found, ch):
                restore.setdefault(id(b.styles), (b.styles, []))[1].append((ch.x, ch.y, ch.c, ch.sid))
        self._write_chars(page, pno, styles, placed, flows)
        for sts, items in restore.values():
            self._write_chars(page, pno, sts, items, [])
        self._touch(pno)
        return True

    def _take_line(self, pno: int, styles: list, seq: list, pos: int, width: float) -> tuple[list, int]:
        """Remplit une ligne (coupure aux espaces, comme Word). Renvoie (ligne, position suivante)."""
        line, w, n = [], 0.0, len(seq)
        while pos < n:
            j = pos
            while j < n and seq[j][0] == " ":
                j += 1
            k = j
            while k < n and seq[k][0] != " ":
                k += 1
            spaces, word = seq[pos:j], seq[j:k]
            ws = self._width(pno, styles, spaces)
            ww = self._width(pno, styles, word)
            if line and w + ws + ww > width + 0.5:
                break
            if not line and ww > width + 0.5:  # mot plus large que la colonne : coupé
                for c in spaces + word:
                    cw = self._width(pno, styles, [c])
                    if line and w + cw > width + 0.5:
                        return line, pos
                    line.append(c)
                    w += cw
                    pos += 1
                return line, pos
            line += spaces + word
            w += ws + ww
            pos = k
        while pos < n and seq[pos][0] == " ":
            pos += 1
        return line, pos

    def _reflow_unit(self, pno: int, block: TextBlock, u: Unit, new: list, styles: list, dy: float):
        """Nouvelles lignes d'un paragraphe modifié : lignes avant la modification inchangées,
        retour à la ligne à partir de la ligne modifiée, puis reprise des lignes d'origine dès
        que le texte se recale. Renvoie (targets, nombre de lignes)."""
        lines = [block.lines[li] for li in u.lines]
        ys = [_rstrip(l)[0].y for l in lines]

        def geom(k):
            y = ys[k] if k < len(ys) else ys[-1] + (k - len(ys) + 1) * u.pitch
            return (u.x_first if k == 0 else u.x_rest), y + dy

        def verbatim():
            return [(li, *geom(k), [(c.c, c.sid) for c in block.lines[li]]) for k, li in enumerate(u.lines)]

        if u.rigid:
            return [(u.lines[0], *geom(0), new)], 1
        old, _ = unit_flat(block, u)
        if new == old:
            return verbatim(), len(lines)
        starts = unit_starts(block, u)
        p = 0
        while p < min(len(old), len(new)) and old[p] == new[p]:
            p += 1
        q = 0
        while q < min(len(old), len(new)) - p and old[-1 - q] == new[-1 - q]:
            q += 1
        L = max(k for k, s in enumerate(starts) if s <= p)
        # la ligne précédente peut reprendre des mots (suppression en début de ligne, comme Word) ;
        # sa coupure d'origine est conservée si elle reste valable
        L = max(0, L - 1)
        diff = len(new) - len(old)
        out = [(u.lines[k], [(c.c, c.sid) for c in lines[k]]) for k in range(L)]
        def mapped(s):  # position d'origine -> position dans le nouveau texte (hors zone modifiée)
            if s <= p:
                return s
            if s >= len(old) - q:
                return s + diff
            return None

        pos, k = starts[L], L
        while pos < len(new):
            if k > L and pos >= len(new) - q and (pos - diff) in starts:
                m = starts.index(pos - diff)
                out += [(None, [(c.c, c.sid) for c in lines[t]]) for t in range(m, len(lines))]
                break
            width = u.right - (u.x_first if k == 0 else u.x_rest)
            line, npos = self._take_line(pno, styles, new, pos, width)
            end = mapped(starts[k + 1]) if k + 1 < len(starts) else (len(new) if k == len(starts) - 1 else None)
            if end is not None and end > pos:
                cand = new[pos:end]
                while cand and cand[-1][0] == " ":
                    cand = cand[:-1]
                if cand and self._width(pno, styles, cand) <= width + 0.5:
                    _, strict = self._take_line(pno, styles, new, pos, width - 1.5)
                    if strict <= end:  # la coupure d'origine tient : on la garde (rien ne bouge)
                        line, npos = cand, end
                        while npos < len(new) and new[npos][0] == " ":
                            npos += 1
            if not line:
                break
            out.append((None, line))
            pos, k = npos, k + 1
        targets = []
        for k, (_, chars) in enumerate(out):
            li = u.lines[k] if k < len(u.lines) else None
            targets.append((li, *geom(k), chars))
        return targets, len(out)

    def edit_block(self, pno: int, block: TextBlock, new_paras: list, styles: list, offset=(0.0, 0.0)) -> bool:
        """Édition « façon Word » d'un bloc : new_paras = paragraphes de l'éditeur, chacun
        [(car, id de style)] (ids < len(block.styles) = styles d'origine). Seul le paragraphe
        modifié se réorganise ; s'il gagne ou perd des lignes, les paragraphes suivants DU MÊME
        BLOC suivent. Le reste de la page ne bouge pas. Renvoie False si rien n'a changé."""
        if not block.horizontal or not block.units:
            raise EditError("Ce bloc contient du texte orienté (vertical ou incliné) : édition non prise en charge.")
        units = block.units
        old = [unit_flat(block, u)[0] for u in units]
        new = [list(p) for p in new_paras]
        if new == old and not (abs(offset[0]) > 0.01 or abs(offset[1]) > 0.01):
            return False
        a = 0
        while a < min(len(old), len(new)) and old[a] == new[a]:
            a += 1
        b = 0
        while b < min(len(old), len(new)) - a and old[-1 - b] == new[-1 - b]:
            b += 1
        targets, shift = [], 0.0

        def keep_unit(u, d):
            return [(li, u.x_first if k == 0 else u.x_rest, _rstrip(block.lines[li])[0].y + d,
                     [(c.c, c.sid) for c in block.lines[li]]) for k, li in enumerate(u.lines)]

        for u in units[:a]:
            targets += keep_unit(u, 0.0)
        mid_old, mid_new = units[a:len(units) - b], new[a:len(new) - b]
        last_y = targets[-1][2] if targets else None
        ref = units[a - 1] if a else units[0]
        for j in range(max(len(mid_old), len(mid_new))):
            if j < len(mid_old) and j < len(mid_new):
                u = mid_old[j]
                t, n = self._reflow_unit(pno, block, u, mid_new[j], styles, shift)
                targets += t
                shift += (n - len(u.lines)) * u.pitch
                ref = u
            elif j < len(mid_new):  # paragraphe ajouté (Entrée) : sous le précédent
                u = ref
                y = (targets[-1][2] if targets else (last_y if last_y is not None else
                     _rstrip(block.lines[u.lines[0]])[0].y - u.pitch)) + u.pitch
                pos, k, seq = 0, 0, mid_new[j]
                while pos < len(seq) or k == 0:
                    line, pos = self._take_line(pno, styles, seq, pos, u.right - u.x_rest)
                    targets.append((None, u.x_rest, y + k * u.pitch, line))
                    k += 1
                    if not line:
                        break
                shift += k * u.pitch
            else:  # paragraphe supprimé
                shift -= len(mid_old[j].lines) * mid_old[j].pitch
        for u in units[len(units) - b:]:
            targets += keep_unit(u, shift)
        self.warning = ""
        new_lines = [t for t in targets if t[3] and any(c.strip() for c, _ in t[3])]
        if new_lines:
            last = max(new_lines, key=lambda t: t[2])
            size = max(styles[sid].size for _, sid in last[3])
            bottom = last[2] + offset[1] + 0.22 * size  # bas des lettres (jambages)
            if bottom > max(_rstrip(l)[-1].y for l in block.lines) + 1:
                for o in self.text_blocks(pno):
                    if o is block or not o.lines or o.rect.x1 < block.rect.x0 or o.rect.x0 > block.rect.x1:
                        continue
                    first = next(c for c in o.lines[0] if c.c.strip())
                    top = first.y - 0.72 * o.styles[first.sid].size  # haut des lettres
                    if top > block.rect.y0 and top < bottom + 0.3 * size:
                        self.warning = ("Le paragraphe s'est allongé et touche le texte situé dessous "
                                        "(le reste de la page ne bouge pas). Raccourcissez-le, ou Ctrl+Z.")
                        break
        return self.apply_lines(pno, block, targets, styles, offset)

    # ---- compatibilité / raccourcis
    def apply_block_edit(self, pno: int, block: TextBlock, new_lines: list, styles: list,
                         offset=(0.0, 0.0)) -> bool:
        """Édition ligne par ligne, sans retour à la ligne (chaque ligne garde sa place)."""
        targets = []
        last = _rstrip(block.lines[-1])[0]
        for i, line in enumerate(new_lines):
            if i < len(block.lines):
                O = _rstrip(block.lines[i])
                targets.append((i, O[0].x, O[0].y, list(line)))
            else:
                targets.append((None, _rstrip(block.lines[0])[0].x,
                                last.y + block.pitch * (i - len(block.lines) + 1), list(line)))
        return self.apply_lines(pno, block, targets, styles, offset)

    def replace_text(self, pno: int, block: TextBlock, new_text: str, offset=(0.0, 0.0)) -> bool:
        """Remplace le texte d'un bloc (un paragraphe par ligne de new_text) ; chaque caractère
        garde le style de celui qu'il remplace."""
        old = self.paragraphs(block)
        paras = []
        for i, text in enumerate(new_text.split("\n")):
            o = old[min(i, len(old) - 1)] or [(" ", block.lines[0][0].sid)]
            k = 0
            while k < min(len(o), len(text)) and o[k][0] == text[k]:
                k += 1
            m = 0
            while m < min(len(o), len(text)) - k and o[-1 - m][0] == text[-1 - m]:
                m += 1
            sid = o[k - 1][1] if k else o[min(k, len(o) - 1)][1]
            mid = [(c, sid) for c in text[k:len(text) - m]]
            paras.append(o[:k] + mid + (o[len(o) - m:] if m else []))
        return self.edit_block(pno, block, paras, list(block.styles), offset)

    # ---- rechercher / remplacer
    def find(self, needle: str, case: bool = False, pages=None) -> list:
        """Occurrences : [(page, n° bloc, n° paragraphe, début, fin, [rects])] dans l'ordre de lecture."""
        if not needle:
            return []
        want = needle if case else needle.lower()
        out = []
        for pno in (pages if pages is not None else range(self.page_count)):
            for bi, b in enumerate(self.text_blocks(pno)):
                for ui, u in enumerate(b.units):
                    seq, refs = unit_flat(b, u)
                    text = "".join(c for c, _ in seq)
                    hay = text if case else text.lower()
                    i = hay.find(want)
                    while i >= 0:
                        rects: list = []
                        for r in refs[i:i + len(needle)]:
                            if r is None or not r.c.strip():
                                continue
                            if rects and abs(rects[-1].y1 - r.bbox.y1) < 1:
                                rects[-1] |= r.bbox
                            else:
                                rects.append(fitz.Rect(r.bbox))
                        out.append((pno, bi, ui, i, i + len(needle), rects))
                        i = hay.find(want, i + max(1, len(needle)))
        return out

    def _replaced(self, block: TextBlock, matches: list, repl: str) -> list:
        paras = self.paragraphs(block)
        for _, _, ui, s, e, _ in sorted(matches, key=lambda m: (m[2], -m[3])):
            para = paras[ui]
            sid = para[s][1] if s < len(para) else para[-1][1]
            paras[ui] = para[:s] + [(c, sid) for c in repl] + para[e:]
        return paras

    def replace_match(self, match, repl: str) -> None:
        pno, bi = match[0], match[1]
        block = self.text_blocks(pno)[bi]
        self.edit_block(pno, block, self._replaced(block, [match], repl), list(block.styles))

    def replace_all(self, needle: str, repl: str, case: bool = False) -> int:
        """Remplace toutes les occurrences (une seule étape d'annulation). Renvoie le nombre."""
        matches = self.find(needle, case)
        if not matches:
            return 0
        with self.batch():
            by_page: dict = {}
            for m in matches:
                by_page.setdefault(m[0], {}).setdefault(m[1], []).append(m)
            for pno, blocks in by_page.items():
                snapshot = list(self.text_blocks(pno))  # positions d'origine pour toute la page
                for bi, ms in blocks.items():
                    block = snapshot[bi]
                    self.edit_block(pno, block, self._replaced(block, ms, repl), list(block.styles))
        return len(matches)

    # ---- texte ajouté (zone de texte)
    def layout_box(self, pno: int, paras: list, styles: list, rect):
        """Met en page du texte riche dans une boîte (retour à la ligne aux espaces).
        Renvoie ([(x, y, c, sid)], hauteur utilisée)."""
        rect = fitz.Rect(rect)
        out, top = [], rect.y0
        for para in paras:
            pos, first = 0, True
            while pos < len(para) or first:
                line, pos = self._take_line(pno, styles, para, pos, rect.width)
                sizes = [styles[sid].size for _, sid in line] or [styles[para[0][1]].size if para else 12.0]
                asc = max([self._glyph(pno, styles[sid], c)[0].font.ascender * styles[sid].size
                           for c, sid in line] or [0.9 * max(sizes)])
                base = top + asc
                x = rect.x0
                for c, sid in line:
                    out.append((x, base, c, sid))
                    x += self._glyph(pno, styles[sid], c)[2]
                top += 1.2 * max(sizes)
                first = False
                if not line:
                    break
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

    def add_text(self, pno: int, rect, text: str, size: float = 12, color=(0, 0, 0),
                 family: str = "sans", bold: bool = False, italic: bool = False) -> None:
        st = [CStyle("", 0, size, tuple(color), bold, italic, family)]
        self.add_rich_text(pno, rect, [[(c, 0) for c in line] for line in text.split("\n")], st)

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

    def insert_blank(self, after: int) -> int:
        """Insère une page blanche (même format que la page `after`) juste après. Renvoie son n°."""
        r = self.doc[after].rect if self.page_count else fitz.Rect(0, 0, 595, 842)
        self._checkpoint()
        self.doc.new_page(after + 1, width=r.width, height=r.height)
        self._touch_all()
        return after + 1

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
