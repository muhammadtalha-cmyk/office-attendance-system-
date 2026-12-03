"""Users, roles, office scoping and API tokens.

Roles: admin   - everything, all offices
       manager - read/write inside their assigned offices (no users / offices / audit)
       viewer  - read-only inside their assigned offices
"""
import hashlib
import secrets
from datetime import timedelta

from . import db

ROLES = ("admin", "manager", "viewer")


def hash_token(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def new_token():
    return "mgt_" + secrets.token_urlsafe(32)


def create_token(conn, user_id, name, days=None):
    tok = new_token()
    exp = db.utcnow() + timedelta(days=days) if days else None
    conn.insert("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at, expires_at) VALUES(?,?,?,?,?,?)",
                (user_id, name, hash_token(tok), tok[:8], db.utcnow(), exp))
    return tok            # shown once; only the hash is stored


def user_from_token(conn, tok):
    if not tok or not tok.startswith("mgt_"):
        return None
    t = conn.one("SELECT * FROM api_tokens WHERE token_hash=? AND revoked=FALSE", (hash_token(tok),))
    if not t or (t["expires_at"] and t["expires_at"] < db.utcnow()):
        return None
    now = db.utcnow()
    if t["last_used_at"] is None or (now - t["last_used_at"]).total_seconds() > 60:
        conn.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (now, t["id"]))
    return conn.one("SELECT * FROM users WHERE id=? AND active=TRUE", (t["user_id"],))


def office_ids(conn, user):
    """None = all offices (admin); otherwise the set of assigned office ids."""
    if user["role"] == "admin":
        return None
    return {r[0] for r in conn.rows("SELECT office_id FROM user_offices WHERE user_id=?", (user["id"],))}


def can_write(user):
    return user["role"] in ("admin", "manager")


def set_user_offices(conn, user_id, ids):
    with conn:
        conn.execute("DELETE FROM user_offices WHERE user_id=?", (user_id,))
        for i in ids:
            conn.execute("INSERT INTO user_offices(user_id, office_id) VALUES(?,?)", (user_id, int(i)))
