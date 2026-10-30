import pytest

fitz = pytest.importorskip("pymupdf", reason="PyMuPDF requis")

from pdfedit.core import CStyle, EditError, PdfDoc, available_faces, sanitize, system_font  # noqa: E402

PARA = ("Le mardi 14 octobre, l'equipe a termine la pose des glissieres sur l'autoroute A7 entre "
        "les PR 112 et 118. Les travaux se sont deroules sans incident malgre une meteo pluvieuse "
        "et la circulation a ete basculee sur la voie de gauche pendant toute la nuit.")


@pytest.fixture
def pdf_path(tmp_path):
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((72, 100), "Bonjour le monde", fontsize=14)
    p1.insert_text((72, 200), "Ligne une du bloc", fontsize=12)
    p1.insert_text((72, 215), "Ligne deux du bloc", fontsize=12)
    p1.insert_textbox(fitz.Rect(72, 300, 400, 420), PARA, fontsize=11, fontname="helv")
    p1.insert_text((72, 520), "Paragraphe suivant intact", fontsize=11)
    p2 = doc.new_page()
    p2.insert_text((72, 100), "Page deux", fontsize=14)
    doc.new_page()
    path = tmp_path / "in.pdf"
    doc.save(path)
    return str(path)


def chars(pdf, pno=0):
    out = set()
    for b in pdf.doc[pno].get_text("rawdict")["blocks"]:
        for l in b.get("lines", []):
            for sp in l["spans"]:
                for ch in sp.get("chars", []):
                    if ch["c"].strip():  # les espaces sont déduites par le lecteur, pas comparées
                        out.add((ch["c"], round(ch["origin"][0], 1), round(ch["origin"][1], 1)))
    return out


def para_block(pdf):
    return pdf.block_at(0, (80, 312))


def test_lines_written_separately_are_one_block(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 205))
    assert b.text == "Ligne une du bloc\nLigne deux du bloc"
    pb = para_block(pdf)
    assert len(pb.units) == 1 and len(pb.lines) >= 3
    assert pdf.paragraphs(pb)[0] and "".join(c for c, _ in pdf.paragraphs(pb)[0]) == PARA


def test_only_changed_chars_are_touched(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    before = chars(pdf)
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), "Bonjour le MONDE")
    after = chars(pdf)
    assert {c for c in before if c[2] == 100.0 and c[1] < 140} <= after  # début de ligne immobile
    assert {c for c in before if c[2] != 100.0} <= after  # tout le reste de la page immobile
    assert "Bonjour le MONDE" in pdf.page_text(0)
    # le bloc reste UN bloc après modification : on peut le rééditer
    b = pdf.block_at(0, (80, 95))
    assert b.text == "Bonjour le MONDE"
    pdf.replace_text(0, b, "Bonjour tout le MONDE")
    assert pdf.block_at(0, (80, 95)).text == "Bonjour tout le MONDE"


