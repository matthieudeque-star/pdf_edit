"""Ouvre l'appli hors écran sur un PDF d'exemple et enregistre des captures (pour la CI)."""
import os
import sys
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.sample import make_sample  # noqa: E402

try:
    import pymupdf as fitz  # noqa: F401
except ImportError:
    import fitz  # noqa: F401
from PySide6.QtWidgets import QApplication  # noqa: E402

from pdfedit.ui import MainWindow  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else "shots"
os.makedirs(out, exist_ok=True)
pdf_path = make_sample(os.path.join(out, "exemple.pdf"))

# diagnostic des polices du PDF d'exemple
from pdfedit.core import PdfDoc  # noqa: E402

with open(os.path.join(out, "polices.txt"), "w", encoding="utf-8") as fh:
    d = PdfDoc.open(pdf_path)
    fh.write(repr(d.doc[0].get_fonts()) + "\n")
    for b in d.text_blocks(0):
        st = b.main_style
        fc = d.display_font(0, st)
        fh.write(f"{st.font!r} flags={st.flags} fam={st.family} -> {fc.label} emb={fc.original}\n")

app = QApplication.instance() or QApplication([])
win = MainWindow()
win.resize(1400, 900)
win.show()
win.open_path(pdf_path)
for _ in range(20):
    app.processEvents()


def shot(name):
    for _ in range(10):
        app.processEvents()
    win.grab().save(os.path.join(out, name))
    print("capture", name)


steps = getattr(win, "screenshot_steps", None)
try:
    shot("01_ouverture.png")
    if steps:
        for name, fn in steps():
            fn()
            shot(name)
except Exception:
    traceback.print_exc()
    shot("99_erreur.png")
    sys.exit(1)
