"""Modifications aléatoires répétées (insertions / suppressions de mots) sur un compte rendu réaliste :
le texte obtenu doit toujours être exactement celui attendu, et rien d'autre ne doit bouger."""
import random

import pytest

pytest.importorskip("pymupdf", reason="PyMuPDF requis")

from pdfedit.core import PdfDoc  # noqa: E402
from tools.sample import make_sample  # noqa: E402

WORDS = ["chantier", "béton", "l’équipe", "« balisage »", "PR 120", "nuit", "très", "et", "a", "glissières"]


def paras(pdf):
    return ["".join(c for c, _ in p) for b in pdf.text_blocks(0) for p in pdf.paragraphs(b)]


@pytest.mark.parametrize("seed", [1, 4, 9, 15, 23])
def test_random_edits(tmp_path, seed):
    rnd = random.Random(seed)
    pdf = PdfDoc.open(make_sample(str(tmp_path / "f.pdf")))
    for step in range(30):
        blocks = pdf.text_blocks(0)
        expected = paras(pdf)
        bi = rnd.randrange(len(blocks))
        b = blocks[bi]
        ui = rnd.randrange(len(b.units))
        ps = pdf.paragraphs(b)
        para = ps[ui]
        text = "".join(c for c, _ in para)
        sp = [i for i, c in enumerate(text) if c == " "] or [len(text)]
        if rnd.random() < 0.66 or len(sp) < 3:
            i = rnd.choice(sp + [0])
            w = rnd.choice(WORDS)
            ins = (w + " ") if i == 0 else (" " + w)
            new = para[:i] + [(c, para[max(0, i - 1)][1]) for c in ins] + para[i:]
        else:
            a = rnd.randrange(len(sp) - 1)
            new = para[:sp[a]] + para[sp[a + 1]:]
        ps[ui] = new
        expected[sum(len(x.units) for x in blocks[:bi]) + ui] = "".join(c for c, _ in new)
        others = {(c.c, round(c.x, 1), round(c.y, 1)) for x in blocks if x is not b
                  for line in x.lines for c in line if c.c.strip()}
        pdf.edit_block(0, b, ps, list(b.styles))
        if pdf.warning:  # paragraphe qui chevauche le suivant : signalé à l'utilisateur, on s'arrête
            break
        now = {(c.c, round(c.x, 1), round(c.y, 1)) for x in pdf.text_blocks(0)
               for line in x.lines for c in line if c.c.strip()}
        assert others <= now, f"étape {step} : du texte hors du paragraphe a bougé"
        assert paras(pdf) == expected, f"étape {step}"
