import pytest

fitz = pytest.importorskip("pymupdf", reason="PyMuPDF requis")

from pdfedit.core import CStyle, EditError, PdfDoc, sanitize, system_font  # noqa: E402


@pytest.fixture
def pdf_path(tmp_path):
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((72, 100), "Bonjour le monde", fontsize=14)
    p1.insert_text((72, 200), "Ligne une du bloc", fontsize=12)
    p1.insert_text((72, 215), "Ligne deux du bloc", fontsize=12)
    p1.insert_text((72, 300), "Deuxieme bloc de texte", fontsize=12)
    p2 = doc.new_page()
    p2.insert_text((72, 100), "Page deux", fontsize=14)
    doc.new_page()
    path = tmp_path / "in.pdf"
    doc.save(path)
    return str(path)


def text(pdf, pno=0):
    return pdf.doc[pno].get_text()


def chars(pdf, pno=0):
    """{(caractère, x arrondi, y arrondi)} de toute la page."""
    out = set()
    for b in pdf.doc[pno].get_text("rawdict")["blocks"]:
        for l in b.get("lines", []):
            for sp in l["spans"]:
                for ch in sp.get("chars", []):
                    out.add((ch["c"], round(ch["origin"][0], 1), round(ch["origin"][1], 1)))
    return out


def test_only_changed_chars_are_touched(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    before = chars(pdf)
    pdf.replace_text(0, b, "Bonjour le MONDE")
    after = chars(pdf)
    prefix = {c for c in before if c[2] == 100.0 and c[0] in "Bonjour le " and c[1] < 140}
    assert prefix <= after                      # le début de la ligne n'a pas bougé d'un poil
    assert {c for c in before if c[2] != 100.0} <= after  # les autres lignes sont intactes
    assert "Bonjour le MONDE" in text(pdf)


def test_same_width_fix_keeps_tail(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 205))
    before = chars(pdf)
    lines = [[(ch.c, ch.sid) for ch in line] for line in b.lines]
    lines[0][6] = ("U", lines[0][6][1])  # "Ligne une" -> "Ligne Une"
    pdf.apply_block_edit(0, b, lines, list(b.styles))
    assert "Ligne Une du bloc" in text(pdf) and "Ligne deux du bloc" in text(pdf)
    assert {c for c in before if c[2] == 215.0} <= chars(pdf)


def test_selection_style_only(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    styles = list(b.styles)
    red_bold = len(styles)
    styles.append(CStyle(b.styles[0].font, b.styles[0].flags, b.styles[0].size, (1, 0, 0), True, False, "sans"))
    line = [(ch.c, ch.sid) for ch in b.lines[0]]
    line = line[:8] + [(c, red_bold) for c, _ in line[8:10]] + line[10:]  # "le" en gras rouge
    pdf.apply_block_edit(0, b, [line], styles)
    spans = [sp for bl in pdf.doc[0].get_text("dict")["blocks"] for l in bl.get("lines", [])
             for sp in l["spans"] if sp["origin"][1] == pytest.approx(100, abs=0.5)]
    red = "".join(sp["text"] for sp in spans if sp["color"] == 0xFF0000)
    black = "".join(sp["text"] for sp in spans if sp["color"] == 0)
    assert red.strip() == "le" and "Bonjour" in black and "monde" in black


def test_undo_redo(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), "Autre")
    assert pdf.undo() and "Bonjour" in text(pdf)
    assert pdf.redo() and "Autre" in text(pdf)
    assert not PdfDoc.open(pdf_path).undo()


def test_no_change_does_nothing(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    assert pdf.replace_text(0, b, b.text) is False and not pdf.history.undo_stack


def test_move_block(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    pdf.replace_text(0, b, b.text, offset=(100, 300))
    assert pdf.block_at(0, (80, 95)) is None
    moved = pdf.block_at(0, (180, 395))
    assert moved and "Bonjour le monde" in moved.text


def test_add_lines_and_delete_lines(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 205))
    pdf.replace_text(0, b, "Ligne une du bloc\nLigne deux du bloc\nLigne trois")
    assert "Ligne trois" in text(pdf)
    b = pdf.block_at(0, (80, 205))
    pdf.replace_text(0, b, "Ligne une du bloc")
    assert "Ligne deux" not in text(pdf) and "Ligne trois" not in text(pdf)


def test_punctuation_and_apostrophes(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    txt = "L’école « test » – déjà… œuvre 20 € !"
    pdf.replace_text(0, b, txt)
    got = text(pdf)
    for piece in ("L’école", "« test »", "œuvre", "20 €"):
        assert piece in got
    assert "?" not in got


def test_sanitize_substitutes_missing_chars():
    assert "?" not in sanitize("a b", fitz.Font("helv"))


def test_add_text_and_overflow(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.add_text(1, fitz.Rect(72, 200, 300, 220), "Ajout", 12)
    assert "Ajout" in text(pdf, 1)
    with pytest.raises(EditError):
        pdf.add_text(0, fitz.Rect(72, 500, 120, 515), "Beaucoup trop de texte pour cette boite", 12)
    pdf.add_text(0, fitz.Rect(72, 500, 160, 600), "Un texte qui passe a la ligne tout seul", 12)
    assert "seul" in text(pdf)


def test_erase_highlight_rect(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    assert pdf.highlight(0, fitz.Rect(60, 80, 300, 110))
    assert not pdf.highlight(0, fitz.Rect(400, 600, 500, 700))
    pdf.draw_rect(0, fitz.Rect(10, 10, 100, 50))
    pdf.erase(0, fitz.Rect(60, 80, 300, 110))
    assert "Bonjour" not in text(pdf)


def test_page_operations(pdf_path, tmp_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.reorder([1, 0, 2])
    assert "Page deux" in text(pdf, 0)
    pdf.duplicate_page(0)
    assert pdf.page_count == 4
    pdf.delete_pages([3])
    assert pdf.page_count == 3
    with pytest.raises(EditError):
        pdf.delete_pages([0, 1, 2])
    pdf.rotate_page(1)
    assert pdf.doc[1].rotation == 90
    with pytest.raises(EditError):
        pdf.add_text(1, fitz.Rect(10, 10, 100, 30), "x")  # page pivotée : refus explicite
    assert pdf.merge(pdf_path) == 3 and pdf.page_count == 6
    out = tmp_path / "extrait.pdf"
    pdf.extract([0, 1], str(out))
    assert fitz.open(out).page_count == 2


def test_save_roundtrip_same_path(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), "Sauvé")
    pdf.save()
    assert not pdf.dirty and "Sauvé" in fitz.open(pdf_path)[0].get_text()


def test_search_and_fonts(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    assert [p for p, _ in pdf.search("Page deux")] == [1]
    for fam in ("sans", "serif", "mono"):
        assert system_font("", fam, True, False).font.has_glyph(ord("A"))
