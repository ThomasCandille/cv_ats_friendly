# CV ATS

Petite plateforme privée pour adapter un CV à une offre d'emploi afin de passer les filtres ATS, **sans rien inventer**.

## Fonctionnement

1. La personne se connecte avec l'identifiant et le mot de passe qu'on lui a donnés.
2. Elle remplit l'offre (entreprise, poste, description, mots-clés, lien) et ajoute son CV (PDF, .docx, .txt ou texte collé).
3. L'app calcule un **score** : la part des mots-clés de l'offre présents dans le CV (sans tenir compte des accents ni des majuscules). Sans mots-clés saisis, elle les devine dans la description, ce qui est moins fiable.
4. Elle génère un **prompt** à coller dans sa propre IA (Claude, ChatGPT, Le Chat…). Le prompt interdit d'inventer et impose de garder toutes les expériences ainsi qu'un format texte compatible ATS.
5. La personne recolle la réponse : l'app affiche le score avant → après, le CV réécrit et les mots-clés que l'IA n'a pas pu intégrer honnêtement.
6. Le CV réécrit se télécharge en **Word (.docx)** ou en **PDF**, sur une seule colonne et sans tableau, pour rester lisible par les ATS.
7. Un second prompt rédige une **lettre de motivation** à partir du CV, avec les mêmes règles : rien d'inventé. Elle se télécharge aussi en .docx ou en PDF.
8. La page **Mon profil** garde, pour chaque personne, ses motivations, ses points forts dits avec ses mots, son ton, un exemple de texte qu'elle a écrit et ce qu'elle veut éviter. Tout cela est ajouté aux prompts pour que le CV et la lettre lui ressemblent. Le profil change le ton, jamais les faits : les expériences viennent toujours uniquement du CV. Un champ « Pourquoi cette entreprise ? » par offre personnalise l'accroche de la lettre.
9. L'historique (offre, CV d'origine, CV réécrit, lettre) est visible par cette personne seulement et peut être supprimé entrée par entrée ou en totalité.

Par défaut, aucune IA n'est appelée côté serveur, donc il n'y a aucun coût. Avec une clé API Claude (voir plus bas), des boutons « avec Claude » font la même chose automatiquement. Le copier-coller reste disponible.

## Développement

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
SECRET_KEY=dev HTTPS_ONLY=0 .venv/bin/python manage.py add-user moi
SECRET_KEY=dev HTTPS_ONLY=0 .venv/bin/uvicorn app.main:app --reload
```

Sur GitHub, la CI (`.github/workflows/ci.yml`) lance automatiquement les tests et vérifie que l'image Docker démarre, à chaque pull request et à chaque fusion dans `main`. Ne fusionne une pull request que si ses vérifications sont vertes.

## Déploiement sur Coolify

1. Nouvelle ressource → depuis ce dépôt Git → build pack **Dockerfile**, port **8000**.
2. Variables d'environnement :
   - `SECRET_KEY` : une longue chaîne aléatoire (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`). Si elle change, tout le monde est déconnecté.
   - `HTTPS_ONLY=1` (valeur par défaut) : le cookie de session n'est envoyé qu'en HTTPS.
3. **Stockage persistant** : ajouter un *Volume* (pas un dossier de l'hôte) monté sur `/data`. Sinon, les comptes et l'historique sont perdus à chaque déploiement. Un dossier de l'hôte appartient à root, et l'app, qui tourne sans privilèges, ne pourrait pas y écrire.
4. Domaine avec HTTPS (Let's Encrypt via Coolify).

## Sauvegardes

`python manage.py backup` copie la base dans `/data/backups/`, sans interrompre l'app, et garde les 7 dernières copies.

1. Dans Coolify → ressource → **Scheduled Tasks**, ajouter une tâche : commande `python manage.py backup`, fréquence `0 3 * * *` (tous les jours à 3 h).
2. Ces copies sont sur le même disque que la base : elles protègent d'une erreur ou d'une corruption, pas d'une panne du serveur. Pour cela, récupère de temps en temps un fichier de `/data/backups/` sur une autre machine (par exemple avec `docker cp` puis `scp`).

Pour restaurer : arrêter l'app, remplacer `/data/app.db` par la copie choisie, redémarrer.

## Génération automatique avec Claude (facultatif)

Sans clé, l'app fonctionne en copier-coller. Avec une clé, deux boutons apparaissent : « Réécrire automatiquement avec Claude » et « Rédiger la lettre avec Claude ».

1. Créer une clé API sur [console.anthropic.com](https://console.anthropic.com). Les crédits sont **prépayés** : sans recharge automatique, la dépense ne peut pas dépasser le montant chargé.
2. Ajouter dans Coolify la variable `ANTHROPIC_API_KEY`, puis redéployer.
3. Facultatif : `ANTHROPIC_MODEL` pour changer de modèle. Le modèle par défaut est `claude-opus-5-5` (environ 0,05 à 0,10 $ par CV ou par lettre). `claude-sonnet-5-5` coûte à peu près moitié moins.

Si le modèle refuse une demande par erreur, l'API relance automatiquement sur un modèle de secours (« fallback »).

⚠️ Avec la clé, le texte du CV et de l'offre est envoyé à l'API d'Anthropic. Préviens tes amis.

## Gérer les accès

Dans le terminal du conteneur (Coolify → ressource → Terminal) :

```bash
python manage.py add-user lea       # affiche le mot de passe une seule fois
python manage.py list-users
python manage.py reset-password lea # nouveau mot de passe, historique conservé
python manage.py remove-user lea    # supprime l'accès et tout son historique
python manage.py backup             # sauvegarde manuelle
```

Supprimer un accès ou réinitialiser un mot de passe déconnecte immédiatement les sessions ouvertes de la personne.

## Données

Une seule base SQLite (`/data/app.db`) : identifiants avec mots de passe hachés (scrypt) et historique des analyses. Rien d'autre n'est collecté. Les colonnes ajoutées depuis la V1 sont créées automatiquement au démarrage, sans perte de données.
