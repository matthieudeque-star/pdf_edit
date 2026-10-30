"""PDF d'exemple réaliste (paragraphes, styles mixtes, ponctuation) pour les tests et captures."""
try:
    import pymupdf as fitz
except ImportError:
    import fitz

HTML = """
<h1 style="font-family:sans-serif;color:#1f3864">Compte rendu de chantier n°12</h1>
<p style="font-family:sans-serif;font-size:11pt">Le <b>mardi 14 octobre</b>, l’équipe a terminé la pose des
glissières sur l’A7 (PR 112 à PR 118). Les travaux se sont déroulés « sans incident », malgré une
météo pluvieuse. La circulation a été basculée sur la voie de gauche de 21 h à 5 h ; aucune
remontée de file n’a été constatée.</p>
<p style="font-family:sans-serif;font-size:11pt">Points à suivre : <span style="color:#c00000">reprise
du marquage</span> au PR 115 – commande du béton pour le 20/10 – contrôle de l’éclairage du balisage.</p>
<p style="font-family:serif;font-size:11pt"><i>Conducteur de travaux : M. Déqué</i></p>
"""


def make_sample(path: str) -> str:
    doc = fitz.open()
    for i in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_htmlbox(fitz.Rect(60, 60, 535, 760), HTML.replace("n°12", f"n°{12 + i}"))
    doc.save(path)
    return path
