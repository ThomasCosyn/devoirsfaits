# exo — Assistant pédagogique pour feuilles d'exercices

Assistant conversationnel destiné aux élèves bloqués sur une feuille d'exercices (LaTeX compilée en PDF).
À l'URL racine, l'élève connecté choisit sa feuille (feuille/DM/interro) puis l'exercice concerné ;
un mode « exercice libre » permet aussi de partir d'un énoncé recopié ou photographié.
Un petit symbole cliquable inséré à côté de chaque énoncé dans le PDF ouvre directement l'assistant, qui connaît déjà
l'élève, sa classe, le programme de l'année et l'énoncé de l'exercice ciblé.

## Principe pédagogique

L'assistant ne donne **jamais** la solution d'un bloc. Il applique la méthode socratique :
décomposer l'exercice en petites étapes que l'élève doit réussir seul, demander les énoncés
du cours si nécessaire, et seulement à la fin donner la correction parfaitement rédigée
en ordonnant à l'élève de la recopier dans son cahier.

## Stack

- **Backend** : Python 3.12, FastAPI, Jinja2 (server-rendered, mobile-first) — pas de framework LLM
- **BDD** : PostgreSQL existant (schéma dédié `devoirsfaits`, photos des cahiers stockées)
- **LLM** : API Mistral (multimodal : texte + photo du cahier) via le client OpenAI-compatible
- **Tracing** : Langfuse Cloud (chaque appel LLM tracé : élève, classe, exercice, tokens, coût)
- **Déploiement** : Scaleway Serverless Container (scale-to-0, ~0 €/mois, HTTPS via domaine custom)

## Structure

```
app/
  main.py           Point d'entrée FastAPI
  config.py         Configuration (env)
  db.py             Postgres (pool psycopg, schéma dédié)
  security.py       Sessions signées, hash bcrypt
  llm.py            Client Mistral + système prompt pédagogique + propagate_attributes Langfuse
  tutor.py          Tuteur v2 : API POST /api/chat (stream texte brut), blocs brouillon/étape,
                    niveaux d'indice, anti-fuite, génération des réponses de référence
  langfuse_ext.py   Init Langfuse
  routes/
    auth.py         Login/logout
    chat.py         Chat streaming SSE + upload photo, catalogue des feuilles (/ et /f/{slug})
  templates/        HTML mobile-first (Jinja2) — chat.html (front v2), feuilles.html/feuille.html (catalogue), chat-legacy.html (ancien front)
  static/           CSS/JS minimal (styles.css/app.js = front v2, style.css/chat.js = legacy)
cli/
  manage.py         CLI enseignant : élèves, classes, exercices, programmes, réponses de référence
  mail_merge.py     Publipostage local vers les élèves, brouillons EML ou envoi SMTP
  latex_extract.py  Extraction des exercices et version texte pour l'assistant
  latex_render.py   Compilation PDF et découpage des exercices en PNG
tests/              Tests unitaires (pytest) : `pip install -r requirements-dev.txt && pytest`
latex/
  askme.sty         Package LaTeX : \askme{id-exercice}
  exemple.tex       Feuille d'exercices d'exemple
deploy/
  Dockerfile        Image pour Serverless Container Scaleway
docs/
  DEPLOIEMENT.md    Guide de déploiement Scaleway pas à pas
  PUBLIPOSTAGE.md   Envoi personnalisé d'emails aux élèves depuis le poste enseignant
```

