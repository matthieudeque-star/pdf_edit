import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
fitz = pytest.importorskip("pymupdf", reason="PyMuPDF requis")
pytest.importorskip("PySide6", reason="PySide6 requis")

from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from pdfedit.ui import MainWindow  # noqa: E402
from tools.sample import make_sample  # noqa: E402


@pytest.fixture
def win(tmp_path):
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w.resize(1300, 900)
    w.show()
    w.open_path(make_sample(str(tmp_path / "s.pdf")))
    app.processEvents()
    yield w
    if w.pdf:
        w.pdf.dirty = False  # évite la boîte « Enregistrer ? » à la fermeture
    w.find_dialog.hide()
    w.close()


def paras(win, pno=0):
    return ["".join(c for c, _ in p) for b in win.pdf.text_blocks(pno) for p in win.pdf.paragraphs(b)]


def test_open_render(win):
    assert win.pdf.page_count == 2 and win.thumbs.count() == 2
    win.canvas.grab()
    assert len(win.canvas.cache) >= 1
    assert win.ribbon.count() == 5


def test_click_type_commit(win):
    c = win.canvas
    hit = win.pdf.find("glissières")[0]
    r = hit[5][0]
    assert c.edit_at(0, (r.x0 + 0.5, (r.y0 + r.y1) / 2))
    fr = c.frame
    assert fr is not None and fr.mode == "block"
    # le curseur est placé là où on a cliqué (au début de « glissières »)
    text = fr.edit.toPlainText()
    pos = fr.edit.textCursor().position()
    assert text[pos:pos + 10] == "glissières" or text[pos - 1:pos + 9] == "glissières"
    cur = fr.edit.textCursor()
    cur.setPosition(text.index("glissières"))
    fr.edit.setTextCursor(cur)
    fr.edit.insertPlainText("nouvelles ")
    assert c.close_editor(True) and c.frame is None
    assert any("des nouvelles glissières" in p and p.endswith("constatée.") for p in paras(win))
    assert any(p.startswith("Points à suivre") for p in paras(win))
    win.on_undo()
    assert not any("nouvelles" in p for p in paras(win))


def test_ribbon_formats_selection_only(win):
    c = win.canvas
    hit = win.pdf.find("mardi")[0]
    r = hit[5][0]
    c.edit_at(0, (r.x0 + 1, (r.y0 + r.y1) / 2))
    fr = c.frame
    text = fr.edit.toPlainText()
    i = text.index("mardi")
    cur = fr.edit.textCursor()
    cur.setPosition(i)
    cur.setPosition(i + 5, QTextCursor.MoveMode.KeepAnchor)
    fr.edit.setTextCursor(cur)
    win.fmt_toggle("underline")
    win.fmt(color=(1.0, 0.0, 0.0))
    sids = [sid for _, sid in fr.paragraphs()[0]]
    assert len(set(sids[i:i + 5])) == 1 and sids[i] != sids[0]
    st = fr.styles[sids[i]]
    assert st.underline and st.color == (1.0, 0.0, 0.0)
    assert win.actions["underline"].isChecked()
    assert c.close_editor(True)
    m = win.pdf.find("mardi")[0]
    b = win.pdf.text_blocks(0)[m[1]]
    from pdfedit.core import unit_flat
    seq, refs = unit_flat(b, b.units[m[2]])
    assert all(b.styles[sid].underline for _, sid in seq[m[3]:m[4]])
    assert not b.styles[seq[0][1]].underline


def test_text_box_and_find_replace(win):
    c = win.canvas
    c.new_text_box(1, fitz.Rect(60, 700, 400, 730))
    c.frame.edit.insertPlainText("Signature du chef de chantier")
    assert c.close_editor(True)
    assert "Signature du chef de chantier" in win.pdf.page_text(1)
    win.find_dialog.open_for(True)
    win.find_dialog.find.setText("PR")
    assert len(win.find_dialog.matches) >= 4
    win.find_dialog.repl.setText("point de repère")
    win.find_dialog.replace_all()
    assert "point de repère 115" in win.pdf.page_text(0)
