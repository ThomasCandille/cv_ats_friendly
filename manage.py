"""Gestion des accès.

    python manage.py add-user lea      # affiche le mot de passe généré (une seule fois)
    python manage.py reset-password lea  # nouveau mot de passe, l'historique est conservé
    python manage.py remove-user lea   # supprime l'accès ET tout l'historique de la personne
    python manage.py list-users
    python manage.py backup            # copie de la base dans backups/ (garde les 7 dernières)
"""
import sqlite3
import sys

from app import db


def main(args: list[str]) -> None:
    conn = db.connect()
    match args:
        case ["add-user", name]:
            try:
                password = db.add_user(conn, name)
            except sqlite3.IntegrityError:
                sys.exit(f"L'utilisateur « {name} » existe déjà.")
            print(f"Accès créé.\n  Identifiant : {name}\n  Mot de passe : {password}\n"
                  "Note-le maintenant : il ne sera plus affiché.")
        case ["reset-password", name]:
            password = db.reset_password(conn, name)
            if password is None:
                sys.exit(f"Aucun utilisateur « {name} ».")
            print(f"Nouveau mot de passe pour {name} : {password}\nNote-le maintenant : il ne sera plus affiché.")
        case ["remove-user", name]:
            with conn:
                deleted = conn.execute("DELETE FROM users WHERE name = ?", (name,)).rowcount
            print("Supprimé." if deleted else f"Aucun utilisateur « {name} ».")
        case ["backup"]:
            print(f"Sauvegarde créée : {db.backup(conn)}")
        case ["list-users"]:
            for row in conn.execute("SELECT name, (SELECT count(*) FROM analyses WHERE user_id = users.id) AS n "
                                    "FROM users ORDER BY name"):
                print(f"{row['name']}  ({row['n']} analyses)")
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