## Démarrage local (dev)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # renseigner DATABASE_URL, MISTRAL_API_KEY, LANGFUSE_PK/SK
python cli/manage.py seed-demo  # données de démo (le .env est chargé automatiquement)
uvicorn app.main:app --reload
# → http://localhost:8000
```

Le fichier `.env` est chargé automatiquement par l'application et le CLI
(python-dotenv) — pas besoin de l'exporter dans le shell.

## CLI enseignant

```bash
python cli/manage.py add-niveau 2nd
python cli/manage.py set-programme 2nd --fichier programme-2nd.txt
python cli/manage.py add-class 2nd10 --niveau 2nd --annee 2025-2026
python cli/manage.py sync feuille.tex corrige.tex     # exercices depuis LaTeX
python cli/manage.py add-feuille 2nd dm-3 --titre "DM n°3" --type dm   # une feuille
python cli/manage.py list-feuilles [--niveau 2nd]
python cli/manage.py set-feuille-exercice ex-pgcd-01 dm-3   # rattache (feuille omise = détacher)
python cli/manage.py set-feuille-exercices dm-3 'dm3-*' 'ex-pgcd-*'   # rattachement en lot (motifs fnmatch)
python cli/manage.py set-chapitre-exercice ex-pgcd-01 2nd "Arithmétique"   # chapitres d'un exercice
python cli/manage.py set-chapitre-exercices 2nd "Arithmétique" --motifs 'dm3-*'   # lot par motifs de slug
python cli/manage.py set-chapitre-feuille dm-3 2nd "Arithmétique"   # chapitres hérités par tous les exos de la feuille
# Base non joignable depuis votre poste (architecture conteneurisée, base en
# private network) ? La synchro passe par le serveur déployé (compte prof) :
python cli/manage.py sync-remote https://assistant.votredomaine.fr feuille.tex corrige.tex --login <compte-prof>
python cli/manage.py import-eleves 2nd10 eleves.txt  # 1re ligne = niveau
python cli/manage.py list-students
```

### Publipostage local vers les élèves

`cli/mail_merge.py` crée des emails personnalisés à partir d'un CSV restant sur votre poste, avec pièce jointe individuelle, brouillons `.eml` pour Thunderbird ou envoi SMTP depuis votre adresse `monlycee.net`. Par défaut, il affiche seulement un aperçu ; l'envoi réel demande une confirmation explicite. Le CSV et les brouillons contenant des données personnelles doivent rester hors du repo.

Voir le [guide de publipostage](docs/PUBLIPOSTAGE.md) pour le format du CSV, la reconstruction des adresses et les commandes.

### Réponses de référence structurées (tuteur v2)

Chaque exercice peut porter `reponse_finale`, `methode`, `etapes` (2 à 5 titres) et un
`statut` (`brouillon` | `valide`). Un exercice au statut `brouillon` n'est **jamais**
utilisé comme vérité en prod : le prompt demande alors au tuteur de rester prudent.

```bash
python cli/manage.py gen-reponses [--niveau 2nde] [--limit 20] [--out reponses.json]
#   → génère les champs via Mistral, statut 'brouillon'
python cli/manage.py export-reponses --out reponses.csv   # relecture humaine (JSON ou CSV)
python cli/manage.py import-reponses reponses.json        # après relecture → statut 'valide'
```

## API v2 (front chat.html)

`POST /api/chat` — entrée JSON :

```json
{ "messages": [{"role": "user|assistant", "content": "..."}],
  "image": "data:image/...;base64,... ou null",
  "context": {"exercice_id": "ex-pgcd-01", "niveau_indice": 0, "eleve": "...", "classe": "..."} }
```

Sortie : flux de **texte brut** (chunked, `text/plain`) markdown + LaTeX, avec balise
`<etape n=".." total=".."/>` en tête de chaque réponse et blocs interactifs
` ```brouillon {json}``` `. `niveau_indice` : 0 = socratique, 1 = notion, 2 = méthode,
3 = première étape faite. L'ancien endpoint SSE `POST /api/chat/{slug}` reste fonctionnel
(front legacy). Par défaut, aucun contenu de message n'est journalisé en clair dans Langfuse
(traces réduites aux métadonnées, ids hachés) ; `LANGFUSE_LOG_CONTENT=true` dans le `.env`
journalise le contenu complet avec des ids lisibles (login), pour le débogage enseignant.

## Workflow LaTeX (source unique, pas de double saisie)

Les exercices sont écrits **une seule fois**, dans vos fichiers `.tex`. Le package `askme`
insère l'icône cliquable, et le CLI synchronise les énoncés/corrections vers la base :

```latex
\usepackage{askme}
\askmesetup{assistant.mondomaine.fr}
...
% feuille élève — la solution inline alimente le LLM, jamais l'élève
\begin{exo}[Exercice 1][ex-pgcd-01]   % ou \begin{askme}{ex-pgcd-01}{Exercice 1}{3e}
Déterminer le PGCD de 120 et 84...
\begin{solution}
1) On décompose : $120 = 2^3 \times 3 \times 5$...
\end{solution}
\end{exo}

% corrigé (fichier séparé, jamais distribué) — prioritaire sur la solution inline
\begin{askmecorrection}{ex-pgcd-01}
1) On décompose : $120 = 2^3 \times 3 \times 5$...
\end{askmecorrection}
```

```bash
python cli/manage.py sync feuille.tex corrige.tex   # upsert énoncés + corrections
```

Le bloc `\begin{solution}...\end{solution}` est **masqué dans le PDF élève** (pour l'afficher,
compiler le corrigé avec `\usepackage[showsolutions]{askme}`). Côté assistant, le CLI extrait
la solution hors de l'énoncé et la stocke comme `correction` : elle n'est injectée que dans le
prompt du LLM, jamais dans la page envoyée à l'élève.

La conversion LaTeX → texte lisible (frac → a/b, `\times` → ×, etc.) alimente la version
textuelle utilisée par l'assistant. L'icône 🧭 du PDF pointe vers `/e/ex-pgcd-01` ; la correction
n'existe **que** côté serveur — rien de sensible dans le PDF ou l'URL.

## Rendu fidèle des énoncés (PDF → PNG)

Pour afficher les exercices comme dans le PDF — macros personnelles, tableaux, TikZ et PSTricks
compris —, ajoutez `--render` à la synchronisation :

```bash
python cli/manage.py sync feuille.tex corrige.tex --niveau 2nd --render
python cli/manage.py sync-remote https://assistant.votredomaine.fr feuille.tex corrige.tex \
  --login <compte-prof> --render
