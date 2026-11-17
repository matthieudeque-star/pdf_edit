# PDF Édit

Éditeur PDF graphique pour PC (Windows / macOS / Linux), en Python : **PySide6** pour l'interface, **PyMuPDF** pour le moteur PDF.

## Installation

Prérequis : Python 3.10 ou plus récent.

- **Windows** : double-clic sur `lancer.bat`. Au premier lancement, il installe les dépendances par connexion directe ; si ça ne passe pas (réseau d'entreprise), il demande l'adresse du proxy (Entrée = celle d'Aximum), l'identifiant et le mot de passe (non enregistrés) et réessaie par le proxy. Les lancements suivants sont directs. En cas de souci, `lancer.bat debug` garde la fenêtre ouverte et affiche les erreurs. Pour forcer une réinstallation, supprimez le dossier `.venv`.
- **Autres / manuel** :
  ```bash
  pip install -r requirements.txt
  python run.py [fichier.pdf]
  ```

## Utilisation (comme dans Word)

**Modifier du texte** : cliquez dans n'importe quel texte. Un éditeur se pose exactement sur le paragraphe (même police, taille, interligne, retrait et largeur) et le curseur se place là où vous avez cliqué. Tapez, effacez, sélectionnez comme dans Word. Clic en dehors = valider, Échap = annuler.

- Seul le paragraphe modifié change. Si une ligne devient trop longue, les mots glissent sur les lignes suivantes (ou remontent si vous supprimez du texte), exactement comme Word, mais uniquement dans ce paragraphe : les lignes avant votre modification et le reste de la page ne bougent pas.
- Entrée crée un nouveau paragraphe, placé sous le précédent.
- « ✥ Déplacer » (en haut à droite de l'éditeur) déplace tout le bloc.

**Ruban**

| Onglet | Contenu |
|---|---|
| Fichier | Nouveau, Ouvrir, Enregistrer, Enregistrer sous |
| Accueil | Coller / Couper / Copier · Police, taille, A⁺ / A⁻, **G** *I* <u>S</u>, couleur de police, surbrillance · Rechercher, Remplacer |
| Insertion | Zone de texte, Image, Rectangle, Surligneur, Gomme |
| Pages | Pivoter, Dupliquer, Page blanche, Supprimer, Fusionner un PDF, Extraire |
| Affichage | Zoom, 100 %, Largeur de page, Page entière, afficher les zones de texte |

La mise en forme s'applique à la **sélection** (ou au texte que vous tapez ensuite). Le ruban affiche toujours le style du texte sous le curseur.

**Raccourcis** : Ctrl+G (ou Ctrl+B) gras, Ctrl+I italique, Ctrl+U souligné, Ctrl+Maj+> / Ctrl+< taille, Ctrl+F rechercher, Ctrl+H remplacer, Ctrl+Z / Ctrl+Y (pendant la saisie : annule la frappe), Ctrl+S, F12 enregistrer sous, Ctrl+N, Ctrl+O, Ctrl+molette zoom. Double-clic dans une zone vide = nouvelle zone de texte.

**Pages** : panneau Navigation à gauche, glisser les miniatures pour réordonner, clic droit pour les actions.

## Fluidité

Rendu uniquement des pages visibles, cache de 14 pages, préchargement des pages voisines, rendu adapté aux écrans HiDPI, miniatures générées en arrière-plan par petits lots.

## Limites connues

Un PDF ne contient pas de paragraphes, seulement des caractères positionnés : PDF Édit les reconstitue d'après leur position.

- Polices : le texte réécrit utilise la police installée sur le PC qui correspond à celle du PDF (Calibri, Arial, Times New Roman…). Pour un PDF fait avec Word, c'est la même police, donc le résultat est identique. Les polices intégrées aux PDF ne sont jamais réutilisées pour écrire : elles sont souvent partielles et donnent des lettres fausses. La liste du ruban montre les polices installées utilisables.
- Les lignes réorganisées sont écrites alignées à gauche (un paragraphe justifié perd la justification sur les lignes modifiées).
- Si un paragraphe gagne une ligne, elle s'ajoute dessous ; le contenu situé plus bas sur la page n'est pas poussé. Si les textes se touchent, un avertissement s'affiche en bas de la fenêtre (Ctrl+Z pour annuler).
- Tableaux et colonnes : chaque ligne est éditée en place, sans retour à la ligne.
- PDF scannés (images) : pas d'OCR. Texte vertical ou incliné et pages pivotées : non éditables.

## Tests

```bash
pip install pytest
python -m pytest
```

Un test « aléatoire » enchaîne des centaines d'ajouts / suppressions de mots et vérifie que le texte est exactement celui attendu et que rien d'autre ne bouge. Les tests tournent aussi automatiquement sur GitHub (Windows et Linux) à chaque modification, avec des captures d'écran de l'appli publiées sur les branches `ci-Windows` et `ci-Linux`.

## Créer un .exe (Windows)

```bash
pip install pyinstaller
pyinstaller --noconsole --onefile --name PDFEdit run.py
```
Résultat dans `dist/PDFEdit.exe`.
