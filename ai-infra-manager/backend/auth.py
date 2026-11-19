"""Users and JWT login for the backend API (Day 7).

Passwords are stored as bcrypt hashes in the `users` table; tokens are HS256 JWTs signed with
JWT_SECRET from .env. Without JWT_SECRET a random per-process secret is used (tokens then stop
working when the backend restarts) and a warning is printed. Secrets are never printed or logged.

    python -m backend.auth add-user <name> [--role viewer|operator|admin]   # password from $NEW_PASSWORD or a prompt
    python -m backend.auth list-users

Roles: viewer (read only), operator (may request changes, each one confirmed and sent through the
backend's guarded path, which ends in core/actions.py), admin (operator + user management).
"""
import getpass
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from core.config import settings
from core.db import User, get_session, init_db

ALG = "HS256"
ROLES = ("viewer", "operator", "admin")
_RANDOM_SECRET = None


def secret() -> str:
    global _RANDOM_SECRET
    s = os.environ.get("JWT_SECRET") or getattr(settings, "jwt_secret", "")
    if s:
        if len(s) < 32:
            raise RuntimeError("JWT_SECRET must have at least 32 characters (HS256)")
        return s
    if _RANDOM_SECRET is None:
        _RANDOM_SECRET = secrets.token_urlsafe(48)
        print("WARNING: JWT_SECRET not set; using a random secret for this process", file=sys.stderr)
    return _RANDOM_SECRET


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def check_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def make_token(username: str, role: str, minutes: int | None = None) -> str:
    now = datetime.now(timezone.utc)
    ttl = minutes or getattr(settings, "jwt_ttl_minutes", 720)
    return jwt.encode({"sub": username, "role": role, "iat": now, "exp": now + timedelta(minutes=ttl)}, secret(), ALG)


def read_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, secret(), algorithms=[ALG])
    except jwt.PyJWTError:
        return None


def authenticate(username: str, password: str, session_factory=None) -> dict | None:
    with get_session(session_factory) as s:
        u = s.query(User).filter(User.username == username).one_or_none()
        if u is None or not check_password(password, u.password_hash):
            return None
        return {"username": u.username, "role": u.role}


def add_user(username: str, password: str, role: str = "viewer", session_factory=None) -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if len(password) < 8:
        raise ValueError("password must have at least 8 characters")
    with get_session(session_factory) as s:
        u = s.query(User).filter(User.username == username).one_or_none()
        if u is None:
            s.add(User(username=username, password_hash=hash_password(password), role=role))
        else:
            u.password_hash, u.role = hash_password(password), role
        s.commit()


def main(argv=None):
    argv = argv or sys.argv[1:]
    init_db()
    if argv[:1] == ["add-user"] and len(argv) >= 2:
        role = argv[argv.index("--role") + 1] if "--role" in argv else "viewer"
        pw = os.environ.get("NEW_PASSWORD") or getpass.getpass("password: ")
        add_user(argv[1], pw, role)
        print(f"user {argv[1]} ({role}) saved")
    elif argv[:1] == ["list-users"]:
        with get_session() as s:
            for u in s.query(User).order_by(User.id):
                print(u.id, u.username, u.role)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
