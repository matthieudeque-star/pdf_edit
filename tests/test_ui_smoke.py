import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
fitz = pytest.importorskip("pymupdf", reason="PyMuPDF requis")
pytest.importorskip("PySide6", reason="PySide6 requis")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pdfedit.ui import MainWindow  # noqa: E402


def test_open_render_and_edit(tmp_path):
    doc = fitz.open()
    for i in range(3):
        doc.new_page().insert_text((72, 100), f"Page {i + 1} Bonjour", fontsize=14)
    path = tmp_path / "t.pdf"
    doc.save(path)

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()
    win.open_path(str(path))
    app.processEvents()

    assert win.pdf.page_count == 3 and win.thumbs.count() == 3
    win.canvas.grab()  # force un rendu complet
    assert len(win.canvas.cache) >= 1

    block = win.pdf.block_at(0, (80, 95))
    win.pdf.replace_text(0, block, "Modifié")
    win.on_edited()
    win.canvas.grab()
    assert "Modifié" in win.pdf.doc[0].get_text()

    # boîte d'écriture : ouverture, déplacement, validation
    win.canvas.tool = "edit"
    block = win.pdf.block_at(1, (80, 95))
    win.canvas._edit_block(1, block)
    fr = win.canvas.frame
    assert fr is not None and fr.bar.isVisible()
    # sélection du mot "Bonjour" puis gras : seul ce mot change de style
    cur = fr.edit.textCursor()
    cur.setPosition(7)
    cur.setPosition(14, cur.MoveMode.KeepAnchor)
    fr.edit.setTextCursor(cur)
    fr.restyle(bold=True)
    sids = [sid for _, sid in fr.lines()[0]]
    assert len(set(sids[7:14])) == 1 and sids[7] != sids[0]
    assert win.canvas.close_editor(True) and win.canvas.frame is None
    assert "Page 2 Bonjour" in win.pdf.doc[1].get_text()

    win.canvas.set_zoom(2.0)
    win.on_undo()
    win.on_undo()
    assert "Bonjour" in win.pdf.doc[0].get_text()
    win.pdf.dirty = False  # évite la boîte « Enregistrer ? » à la fermeture
    win.close()