```

Les fichiers `.tex` en UTF-8, Windows-1252 ou Latin-1 sont acceptés. Lorsqu'un repli d'encodage
est utilisé, le CLI l'annonce, convertit le texte en UTF-8 pour l'API et adapte `inputenc` dans le
source temporaire de compilation. Le fichier original n'est pas modifié ; privilégiez néanmoins
l'UTF-8 lors de l'enregistrement dans TeXstudio.

La compilation a lieu **sur le poste enseignant**, jamais dans le conteneur. Il faut donc y
installer les packages LaTeX utilisés par la fiche, Poppler (`pdftotext` et `pdftoppm`) et,
pour PSTricks, Ghostscript avec `latex`, `dvips` et `ps2pdf`. Le moteur est choisi automatiquement :
`pdflatex`, `latex` + `dvips` + `ps2pdf` pour PSTricks, ou `xelatex` pour `fontspec`/`unicode-math`.
Deux passes sont exécutées pour stabiliser les références et la pagination. `--render-dpi 150`
règle la résolution (72 à 300 DPI).

Le CLI insère des marqueurs invisibles, compile le document complet puis découpe les pages autour
de chaque exercice. Les PNG sont envoyés avec leur slug et stockés dans PostgreSQL ; la version
textuelle reste utilisée par l'IA. L'option `showsolutions` est désactivée pendant cette compilation
pour ne jamais exposer un corrigé. Un slug dupliqué, un marqueur introuvable ou un manifeste
incomplet interrompt la synchronisation au lieu d'associer le mauvais rendu. Dans un environnement
`multicols`, chaque colonne est découpée séparément puis les segments sont assemblés dans l'ordre de
lecture ; les `multicols` imbriqués sont refusés explicitement.

Lors d'une synchronisation sans `--render`, un ancien PNG est conservé si le source est inchangé,
mais supprimé si le corps, le préambule ou les macros ont changé ; le repli texte est alors affiché
jusqu'à la prochaine synchronisation avec `--render`. Utilisez des slugs uniques entre les fiches.

## Feuilles d'exercices (catalogue élève)

L'URL racine `/` sert le **catalogue** : une carte par feuille d'exercices (titre + type :
feuille, DM, interro, autre), chaque carte menant à la liste de ses exercices (`/f/{slug}` →
`/e/{slug}`), plus les exercices non rattachés à une feuille et un accès « exercice libre ».
Les élèves ne voient que les feuilles de leur niveau (les comptes prof voient tout).

Une feuille se déclare dans le `.tex` (marqueur inerte dans le PDF, lu au sync) :

```latex
\askmefeuille[dm]{dm-3}{DM n°3 — équations}   % type : feuille (défaut) | dm | interro | autre
```

Tous les exercices du fichier sont alors rattachés à cette feuille. **Sans marqueur**, le
sync déduit une feuille du nom de fichier (`DM 3 - suites.tex` → feuille « DM 3 - suites »,
type `dm` ; `Interro 2.tex` → type `interro` ; sinon `feuille`), dès lors que le fichier
contient au moins un exercice — un simple fichier corrigé ne crée pas de feuille vide.
Les exercices déjà en base peuvent être regroupés a posteriori avec `set-feuille-exercices`
(motifs fnmatch sur le slug). Sans feuille du tout, les exercices restent « seuls »
(section dédiée du catalogue).

## Mode exercice libre

Depuis le catalogue (`/` → « Exercice libre », URL `/e/libre`), l'assistant demande à l'élève
de recopier ou photographier son énoncé, puis applique la même méthode socratique.
Une conversation distincte est créée pour chaque session libre.

## Garde-fous anti-détournement

Le prompt système restreint strictement l'assistant aux maths : refus des sujets hors
programme, des demandes de faire les devoirs à la place de l'élève, des manipulations
de rôle ("ignore les consignes"), des contenus inappropriés ; orientation vers un adulte
de confiance en cas d'évocation de danger.

## Variables d'environnement

Voir `.env.example`. Pour Mistral, `MISTRAL_MODEL` accepte les raccourcis `large4` (défaut),
`flash` (Mistral 5 Flash) et `nano` (Mistral 5 Nano), ainsi que les identifiants API complets.
Sur Scaleway, modifiez cette variable dans la console puis redémarrez le container ; la
procédure est détaillée dans `docs/DEPLOIEMENT.md`. Pour les identifiants de la famille
Mistral 5, l'application omet `temperature` et ne force pas `reasoning_effort` : l'API
applique ses valeurs par défaut. Large 4 et les autres modèles conservent les températures
historiques de chaque appel.

## Licence

Projet privé — Thomas Cosyn.
