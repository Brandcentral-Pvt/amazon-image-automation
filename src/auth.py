"""Persistent local user accounts, revocable sessions and administrative audit log.

Manage the initial administrator from the backend computer:
    python -m src.auth create-admin
    python -m src.auth reset-admin
No default password or network bootstrap path is provided.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import threading
import uuid
from contextlib import contextmanager
from getpass import getpass
from pathlib import Path

from .config import Config, load_config
from .utils import PROJECT_ROOT

PASSWORD_MIN = 15
PASSWORD_MAX = 128
SESSION_TTL = 12 * 3600
SESSION_IDLE = 30 * 60
ATTEMPT_WINDOW = 15 * 60
USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
ROLES = {"admin", "employee"}
_HASH_SLOTS = threading.BoundedSemaphore(4)


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def username_key(value: str) -> str:
    key = value.strip().lower()
    if not USERNAME.fullmatch(key):
        raise AuthError("Username must be 3–64 letters, numbers, dots, underscores or hyphens.", 422)
    return key


def validate_password(password: str) -> None:
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX or "\x00" in password:
        raise AuthError(f"Password must be {PASSWORD_MIN}–{PASSWORD_MAX} characters.", 422)


def _password_hash(password: str, salt: bytes) -> bytes:
    # OWASP scrypt configuration N=2^15, r=8, p=3; 32 MiB per derivation.
    if not _HASH_SLOTS.acquire(timeout=3):
        raise AuthError("Authentication is busy. Try again shortly.", 429)
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3,
                              maxmem=64 * 1024 * 1024, dklen=32)
    finally:
        _HASH_SLOTS.release()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def auth_path(cfg: Config, root: Path = PROJECT_ROOT) -> Path:
    # Use the same default location for CLI and API, separate from the job DB.
    return cfg.resolve(cfg.get("api.auth_db", str(root / "data" / "auth.sqlite3")))


def _public(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "username": row["username"], "name": row["name"],
            "role": row["role"], "active": bool(row["active"]),
            "mustChangePassword": bool(row["must_change"]), "createdAt": row["created_at"]}


class AuthStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise RuntimeError("Refusing a symlink for the authentication database.")
        # Restrict the file before SQLite creates or writes any sensitive data.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','employee')),
                    active INTEGER NOT NULL CHECK(active IN (0,1)),
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    must_change INTEGER NOT NULL CHECK(must_change IN (0,1)),
                    created_at INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    expires_at INTEGER NOT NULL, last_seen INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS login_attempts (
                    key TEXT PRIMARY KEY, count INTEGER NOT NULL, reset_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sellers (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL,
                    folder_key TEXT NOT NULL UNIQUE, active INTEGER NOT NULL CHECK(active IN (0,1)),
                    created_at INTEGER NOT NULL, created_by TEXT NOT NULL REFERENCES users(id),
                    storage_root TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS seller_members (
                    seller_id TEXT NOT NULL REFERENCES sellers(id),
                    user_id TEXT NOT NULL REFERENCES users(id), PRIMARY KEY(seller_id,user_id)
                );
                CREATE INDEX IF NOT EXISTS seller_members_user ON seller_members(user_id);
                CREATE TABLE IF NOT EXISTS seller_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
                    actor_id TEXT NOT NULL REFERENCES users(id), seller_id TEXT NOT NULL REFERENCES sellers(id),
                    action TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
                    actor_id TEXT, target_id TEXT, action TEXT NOT NULL
                );
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _audit(db, action: str, actor: str | None, target: str | None):
        db.execute("INSERT INTO auth_audit(at,actor_id,target_id,action) VALUES(?,?,?,?)",
                   (int(time.time()), actor, target, action))

    @staticmethod
    def _require_admin(db, actor: str):
        row = db.execute("SELECT * FROM users WHERE id=?", (actor,)).fetchone()
        if not row or not row["active"] or row["role"] != "admin" or row["must_change"]:
            raise AuthError("Administrator access required.", 403)

    @staticmethod
    def _user(db, user_id: str):
        row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("User not found.", 404)
        return row

    def create_user(self, username: str, name: str, password: str, role: str,
                    *, actor: str | None = None, bootstrap: bool = False) -> dict:
        username = username_key(username)
        name = name.strip()
        if not name or len(name) > 100 or role not in ROLES:
            raise AuthError("A valid name and role are required.", 422)
        validate_password(password)
        salt = secrets.token_bytes(16)
        hashed = _password_hash(password, salt)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if bootstrap:
                if role != "admin" or db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                    raise AuthError("Initial administrator already exists. Use reset-admin for recovery.", 409)
            else:
                self._require_admin(db, actor or "")
            if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise AuthError("Username already exists.", 409)
            user_id = uuid.uuid4().hex
            db.execute("INSERT INTO users VALUES (?,?,?,?,1,?,?,?, ?,0)",
                       (user_id, username, name, role, salt, hashed, int(not bootstrap), int(time.time())))
            self._audit(db, "bootstrap" if bootstrap else "user_created", actor, user_id)
            return _public(self._user(db, user_id))

    def list_users(self, actor: str) -> list[dict]:
        with self._db() as db:
            self._require_admin(db, actor)
            return [_public(row) for row in db.execute("SELECT * FROM users ORDER BY username")]

    def audit(self, actor: str) -> list[dict]:
        with self._db() as db:
            self._require_admin(db, actor)
            return [dict(row) for row in db.execute("SELECT * FROM auth_audit ORDER BY id DESC LIMIT 200")]

    def update_user(self, actor: str, user_id: str, name: str, role: str, active: bool) -> dict:
        name = name.strip()
        if not name or len(name) > 100 or role not in ROLES:
            raise AuthError("A valid name and role are required.", 422)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_admin(db, actor)
            row = self._user(db, user_id)
            if actor == user_id and (role != "admin" or not active):
                raise AuthError("You cannot deactivate or demote your own administrator account.", 409)
            if row["active"] and row["role"] == "admin" and (not active or role != "admin"):
                if db.execute("SELECT count(*) FROM users WHERE role='admin' AND active=1").fetchone()[0] <= 1:
                    raise AuthError("At least one active administrator is required.", 409)
            changed = row["role"] != role or bool(row["active"]) != active
            db.execute("UPDATE users SET name=?,role=?,active=?,version=version+? WHERE id=?",
                       (name, role, int(active), int(changed), user_id))
            if changed:
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
                # Re-enabling or re-demoting a user must not silently restore past seller access.
                memberships = db.execute("SELECT seller_id FROM seller_members WHERE user_id=?", (user_id,)).fetchall()
                for membership in memberships:
                    db.execute("INSERT INTO seller_audit(at,actor_id,seller_id,action,detail) VALUES(?,?,?,?,?)",
                               (int(time.time()), actor, membership["seller_id"], "employee_access_revoked",
                                json.dumps({"employeeId": user_id, "reason": "account role or active status changed"})))
                db.execute("DELETE FROM seller_members WHERE user_id=?", (user_id,))
            self._audit(db, "user_updated", actor, user_id)
            return _public(self._user(db, user_id))

    def _reserve_attempt(self, db, key: str, limit: int, now: int):
        row = db.execute("SELECT * FROM login_attempts WHERE key=?", (key,)).fetchone()
        if row and row["reset_at"] > now:
            if row["count"] >= limit:
                raise AuthError("Too many login attempts. Try again in 15 minutes.", 429)
            db.execute("UPDATE login_attempts SET count=count+1 WHERE key=?", (key,))
        else:
            db.execute("INSERT OR REPLACE INTO login_attempts VALUES(?,1,?)", (key, now + ATTEMPT_WINDOW))

    def login(self, username: str, password: str, address: str) -> dict:
        key = username.strip().lower()
        now = int(time.time())
        if len(key) > 64 or len(password) > PASSWORD_MAX:
            raise AuthError("Invalid username or password.", 401)
        account_key = "user:" + _digest(key)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_attempts WHERE reset_at<=?", (now,))
            self._reserve_attempt(db, "ip:" + _digest(address), 60, now)
            self._reserve_attempt(db, account_key, 8, now)
            row = db.execute("SELECT * FROM users WHERE username=?", (key,)).fetchone()
        candidate = _password_hash(password, row["salt"] if row else b"\x00" * 16)
        if not row or not hmac.compare_digest(candidate, row["password_hash"]) or not row["active"]:
            raise AuthError("Invalid username or password.", 401)
        token = secrets.token_urlsafe(32)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._user(db, row["id"])
            if not current["active"] or current["version"] != row["version"]:
                raise AuthError("Invalid username or password.", 401)
            db.execute("DELETE FROM sessions WHERE expires_at<=? OR last_seen<=?", (now, now-SESSION_IDLE))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (_digest(token), row["id"], now+SESSION_TTL, now))
            db.execute("DELETE FROM login_attempts WHERE key=?", (account_key,))
            self._audit(db, "login", row["id"], row["id"])
            return {"token": token, "user": _public(current), "expiresAt": now + SESSION_TTL}

    def session(self, token: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise AuthError("Sign in to continue.", 401)
        now = int(time.time())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT users.*,sessions.expires_at,sessions.last_seen
                FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=?""", (_digest(token),)).fetchone()
            if not row or not row["active"] or row["expires_at"] <= now or row["last_seen"] <= now-SESSION_IDLE:
                if row:
                    db.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))
                # Delete of an expired token is also handled during subsequent login cleanup.
                raise AuthError("Your session has expired. Sign in again.", 401)
            db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, _digest(token)))
            return _public(row)

    def logout(self, token: str, user_id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=? AND user_id=?", (_digest(token), user_id))
            self._audit(db, "logout", user_id, user_id)

    def change_password(self, user_id: str, old: str, new: str) -> None:
        validate_password(new)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._user(db, user_id)
            self._reserve_attempt(db, "password:" + user_id, 8, int(time.time()))
        if not row["active"] or not hmac.compare_digest(_password_hash(old, row["salt"]), row["password_hash"]):
            raise AuthError("Current password is incorrect.", 403)
        if old == new:
            raise AuthError("Choose a different password.", 422)
        self._replace_password(user_id, new, actor=user_id, expected_version=row["version"])

    def _replace_password(self, user_id: str, password: str, *, actor: str | None,
                          expected_version: int | None = None, reset: bool = False, recovery: bool = False):
        validate_password(password)
        salt = secrets.token_bytes(16)
        hashed = _password_hash(password, salt)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._user(db, user_id)
            if expected_version is not None and (row["version"] != expected_version or not row["active"]):
                raise AuthError("Account changed. Sign in again.", 409)
            if reset and not recovery:
                self._require_admin(db, actor or "")
                if actor == user_id:
                    raise AuthError("Use Change password for your own account.", 409)
            if recovery and (row["role"] != "admin" or not row["active"]):
                raise AuthError("Recovery requires an active administrator account.", 409)
            db.execute("UPDATE users SET salt=?,password_hash=?,must_change=?,version=version+1 WHERE id=?",
                       (salt, hashed, int(reset and not recovery), user_id))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM login_attempts WHERE key IN (?,?)", ("user:" + _digest(row["username"]), "password:" + user_id))
            self._audit(db, "admin_recovery" if recovery else "password_reset" if reset else "password_changed",
                        actor, user_id)

    def reset_password(self, actor: str, user_id: str, password: str) -> None:
        self._replace_password(user_id, password, actor=actor, reset=True)

    def recover_admin(self, username: str, password: str) -> None:
        with self._db() as db:
            row = db.execute("SELECT id FROM users WHERE username=?", (username_key(username),)).fetchone()
            if not row:
                raise AuthError("Administrator not found.", 404)
        self._replace_password(row["id"], password, actor=None, reset=True, recovery=True)


def main():
    parser = argparse.ArgumentParser(description="Local administrator setup and recovery.")
    parser.add_argument("action", choices=["create-admin", "reset-admin"])
    args = parser.parse_args()
    store = AuthStore(auth_path(load_config()))
    username = input("Administrator username: ").strip()
    name = input("Display name: ").strip() if args.action == "create-admin" else ""
    password = getpass("New password (minimum 15 characters): ")
    if password != getpass("Confirm password: "):
        parser.exit(1, "Passwords do not match.\n")
    try:
        if args.action == "create-admin":
            store.create_user(username, name, password, "admin", bootstrap=True)
        else:
            store.recover_admin(username, password)
    except AuthError as exc:
        parser.exit(1, str(exc) + "\n")
    print("Administrator saved. Sign in to the dashboard.")


if __name__ == "__main__":
    main()
