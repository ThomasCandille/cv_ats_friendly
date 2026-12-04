# CV ATS

Petite plateforme privée pour adapter un CV à une offre d'emploi afin de passer les filtres ATS, **sans rien inventer**.

## Fonctionnement (V1)

1. La personne se connecte avec l'identifiant et le mot de passe qu'on lui a donnés.
2. Elle remplit l'offre (entreprise, poste, description, mots-clés, lien) et ajoute son CV (PDF, .docx, .txt ou texte collé).
3. L'app calcule un **score** : la part des mots-clés de l'offre présents dans le CV (sans tenir compte des accents ni des majuscules). Sans mots-clés saisis, elle les devine dans la description, ce qui est moins fiable.
4. Elle génère un **prompt** à coller dans sa propre IA (Claude, ChatGPT, Le Chat…). Le prompt interdit d'inventer et impose de garder toutes les expériences ainsi qu'un format texte compatible ATS.
5. La personne recolle la réponse : l'app affiche le score avant → après, le CV réécrit et les mots-clés que l'IA n'a pas pu intégrer honnêtement.
6. L'historique (offre, CV d'origine, CV réécrit) est visible par cette personne seulement et peut être supprimé entrée par entrée ou en totalité.

Aucun appel à une IA côté serveur, donc aucun coût. L'appel à l'API Claude remplacera plus tard le copier-coller, au niveau de `core.build_prompt`.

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

## Gérer les accès

Dans le terminal du conteneur (Coolify → ressource → Terminal) :

```bash
python manage.py add-user lea       # affiche le mot de passe une seule fois
python manage.py list-users
python manage.py reset-password lea # nouveau mot de passe, historique conservé
python manage.py remove-user lea    # supprime l'accès et tout son historique
```

## Données

Une seule base SQLite (`/data/app.db`) : identifiants avec mots de passe hachés (scrypt) et historique des analyses. Rien d'autre n'est collecté.
