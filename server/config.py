"""Configuration: environment variables (and an optional .env file) with test/prod profiles.

Everything that is a retention period, interval or path is configuration, never a constant (rule 7).
"""
import base64
import hashlib
import hmac
import os
import secrets

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_dotenv():
    p = os.path.join(ROOT, ".env")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

PROFILES = {
    "test": dict(BUFFER_SECONDS=300, CLIP_RETENTION_SECONDS=300, SIGHTING_RETENTION_DAYS=1, UNKNOWN_RETENTION_HOURS=1,
                 SEG_SECONDS=10, SNAPSHOT_INTERVAL_S=3, CAMERA_POLL_S=5, DISK_MIN_FREE_GB=2),
    "prod": dict(BUFFER_SECONDS=3600, CLIP_RETENTION_SECONDS=7 * 86400, SIGHTING_RETENTION_DAYS=90,
                 UNKNOWN_RETENTION_HOURS=72, SEG_SECONDS=10, SNAPSHOT_INTERVAL_S=5, CAMERA_POLL_S=5, DISK_MIN_FREE_GB=20),
}


def profile():
    p = os.environ.get("MG_PROFILE", "test").lower()
    return p if p in PROFILES else "test"


def get(name):
    """Profile value, overridable by an environment variable of the same name."""
    v = os.environ.get(name)
    base = PROFILES[profile()][name]
    if v is None or v == "":
        return base
    return type(base)(float(v)) if isinstance(base, int) else float(v)


# ---------------------------------------------------------------- paths
def data_dir():
    d = os.environ.get("MG_DATA_DIR") or os.environ.get("ATTENDANCE_DATA") or os.path.join(ROOT, "data")
    d = os.path.abspath(d)
    os.makedirs(d, exist_ok=True)
    return d


def recordings_dir():
    return os.path.abspath(os.environ.get("MG_RECORDINGS_DIR") or os.path.join(ROOT, "recordings"))


def clips_dir():
    return os.path.abspath(os.environ.get("MG_CLIPS_DIR") or os.path.join(ROOT, "clips"))


def snapshots_dir():
    return os.path.join(data_dir(), "snapshots")


def database_url():
    """postgresql://user:pass@host:5432/db (production)  or  sqlite:///<path> (zero-install dev / unit tests)."""
    return os.environ.get("MG_DATABASE_URL") or ("sqlite:///" + os.path.join(data_dir(), "motiongate.db"))


# ---------------------------------------------------------------- secrets
def _secret():
    env = os.environ.get("MG_SECRET_KEY")
    if env:
        return env.encode()
    p = os.path.join(data_dir(), "secret.key")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    with open(p) as f:
        return f.read().strip().encode()


def derive(label):
    """Domain-separated sub-keys from the one secret (session cookie, camera-credential encryption, internal token)."""
    return hmac.new(_secret(), label.encode(), hashlib.sha256).digest()


def flask_secret():
    return derive("flask-session").hex()


def fernet_key():
    return base64.urlsafe_b64encode(derive("camera-credentials"))


def internal_token():
    """Shared secret between the Go supervisor and the API (never exposed over the public API)."""
    return os.environ.get("MG_INTERNAL_TOKEN") or derive("internal-api").hex()[:48]
