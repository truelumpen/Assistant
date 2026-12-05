"""Per-user plugin state: on or off, and the encrypted credentials.

Credentials (OAuth tokens, bot chat ids) are encrypted with Fernet before they
touch the database, so a copied database file alone gives away no accounts.
They are only decrypted inside the tool that uses them; the model never sees them.
"""

import json

from cryptography.fernet import Fernet

from app.config import settings
from app.db import get_db


def _fernet() -> Fernet:
    if not settings.plugin_key:
        raise RuntimeError("PLUGIN_KEY is not set, so plugin credentials can't be stored.")
    return Fernet(settings.plugin_key.encode())


def encrypt(data: dict) -> str:
    return _fernet().encrypt(json.dumps(data).encode()).decode()


def decrypt(token: str) -> dict:
    return json.loads(_fernet().decrypt(token.encode()))


def states(user_id: int) -> dict[str, dict]:
    """plugin id -> {"enabled": bool, "connected": bool}, for plugins with a saved row."""
    with get_db() as db:
        rows = db.execute(
            "SELECT plugin_id, enabled, credentials FROM user_plugins WHERE user_id = ?", (user_id,)
        ).fetchall()
    return {
        r["plugin_id"]: {"enabled": bool(r["enabled"]), "connected": r["credentials"] is not None}
        for r in rows
    }


def set_enabled(user_id: int, plugin_id: str, enabled: bool) -> None:
    with get_db() as db:
        db.execute(
            """INSERT INTO user_plugins (user_id, plugin_id, enabled) VALUES (?, ?, ?)
               ON CONFLICT (user_id, plugin_id) DO UPDATE SET enabled = excluded.enabled""",
            (user_id, plugin_id, enabled),
        )


def save_credentials(user_id: int, plugin_id: str, credentials: dict) -> None:
    """Stores credentials and switches the plugin on: connecting means "I want to use it"."""
    with get_db() as db:
        db.execute(
            """INSERT INTO user_plugins (user_id, plugin_id, enabled, credentials) VALUES (?, ?, 1, ?)
               ON CONFLICT (user_id, plugin_id) DO UPDATE
               SET enabled = 1, credentials = excluded.credentials""",
            (user_id, plugin_id, encrypt(credentials)),
        )


def credentials(user_id: int, plugin_id: str) -> dict | None:
    with get_db() as db:
        row = db.execute(
            "SELECT credentials FROM user_plugins WHERE user_id = ? AND plugin_id = ?",
            (user_id, plugin_id),
        ).fetchone()
    return decrypt(row["credentials"]) if row and row["credentials"] else None


def disconnect(user_id: int, plugin_id: str) -> None:
    with get_db() as db:
        db.execute(
            "UPDATE user_plugins SET enabled = 0, credentials = NULL WHERE user_id = ? AND plugin_id = ?",
            (user_id, plugin_id),
        )