def test_word_like_reflow_inside_paragraph_only(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pb = para_block(pdf)
    n_lines = len(pb.lines)
    first_line_y = round(pb.lines[0][0].y, 1)
    before = chars(pdf)
    added = PARA.replace("pose des", "pose tres soignee et minutieuse des nouvelles")
    pdf.replace_text(0, pb, added)
    after = chars(pdf)
    assert {c for c in before if c[2] < 290 or c[2] > 500} <= after  # autres blocs immobiles
    nb = para_block(pdf)
    assert "".join(c for c, _ in pdf.paragraphs(nb)[0]) == added
    assert len(nb.lines) >= n_lines  # les mots ont glissé sur les lignes suivantes
    right = max(c.bbox.x1 for line in nb.lines for c in line if c.c.strip())
    assert right <= 402  # aucune ligne ne dépasse la marge du paragraphe
    assert round(nb.lines[0][0].y, 1) == first_line_y
    assert "Paragraphe suivant intact" in pdf.page_text(0)


def test_lines_before_edit_do_not_move(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pb = para_block(pdf)
    first = {(c.c, round(c.x, 1), round(c.y, 1)) for c in pb.lines[0] if c.c.strip()}
    pdf.replace_text(0, pb, PARA.replace("toute la nuit", "toute la nuit du mardi au mercredi"))
    assert first <= chars(pdf)


def test_delete_words_pulls_next_line_up(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pb = para_block(pdf)
    shorter = PARA.replace("Les travaux se sont deroules sans incident malgre une meteo pluvieuse et ", "")
    pdf.replace_text(0, pb, shorter)
    nb = para_block(pdf)
    assert "".join(c for c, _ in pdf.paragraphs(nb)[0]) == shorter
    assert len(nb.lines) < len(pb.lines)


def test_selection_style_only(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    styles = list(b.styles)
    red_bold = len(styles)
    s0 = b.styles[b.lines[0][0].sid]
    styles.append(CStyle(s0.font, s0.flags, s0.size, (1, 0, 0), True, False, "sans"))
    para = pdf.paragraphs(b)[0]
    para = para[:8] + [(c, red_bold) for c, _ in para[8:10]] + para[10:]  # "le" en gras rouge
    pdf.edit_block(0, b, [para], styles)
    spans = [sp for bl in pdf.doc[0].get_text("dict")["blocks"] for l in bl.get("lines", [])
             for sp in l["spans"] if sp["origin"][1] == pytest.approx(100, abs=0.5)]
    red = "".join(sp["text"] for sp in spans if sp["color"] == 0xFF0000)
    black = "".join(sp["text"] for sp in spans if sp["color"] == 0)
    assert red.strip() == "le" and "Bonjour" in black and "monde" in black


def test_underline_and_highlight_roundtrip(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    styles = list(b.styles)
    s0 = b.styles[b.lines[0][0].sid]
    deco = len(styles)
    styles.append(CStyle(s0.font, s0.flags, s0.size, s0.color, s0.bold, s0.italic, s0.family,
                         underline=True, highlight=(1.0, 1.0, 0.0)))
    para = pdf.paragraphs(b)[0]
    para = para[:11] + [(c, deco) for c, _ in para[11:]]  # "monde" souligné + surligné
    pdf.edit_block(0, b, [para], styles)
    nb = pdf.block_at(0, (80, 95))
    st = {c.c: nb.styles[c.sid] for c in nb.lines[0] if c.c.strip()}
    assert st["m"].underline and st["m"].highlight is not None
    assert not st["B"].underline and st["B"].highlight is None
    # retirer le soulignement efface bien le trait
    para = [(c, nb.lines[0][0].sid) for c, _ in pdf.paragraphs(nb)[0]]
    pdf.edit_block(0, nb, [para], list(nb.styles))
    st = {c.c: pdf.block_at(0, (80, 95)).styles[c.sid] for c in pdf.block_at(0, (80, 95)).lines[0]}
    assert not st["m"].underline and st["m"].highlight is None


def test_find_and_replace_all_single_undo(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    hits = pdf.find("bloc")
    assert len(hits) == 2 and all(h[5] for h in hits)
    assert len(pdf.find("BLOC", case=True)) == 0
    assert pdf.replace_all("bloc", "paragraphe") == 2
    assert "Ligne une du paragraphe\nLigne deux du paragraphe" in pdf.page_text(0)
    assert len(pdf.history.undo_stack) == 1
    pdf.undo()
    assert "Ligne une du bloc" in pdf.page_text(0)


def test_undo_redo(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), "Autre")
    assert pdf.undo() and "Bonjour le monde" in pdf.page_text(0)
    assert pdf.redo() and pdf.block_at(0, (80, 95)).text == "Autre"
    assert not PdfDoc.open(pdf_path).undo()


def test_no_change_does_nothing(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = para_block(pdf)
    assert pdf.edit_block(0, b, pdf.paragraphs(b), list(b.styles)) is False
    assert not pdf.history.undo_stack


def test_move_block(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    pdf.edit_block(0, b, pdf.paragraphs(b), list(b.styles), offset=(100, 500))
    assert pdf.block_at(0, (80, 95)) is None
    assert pdf.block_at(0, (180, 595)).text == "Bonjour le monde"


def test_new_paragraph_and_delete_paragraph(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    pdf.replace_text(0, b, "Bonjour le monde\nNouvelle ligne")
    assert "Nouvelle ligne" in pdf.page_text(0)
    b = pdf.block_at(0, (80, 205))
    pdf.replace_text(0, b, "Ligne une du bloc")
    assert "Ligne deux" not in pdf.page_text(0)


def test_punctuation_and_apostrophes(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    txt = "L’école « test » – déjà… œuvre 20 € !"
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), txt)
    got = pdf.page_text(0)
    for piece in ("L’école", "« test »", "œuvre", "20 €"):
        assert piece in got
    assert "?" not in got


def test_fonts():
    assert "?" not in sanitize("a b", fitz.Font("helv"))
    for fam in ("sans", "serif", "mono"):
        assert system_font("", fam, True, False).font.has_glyph(ord("A"))
    faces = available_faces()
    assert faces  # au moins une police système (Arial sous Windows, Liberation sous Linux)
    key = faces[0][0]
    assert system_font("", "sans", False, False, key).face == key


def test_change_font_face(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    b = pdf.block_at(0, (80, 95))
    key = available_faces()[0][0]
    styles = list(b.styles)
    s0 = styles[b.lines[0][0].sid]
    import dataclasses
    styles.append(dataclasses.replace(s0, face=key))
    para = [(c, len(styles) - 1) for c, _ in pdf.paragraphs(b)[0]]
    pdf.edit_block(0, b, [para], styles)
    assert pdf.block_at(0, (80, 95)).text == "Bonjour le monde"


def test_add_text_and_overflow(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.add_text(1, fitz.Rect(72, 200, 300, 220), "Ajout", 12)
    assert "Ajout" in pdf.page_text(1)
    with pytest.raises(EditError):
        pdf.add_text(0, fitz.Rect(72, 600, 120, 615), "Beaucoup trop de texte pour cette boite", 12)
    pdf.add_text(0, fitz.Rect(72, 600, 160, 700), "Un texte qui passe a la ligne tout seul", 12)
    assert "seul" in pdf.page_text(0)


def test_erase_highlight_rect(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    assert pdf.highlight(0, fitz.Rect(60, 80, 300, 110))
    assert not pdf.highlight(0, fitz.Rect(400, 600, 500, 700))
    pdf.draw_rect(0, fitz.Rect(10, 10, 100, 50))
    pdf.erase(0, fitz.Rect(60, 80, 300, 110))
    assert "Bonjour" not in pdf.page_text(0)


def test_page_operations(pdf_path, tmp_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.reorder([1, 0, 2])
    assert "Page deux" in pdf.page_text(0)
    pdf.duplicate_page(0)
    assert pdf.page_count == 4
    pdf.delete_pages([3])
    assert pdf.page_count == 3
    assert pdf.insert_blank(0) == 1 and pdf.page_count == 4
    pdf.delete_pages([1])
    with pytest.raises(EditError):
        pdf.delete_pages([0, 1, 2])
    pdf.rotate_page(1)
    assert pdf.doc[1].rotation == 90
    with pytest.raises(EditError):
        pdf.add_text(1, fitz.Rect(10, 10, 100, 30), "x")
    assert pdf.merge(pdf_path) == 3 and pdf.page_count == 6
    out = tmp_path / "extrait.pdf"
    pdf.extract([0, 1], str(out))
    assert fitz.open(out).page_count == 2


def test_save_roundtrip_same_path(pdf_path):
    pdf = PdfDoc.open(pdf_path)
    pdf.replace_text(0, pdf.block_at(0, (80, 95)), "Sauvé")
    pdf.save()
    assert not pdf.dirty
    assert PdfDoc.open(pdf_path).block_at(0, (80, 95)).text == "Sauvé"


def test_realistic_sample(tmp_path):
    from tools.sample import make_sample
    pdf = PdfDoc.open(make_sample(str(tmp_path / "s.pdf")))
    blocks = pdf.text_blocks(0)
    paras = ["".join(c for c, _ in p) for b in blocks for p in pdf.paragraphs(b)]
    assert any(p.startswith("Le mardi 14 octobre") and p.endswith("constatée.") for p in paras)
    b = next(b for b in blocks if "mardi" in b.text)
    para = pdf.paragraphs(b)[0]
    text = "".join(c for c, _ in para)
    i = text.index("glissières")
    new = para[:i] + [(c, para[i][1]) for c in "nouvelles "] + para[i:]
    pdf.edit_block(0, b, [new], list(b.styles))
    paras = ["".join(c for c, _ in p) for b in pdf.text_blocks(0) for p in pdf.paragraphs(b)]
    assert any("pose des nouvelles glissières" in p and p.endswith("constatée.") for p in paras)
    assert any(p.startswith("Points à suivre") for p in paras)
