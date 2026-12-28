# Chapitres de programme — conventions

Un fichier `.txt` par chapitre. Le nom du fichier (sans extension) devient le **titre du chapitre en base** :
c'est ce titre qu'il faut réutiliser à l'identique dans `set-chapitre-exercice`.

- Fichiers préfixés `transversal-` : chapitre injecté dans le contexte de **tous** les exercices du niveau
  (le préfixe est retiré du titre en base). À réserver à des contenus courts, car ils alourdissent tous les prompts.
- Les autres fichiers sont rattachables explicitement, exercice par exercice.
- L'`ordre` est attribué par ordre alphabétique des noms de fichiers lors de l'import.

## Charger en base

```bash
python cli/manage.py import-chapitres 2nd programme/2nde
python cli/manage.py list-chapitres
```

L'import est idempotent : modifier un `.txt` puis relancer la commande met le chapitre à jour.

## Rattacher un exercice à des chapitres

```bash
python cli/manage.py set-chapitre-exercice <slug-exercice> 2nd "Vecteurs du plan" "Colinéarité de vecteurs"
```

Sans rattachement explicite, une heuristique retient les chapitres dont les mots du titre (>= 4 caractères)
apparaissent dans le titre ou l'énoncé de l'exercice ; à défaut, le programme complet du niveau est injecté.
