import pytest

fitz = pytest.importorskip("pymupdf", reason="PyMuPDF requis")

from pdfedit.core import EditError, PdfDoc, sanitize, system_font, text_fits  # noqa: E402


@pytest.fixture
def pdf_path(tmp_path):
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((72, 100), "Bonjour le monde", fontsize=14)
    p1.insert_text((72, 300), "Deuxieme bloc de texte", fontsize=12)
    p2 = doc.new_page()
    p2.insert_text((72, 100), "Page deux", fontsize=14)
    doc.new_page()
    path = tmp_path / "in.pdf"
    doc.save(path)
    return str(path)


def text(pdf, pno=0):
    return pdf.doc[pno].get_text()


def test_edit_block_replaces_text(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    assert b and "Bonjour" in b.text
    pdf.replace_block(0, b, "Salut tout le monde")
    t = text(pdf)
    assert "Salut tout le monde" in t and "Bonjour" not in t
    assert "Deuxieme bloc" in t  # les autres blocs sont intacts


def test_edit_keeps_accents(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_block(0, pdf.block_at(0, (80, 95)), "Élève à l'école, déjà là")
    assert "Élève à l'école, déjà là" in text(pdf)


def test_undo_redo(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_block(0, pdf.block_at(0, (80, 95)), "Autre")
    assert pdf.undo() and "Bonjour" in text(pdf)
    assert pdf.redo() and "Autre" in text(pdf)
    assert not PdfDoc.open(pdf_path).undo()


def test_add_text_and_erase(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.add_text(1, fitz.Rect(72, 200, 300, 220), "Ajout", 12)
    assert "Ajout" in text(pdf, 1)
    pdf.erase(0, fitz.Rect(60, 80, 300, 110))
    assert "Bonjour" not in text(pdf)


def test_highlight_and_rect(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    assert pdf.highlight(0, fitz.Rect(60, 80, 300, 110))
    assert not pdf.highlight(0, fitz.Rect(400, 600, 500, 700))
    assert len(list(pdf.doc[0].annots())) == 1
    pdf.draw_rect(0, fitz.Rect(10, 10, 100, 50))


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
    pdf.replace_block(0, pdf.block_at(0, (80, 95)), "Sauvé")
    pdf.save()  # écrase le fichier d'origine
    assert not pdf.dirty
    assert "Sauvé" in fitz.open(pdf_path)[0].get_text()


def test_search_and_fonts(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    assert [p for p, _ in pdf.search("Page deux")] == [1]
    for fam in ("sans", "serif", "mono"):
        assert system_font("", fam, True, False).font.has_glyph(ord("A"))


def test_box_is_strict_no_auto_grow(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    long_text = "Un texte bien trop long pour la petite boite d'origine " * 4
    with pytest.raises(EditError):
        pdf.replace_block(0, b, long_text)  # boîte d'origine : refus, rien n'est modifié
    assert "Bonjour" in text(pdf) and not pdf.history.undo_stack
    big = fitz.Rect(b.rect.x0, b.rect.y0, b.rect.x0 + 400, b.rect.y0 + 120)
    pdf.replace_block(0, b, long_text, big)  # boîte agrandie à la main : accepté
    assert "Un texte bien trop long" in text(pdf)


def test_move_and_resize_block(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    pdf.replace_block(0, b, b.text, fitz.Rect(200, 500, 450, 530), 18)  # même texte, déplacé + agrandi
    moved = pdf.block_at(0, (210, 515))
    assert moved and "Bonjour" in moved.text and abs(moved.size - 18) < 0.5
    assert pdf.block_at(0, (80, 95)) is None


def test_initial_rect_fits_text(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    r = pdf.initial_rect(0, b)
    font = pdf.font_for(0, b, "sans", False, False, b.text).font
    assert r.contains(b.rect) and text_fits(r, b.text, font, b.size, b.lineheight, True)


def test_add_text_overflow(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    with pytest.raises(EditError):
        pdf.add_text(0, fitz.Rect(72, 500, 120, 515), "Beaucoup trop de texte pour cette boite", 12)


def test_punctuation_and_apostrophes(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    txt = "L’école « test » – déjà… œuvre 20 € !"
    big = fitz.Rect(b.rect.x0, b.rect.y0, b.rect.x0 + 450, b.rect.y0 + 30)
    pdf.replace_block(0, b, txt, big)
    got = pdf.doc[0].get_text()
    for piece in ("L’école", "« test »", "œuvre", "20 €"):
        assert piece in got
    assert "?" not in got


def test_sanitize_substitutes_missing_chars():
    font = fitz.Font("helv")
    assert "?" not in sanitize("a b", font)


def test_single_line_never_wraps(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    longer = "Bonjour le monde entier, ceci reste sur une seule ligne"
    font = pdf.font_for(0, b, "sans", False, False, longer).font
    assert not text_fits(b.rect, longer, font, b.size, None, nowrap=True)  # trop étroit : refusé
    wide = fitz.Rect(b.rect.x0, b.rect.y0, b.rect.x0 + 480, b.rect.y1 + 2)
    pdf.replace_block(0, b, longer, wide)
    lines = [l for l in pdf.doc[0].get_text().splitlines() if "Bonjour" in l]
    assert lines == [longer]


def test_bold_and_color(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    r = pdf.initial_rect(0, b) + (0, 0, 40, 0)
    pdf.replace_block(0, b, b.text, r, bold=True, color=(1, 0, 0))
    nb = pdf.block_at(0, (80, 95))
    assert nb is not None
    assert nb.flags & 16 or "bold" in nb.font.lower() or nb.font.lower().endswith("bd")
    assert nb.color[0] > 0.9 and nb.color[1] < 0.1
