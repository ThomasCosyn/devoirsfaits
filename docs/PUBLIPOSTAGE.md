# Envoi personnalisé d'emails aux élèves

`cli/mail_merge.py` prépare un message différent par élève à partir d'un CSV resté sur votre ordinateur. Il peut créer des brouillons `.eml` pour Thunderbird ou envoyer les messages par SMTP depuis votre adresse `monlycee.net`.

Le script utilise uniquement la bibliothèque standard Python. Il n'envoie aucune donnée à Mistral ou à GitHub.

## Garde-fous

- Un seul destinataire par message, sans copie cachée à toute la classe.
- Une pièce jointe ne peut pas être attribuée à plusieurs élèves : le PDF complet de la classe est ainsi refusé.
- Aucun mot de passe affiché dans l'aperçu ou les journaux.
- Le mot de passe est interdit dans le sujet.
- Le CSV et le dossier de brouillons doivent être **hors du repo**.
- Sans option, le script fait seulement un aperçu.
- L'envoi SMTP demande de taper `ENVOYER` après l'aperçu.
- En cas d'erreur SMTP, le script s'arrête au lieu de renvoyer automatiquement les messages déjà partis.

Ne committez jamais le CSV réel, les PDF personnalisés ou les fichiers `.eml` générés : ils contiennent des données personnelles et potentiellement des mots de passe.

## 1. Préparer le CSV localement

Enregistrez un fichier UTF-8 hors du repo, par exemple dans `~/MailMerge/dm-3/destinataires.csv`. Les séparateurs virgule et point-virgule sont acceptés.

```csv
prenom,nom,login,password,email,attachment
Alice,Durand,alice.d,MOT_DE_PASSE_FICTIF,alice.durand@example.org,dm-alice.pdf
Bob,Martin,bob.m,MOT_DE_PASSE_FICTIF,bob.martin@example.org,dm-bob.pdf
```

Colonnes obligatoires :

- `prenom` ;
- `nom` ;
- `login` ou `identifiant` ;
- `password`, `mot_de_passe` ou `motdepasse`.

Colonnes facultatives :

- `email`, `mail` ou `adresse_email` ;
- `attachment`, `piece_jointe` ou `pdf` : chemin du PDF individuel, différent pour chaque élève. Un chemin relatif est résolu par rapport au dossier du CSV. Le script refuse une même pièce jointe partagée par plusieurs lignes.

Les en-têtes accentués comme `Prénom`, `Mot de passe` et `Pièce jointe` sont reconnus. Les doublons de login ou d'email, les lignes incomplètes et les pièces jointes absentes interrompent le traitement.

### Reconstituer les adresses absentes

Si la colonne `email` est vide, il faut fournir explicitement le modèle avec `--email-template`. Par exemple, **uniquement si cette règle est confirmée par votre établissement** :

```bash
--email-template '$prenom.$nom@monlycee.net'
```

La conversion automatique met en minuscules et retire les accents et les apostrophes. Dans le prénom, les espaces sont remplacés par des tirets. Dans le nom, les parties séparées par des espaces, des tirets ou des underscores sont concaténées sans séparateur, selon la règle confirmée `prenom.nom1nom2...@monlycee.net`. Par exemple, le nom fictif `DUPONT DURAND` devient `dupontdurand`. Pour les exceptions, renseignez l'adresse exacte dans la colonne `email` : elle est prioritaire. Vérifiez toujours le résultat dans l'aperçu avant tout envoi.

## 2. Préparer le sujet et le corps

Créez par exemple `~/MailMerge/dm-3/message.txt`, lui aussi hors du repo :

```text
Bonjour $prenom,

Voici ton DM n°3 en pièce jointe.

Pour utiliser l'application exo :
$url

Identifiant : $login
Mot de passe : $password

Merci de ne partager ces identifiants avec personne.

Bon travail,
Thomas
```

Variables disponibles : `$prenom`, `$nom`, `$login`, `$password`, `$email`. Des variables supplémentaires se passent avec `--var 'cle=valeur'`, puis s'utilisent sous la forme `$cle`.

Le sujet ne doit pas contenir le mot de passe. Préférez un sujet comme `DM n°3 — documents et accès exo`.

## 3. Vérifier l'aperçu

Depuis la racine du repo :

```bash
python3 cli/mail_merge.py \
  --csv "$HOME/MailMerge/dm-3/destinataires.csv" \
  --sender thomas.cosyn@monlycee.net \
  --sender-name 'Thomas Cosyn' \
  --subject 'DM n°3 — documents et accès exo' \
  --body-file "$HOME/MailMerge/dm-3/message.txt" \
  --email-template '$prenom.$nom@monlycee.net' \
  --var 'url=https://exo.goossaertcosyn.fr'
```

Cette commande ne crée rien et n'envoie rien. Elle affiche les noms, adresses, logins et noms des pièces jointes, mais pas les mots de passe. Supprimez `--email-template` si toutes les adresses sont déjà dans le CSV.

L'option `--limit 1` limite la génération au premier message, tout en validant l'ensemble du CSV. Pour un test SMTP réel, utilisez une ligne contenant **votre propre adresse**, pas celle d'un élève.

## 4. Créer des brouillons pour Thunderbird

Ajoutez à la commande précédente :

```bash
--output-dir "$HOME/MailMerge/dm-3/brouillons"
```

Le dossier doit être hors du repo et vide. Le script y crée `001.eml`, `002.eml`, etc., avec l'en-tête `X-Unsent: 1`. Ouvrez les fichiers avec Thunderbird pour vérifier le message et la pièce jointe avant envoi. L'import direct dans le dossier « Brouillons » dépend de la configuration de Thunderbird ; les fichiers peuvent aussi être ouverts individuellement.

Cette solution reste utile si le fournisseur de messagerie impose OAuth2 ou ne permet pas l'authentification SMTP par mot de passe.

## 5. Envoyer automatiquement par SMTP

Dans Thunderbird, ouvrez **Paramètres des comptes → Serveur sortant (SMTP)** et relevez le nom du serveur, le port, la méthode de chiffrement et le nom d'utilisateur. Le webmail seul ne donne pas ces paramètres.

Ajoutez ensuite les options SMTP à la commande de l'étape 3 :

```bash
--send \
--smtp-host smtp.example.org \
--smtp-port 587 \
--smtp-user thomas.cosyn@monlycee.net
```

Remplacez `smtp.example.org` par le véritable serveur indiqué dans Thunderbird. Le port 587 utilise STARTTLS par défaut. Pour du SSL direct, souvent sur le port 465 :

```bash
--send --smtp-host smtp.example.org --smtp-port 465 --smtp-ssl
```

Après l'aperçu, tapez `ENVOYER`. Le mot de passe SMTP est alors demandé avec une saisie invisible ; il n'est ni stocké ni journalisé. L'adresse dans `--sender` est utilisée dans l'en-tête `From` et comme expéditeur SMTP.

## Recommandation pour les identifiants

L'envoi d'un mot de passe par email comporte un risque. Envoyez uniquement le PDF ou le message de l'élève concerné, jamais le PDF complet de la classe, et demandez aux élèves de changer leur mot de passe initial. En cas de doute sur une adresse, corrigez le CSV local avant de relancer l'aperçu.
