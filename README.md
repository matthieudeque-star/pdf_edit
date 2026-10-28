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
| Éditer le texte | Ctrl+1 | Les blocs de texte sont entourés en pointillés. Cliquer un bloc ouvre l'éditeur : chaque caractère garde sa police, sa taille et sa couleur. **Seul ce que vous modifiez change dans le PDF** : le reste de la ligne, les autres lignes et la mise en page ne bougent pas. Gras (G), italique (I), couleur et taille s'appliquent **uniquement à la sélection** (surlignée en bleu), ou au texte tapé ensuite s'il n'y a pas de sélection. « ✥ Déplacer » déplace tout le bloc. ✓ / Ctrl+Entrée / clic ailleurs = valider, Échap = annuler. |
| Ajouter du texte | Ctrl+2 | Clic (boîte d'une ligne) ou glisser (boîte sur mesure), puis taper. Boîte redimensionnable (poignées) et déplaçable, retour à la ligne automatique, mise en forme sur la sélection comme ci-dessus. |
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

- Le texte modifié réutilise la **police intégrée au PDF** quand elle contient tous les caractères tapés (un PDF n'embarque souvent que les lettres déjà utilisées). Sinon, ou si on change le gras / l'italique, la police système équivalente est utilisée (Calibri, Arial, Times New Roman, Verdana, Georgia, Segoe UI, Courier New…), puis Arial / Times / Courier par défaut. La barre de la boîte indique laquelle.
- Les polices sont insérées en Unicode : apostrophes typographiques, guillemets « », tirets, points de suspension, espaces insécables, œ, € sont conservés. Un caractère vraiment absent de la police est remplacé par son équivalent le plus proche.
- Édition d'un bloc : chaque ligne reste à sa place, sans redistribution du paragraphe. Pour chaque ligne, seuls les caractères entre le premier et le dernier changement sont effacés et réécrits ; si la largeur change, la fin de la ligne est décalée d'autant (elle peut alors dépasser la marge, comme dans un PDF). Une ligne ajoutée (Entrée) se place sous le bloc avec le même interligne.
- Texte ajouté (Ctrl+2) : la boîte n'est jamais agrandie automatiquement ; si le texte déborde, elle passe au rouge et la validation est refusée tant qu'on ne l'a pas agrandie.
- Pendant la saisie, un texte trop petit à l'écran déclenche un zoom automatique, et un texte de couleur claire est affiché en foncé (sa vraie couleur est conservée dans le PDF).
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
