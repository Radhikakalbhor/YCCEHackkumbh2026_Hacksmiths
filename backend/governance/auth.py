"""JWT (HS256, stdlib) + role-based access control (§3.8). Four dashboard roles plus ADMIN.

Secret: NEERSETU_JWT_SECRET, else a random secret persisted to data/processed/jwt_secret (stable across restarts).
Users are created explicitly (CLI / admin API); no default accounts ship with the code.
    python -m backend.governance.auth create-user <username> <ROLE>   (password read from NEERSETU_NEW_PASSWORD)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time

from backend import config, db

ROLES = ("POLICYMAKER", "RESEARCHER", "WATER_MANAGER", "FIELD_OFFICER", "ADMIN")
PERMISSIONS = {
    "POLICYMAKER": {
        "view_map", "view_alert_counts", "view_outcomes", "export_pdf", "view_alerts",
        "view_rainwater", "view_rainwater_outcomes",
    },
    "RESEARCHER": {
        "view_map", "view_qc", "view_metrics", "view_raw_clean", "export_csv", "view_alerts", "export_pdf",
        "view_rainwater", "calculate_rainwater", "view_rainwater_analytics",
    },
    "WATER_MANAGER": {
        "view_map", "view_station", "view_forecasts", "view_alerts", "view_tickets", "assign_ticket",
        "advance_ticket", "close_ticket", "export_csv", "export_pdf", "view_qc", "view_raw_clean",
        "run_pipeline",
        "view_rainwater", "calculate_rainwater", "manage_rainwater_assessments",
        "manage_rainwater_interventions", "view_rainwater_analytics", "create_rainwater_ticket",
        "log_intervention_progress", "upload_intervention_media", "log_intervention_observation",
    },
    "FIELD_OFFICER": {
        "view_own_tickets", "submit_report",
        "view_rainwater", "view_rainwater_tasks", "log_intervention_progress",
        "upload_intervention_media", "log_intervention_observation",
    },
}
PERMISSIONS["ADMIN"] = set().union(*PERMISSIONS.values()) | {"manage_users"}
TOKEN_TTL_S = int(os.environ.get("NEERSETU_TOKEN_TTL_S", 12 * 3600))


class AuthError(Exception):
    pass


def _secret() -> bytes:
    s = os.environ.get("NEERSETU_JWT_SECRET")
    if s:
        return s.encode()
    p = config.DB_PATH.parent / "jwt_secret"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(secrets.token_hex(32))
    return p.read_text().strip().encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue_token(user_id: int, username: str, role: str, ttl_s: int = TOKEN_TTL_S) -> str:
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    body = _b64(json.dumps({"sub": str(user_id), "name": username, "role": role, "iat": now, "exp": now + ttl_s}).encode())
    sig = _b64(hmac.new(_secret(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def verify_token(token: str) -> dict:
    try:
        head, body, sig = token.split(".")
    except ValueError:
        raise AuthError("malformed token")
    if json.loads(_unb64(head)).get("alg") != "HS256":
        raise AuthError("unsupported alg")
    good = _b64(hmac.new(_secret(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(good, sig):
        raise AuthError("bad signature")
    claims = json.loads(_unb64(body))
    if claims.get("exp", 0) < time.time():
        raise AuthError("token expired")
    if claims.get("role") not in ROLES:
        raise AuthError("unknown role")
    return claims


def can(role: str, perm: str) -> bool:
    return perm in PERMISSIONS.get(role, set())


def require(claims: dict, perm: str) -> None:
    if not can(claims.get("role", ""), perm):
        raise AuthError(f"role {claims.get('role')} lacks permission '{perm}'")


# ------------------------------------------------------------------ users
def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${_b64(salt)}${_b64(dk)}"


def check_password(pw: str, stored: str) -> bool:
    _, it, salt, dk = stored.split("$")
    got = hashlib.pbkdf2_hmac("sha256", pw.encode(), _unb64(salt), int(it))
    return hmac.compare_digest(_b64(got), dk)


def create_user(conn, username: str, role: str, password: str) -> int:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if len(password) < 8:
        raise ValueError("password must be >= 8 characters")
    uid = int(conn.execute(
        "INSERT INTO users(username, role, password_hash, created_at) VALUES (%s,%s,%s,%s) RETURNING id",
        (username, role, hash_password(password), db.now_iso())).fetchone()[0])
    db.audit(conn, "user_created", actor="system", entity="users", entity_id=str(uid), details={"role": role})
    return uid


def login(conn, username: str, password: str) -> str:
    r = conn.execute("SELECT id, role, password_hash FROM users WHERE username=?", (username,)).fetchone()
    if not r or not check_password(password, r["password_hash"]):
        db.audit(conn, "login_failed", actor=username)
        raise AuthError("invalid credentials")
    db.audit(conn, "login", actor=username, entity="users", entity_id=str(r["id"]))
    return issue_token(r["id"], username, r["role"])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "create-user":
        pw = os.environ.get("NEERSETU_NEW_PASSWORD")
        if not pw:
            sys.exit("set NEERSETU_NEW_PASSWORD")
        with db.session() as c:
            print("created user id", create_user(c, sys.argv[2], sys.argv[3].upper(), pw))
    else:
        sys.exit(__doc__)
