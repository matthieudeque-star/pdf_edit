# PDF Édit

Éditeur PDF graphique pour PC (Windows / macOS / Linux), en Python : **PySide6** pour l'interface, **PyMuPDF** pour le moteur PDF.

## Installation

Prérequis : Python 3.10 ou plus récent.

- **Windows** : double-clic sur `lancer.bat`. Au premier lancement, il demande l'identifiant et le mot de passe du proxy (non enregistrés), installe les dépendances via le proxy, puis démarre l'appli. Les lancements suivants sont directs. Pour forcer une réinstallation, supprimez le dossier `.venv`.
- **Autres / manuel** :
  ```bash
  pip install -r requirements.txt
  python run.py [fichier.pdf]
  ```

## Utilisation

| Outil | Raccourci | Ce que ça fait |
|---|---|---|
| Éditer le texte | Ctrl+1 | Cliquer un bloc de texte → modifier → clic ailleurs ou Ctrl+Entrée pour valider (Échap annule). Police, taille et couleur d'origine conservées. |
| Ajouter du texte | Ctrl+2 | Clic sur la page ; police / taille / gras / italique / couleur dans la barre d'options. |
| Surligner | Ctrl+3 | Glisser sur le texte. |
| Rectangle | Ctrl+4 | Glisser pour dessiner. |
| Gomme | Ctrl+5 | Glisser : le texte sous la zone est réellement supprimé. |
| Image | Ctrl+6 | Glisser la zone, choisir l'image. |

Autres : Ctrl+O / Ctrl+S / Ctrl+Shift+S, Ctrl+Z / Ctrl+Y (annuler / rétablir), Ctrl+molette ou Ctrl+= / Ctrl+- (zoom), Ctrl+0 (ajuster à la largeur), Ctrl+F puis F3 / Maj+F3 (recherche), glisser-déposer d'un PDF dans la fenêtre.

Pages (panneau de gauche) : glisser les miniatures pour réordonner, pivoter, dupliquer, supprimer, extraire, fusionner un autre PDF.

## Fluidité

Rendu uniquement des pages visibles, cache de 14 pages, préchargement des pages voisines, rendu adapté aux écrans HiDPI, miniatures générées en arrière-plan par petits lots.

## Limites connues (honnêtes)

Un PDF ne contient pas de paragraphes, seulement des caractères positionnés : l'édition se fait **par bloc de texte**.

- Le texte modifié est réinséré avec la police d'origine si une police système équivalente est trouvée (Arial, Calibri, Times New Roman, Verdana, Georgia, Courier New, Segoe UI, Tahoma), sinon avec Helvetica / Times / Courier. Le rendu peut donc différer légèrement de l'original.
- Les caractères absents de la police de remplacement s'affichent « ? ».
- Les paragraphes sont reflués dans leur bloc ; si le texte est plus long, il est réduit jusqu'à 15 % puis le bloc s'étend vers le bas (il peut alors chevaucher le contenu dessous).
- PDF scannés (images) : pas d'OCR, utiliser « Ajouter du texte » ou la gomme.
- Texte, ajout de texte et images sur une page pivotée : refusé (remettre la page à 0°).
- Colonnes et tableaux complexes : chaque cellule/colonne est un bloc distinct.

## Tests

```bash
pip install pytest
python -m pytest
```

## Créer un .exe (Windows)

```bash
pip install pyinstaller
pyinstaller --noconsole --onefile --name PDFEdit run.py
```
Résultat dans `dist/PDFEdit.exe`.
