"""SQLite : utilisateurs (mot de passe haché) et historique des analyses."""
import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    salt BLOB NOT NULL,
    password_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    company TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    cv_text TEXT NOT NULL DEFAULT '',
    rewritten_cv TEXT NOT NULL DEFAULT '',
    ai_notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    motivations TEXT NOT NULL DEFAULT '',
    strengths TEXT NOT NULL DEFAULT '',
    tone TEXT NOT NULL DEFAULT '',
    sample TEXT NOT NULL DEFAULT '',
    avoid TEXT NOT NULL DEFAULT ''
);
"""
PROFILE_FIELDS = ("motivations", "strengths", "tone", "sample", "avoid")
PROFILE_MAX_CHARS = 5000


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)  # une connexion par requête, jamais partagée
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    # Migration douce : ajoute les colonnes apparues après la V1 sur une base existante.
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(analyses)")}
    for column in ("cover_letter", "why_company"):
        if column not in columns:
            with conn:
                conn.execute(f"ALTER TABLE analyses ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    return conn


def get_profile(conn, user_id: int) -> dict:
    row = conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    return {f: (row[f] if row else "") for f in PROFILE_FIELDS}


def save_profile(conn, user_id: int, values: dict) -> None:
    clean = [values.get(f, "").strip()[:PROFILE_MAX_CHARS] for f in PROFILE_FIELDS]
    with conn:
        conn.execute(f"INSERT OR REPLACE INTO profiles (user_id, {', '.join(PROFILE_FIELDS)}) VALUES (?, ?, ?, ?, ?, ?)",
                     (user_id, *clean))


def database_path() -> Path:
    return Path(os.environ.get("DATABASE_PATH", "data/app.db"))


def backup(conn, keep: int = 7) -> Path:
    """Copie cohérente de la base (même pendant que l'app écrit) dans backups/, garde les `keep` dernières."""
    folder = database_path().parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target_path = folder / f"app-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    target = sqlite3.connect(target_path)
    with target:
        conn.backup(target)
    target.close()
    for old in sorted(folder.glob("app-*.db"))[:-keep]:
        old.unlink()
    return target_path


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def add_user(conn, name: str) -> str:
    password, salt = secrets.token_urlsafe(12), secrets.token_bytes(16)
    with conn:
        conn.execute("INSERT INTO users (name, salt, password_hash) VALUES (?, ?, ?)",
                     (name, salt, _hash(password, salt)))
    return password


def reset_password(conn, name: str) -> str | None:
    password, salt = secrets.token_urlsafe(12), secrets.token_bytes(16)
    with conn:
        updated = conn.execute("UPDATE users SET salt = ?, password_hash = ? WHERE name = ?",
                               (salt, _hash(password, salt), name)).rowcount
    return password if updated else None


def check_login(conn, name: str, password: str):
    row = conn.execute("SELECT id, salt, password_hash FROM users WHERE name = ?", (name,)).fetchone()
    if row and hmac.compare_digest(_hash(password, row["salt"]), row["password_hash"]):
        return row
    return None


def fingerprint(password_hash: bytes) -> str:
    """Empreinte stockée dans la session : change quand le mot de passe change, ce qui déconnecte l'ancienne session.
    Le cookie de session est signé mais lisible, donc on n'y met jamais le hash lui-même."""
    return hashlib.sha256(password_hash).hexdigest()[:16]
