"""User management system with hidden JSON storage.

User data is stored in a hidden JSON file (.users.json) under the data directory,
accessible only through the API. Not exposed via any public endpoint.

Each user has a unique API token and their own browser session for parallel generation.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from .utils import PROJECT_ROOT, log

USER_DB_NAME = ".users.json"
USER_DB_DIR = PROJECT_ROOT / "data"
USER_DB_PATH = USER_DB_DIR / USER_DB_NAME

# Default super admin credentials (change on first login)
SUPER_ADMIN_USERNAME = "admin"
SUPER_ADMIN_PASSWORD = "Admin123!"  # nosec B106 - must be changed on first login
SUPER_ADMIN_EMAIL = "admin@ethluxis.local"


def _hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """Hash a password with a random salt. Returns (hash, salt)."""
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000,
    )
    return pwd_hash.hex(), salt


def _verify_password(password: str, pwd_hash: str, salt: str) -> bool:
    """Verify a password against its hash and salt."""
    computed, _ = _hash_password(password, salt)
    return computed == pwd_hash


def _generate_token() -> str:
    """Generate a secure API token."""
    return secrets.token_urlsafe(32)


def _ensure_user_db() -> None:
    """Create the hidden user database if it doesn't exist, with a super admin."""
    USER_DB_DIR.mkdir(parents=True, exist_ok=True)
    if not USER_DB_PATH.exists():
        # Make the directory hidden on Windows
        if os.name == "nt":
            try:
                import ctypes

                ctypes.windll.kernel32.SetFileAttributesW(
                    str(USER_DB_DIR), 0x02  # FILE_ATTRIBUTE_HIDDEN
                )
            except Exception:
                pass
        pwd_hash, salt = _hash_password(SUPER_ADMIN_PASSWORD)
        admin_token = _generate_token()
        initial_users = {
            "users": {
                SUPER_ADMIN_USERNAME: {
                    "username": SUPER_ADMIN_USERNAME,
                    "email": SUPER_ADMIN_EMAIL,
                    "password_hash": pwd_hash,
                    "salt": salt,
                    "api_token": admin_token,
                    "role": "super_admin",
                    "status": "active",
                    "created_at": time.time(),
                    "updated_at": time.time(),
                    "last_login": None,
                    "failed_login_attempts": 0,
                    "locked_until": None,
                    "asin_access": [],  # empty = all ASINs accessible
                    "folder_access": [],  # empty = all folders accessible
                    "max_concurrent_jobs": 3,
                }
            },
            "version": 1,
        }
        _write_user_db(initial_users)
        log.info(
            "Created hidden user database with super admin: %s (token: %s)",
            SUPER_ADMIN_USERNAME,
            admin_token[:8] + "...",
        )


def _read_user_db() -> dict[str, Any]:
    """Read the user database. Returns empty structure if missing."""
    _ensure_user_db()
    try:
        with USER_DB_PATH.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        log.error("Failed to read user database: %s", exc)
        return {"users": {}, "version": 1}


def _write_user_db(data: dict[str, Any]) -> None:
    """Write the user database atomically."""
    USER_DB_DIR.mkdir(parents=True, exist_ok=True)
    temp_path = USER_DB_PATH.with_suffix(".tmp")
    with temp_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    temp_path.replace(USER_DB_PATH)


class UserManager:
    """User management with hidden JSON storage and per-user API tokens."""

    def __init__(self) -> None:
        _ensure_user_db()

    # ------------------------------------------------------------------ users

    def list_users(self) -> list[dict[str, Any]]:
        """Return all users (without password hashes, salts, or api_tokens)."""
        data = _read_user_db()
        users = []
        for username, user in data.get("users", {}).items():
            users.append(
                {
                    k: v
                    for k, v in user.items()
                    if k not in ("password_hash", "salt", "api_token")
                }
            )
        return sorted(users, key=lambda u: u.get("username", ""))

    def get_user(self, username: str) -> dict[str, Any] | None:
        """Get a user by username (without password hash, salt, or api_token)."""
        data = _read_user_db()
        user = data.get("users", {}).get(username)
        if not user:
            return None
        return {
            k: v
            for k, v in user.items()
            if k not in ("password_hash", "salt", "api_token")
        }

    def get_user_by_token(self, api_token: str) -> dict[str, Any] | None:
        """Get a user by their API token."""
        data = _read_user_db()
        for username, user in data.get("users", {}).items():
            if user.get("api_token") == api_token:
                return {
                    k: v
                    for k, v in user.items()
                    if k not in ("password_hash", "salt", "api_token")
                }
        return None

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Get a user by their email address."""
        data = _read_user_db()
        for username, user in data.get("users", {}).items():
            if user.get("email", "").lower() == email.lower():
                return {
                    k: v
                    for k, v in user.items()
                    if k not in ("password_hash", "salt", "api_token")
                }
        return None

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        """Authenticate a user. Returns user dict (with api_token) on success, None on failure."""
        data = _read_user_db()
        users = data.get("users", {})
        user = users.get(username)
        if not user:
            return None

        # Check if locked
        locked_until = user.get("locked_until")
        if locked_until and time.time() < locked_until:
            return None

        # Verify password
        if not _verify_password(password, user["password_hash"], user["salt"]):
            # Increment failed attempts
            attempts = user.get("failed_login_attempts", 0) + 1
            users[username]["failed_login_attempts"] = attempts
            if attempts >= 5:
                users[username]["locked_until"] = time.time() + 900  # 15 min lockout
            _write_user_db(data)
            return None

        # Successful login - rotate the API token
        users[username]["failed_login_attempts"] = 0
        users[username]["locked_until"] = None
        users[username]["last_login"] = time.time()
        users[username]["api_token"] = _generate_token()
        _write_user_db(data)

        return {k: v for k, v in users[username].items() if k not in ("password_hash", "salt")}

    def create_user(
        self,
        username: str,
        password: str,
        email: str,
        role: str = "user",
        created_by: str | None = None,
    ) -> dict[str, Any] | None:
        """Create a new user. Returns user dict (with api_token) on success, None if exists."""
        data = _read_user_db()
        if username in data.get("users", {}):
            return None

        pwd_hash, salt = _hash_password(password)
        api_token = _generate_token()
        now = time.time()
        data["users"][username] = {
            "username": username,
            "email": email,
            "password_hash": pwd_hash,
            "salt": salt,
            "api_token": api_token,
            "role": role,
            "status": "active",
            "created_at": now,
            "updated_at": now,
            "created_by": created_by,
            "last_login": None,
            "failed_login_attempts": 0,
            "locked_until": None,
            "asin_access": [],
            "folder_access": [],
            "max_concurrent_jobs": 3,
        }
        _write_user_db(data)
        return {
            k: v
            for k, v in data["users"][username].items()
            if k not in ("password_hash", "salt")
        }

    def update_user(
        self,
        username: str,
        updates: dict[str, Any],
        modified_by: str | None = None,
    ) -> dict[str, Any] | None:
        """Update a user's profile."""
        data = _read_user_db()
        if username not in data.get("users", {}):
            return None

        allowed = {
            "email",
            "role",
            "status",
            "asin_access",
            "folder_access",
            "max_concurrent_jobs",
        }
        for key, value in updates.items():
            if key in allowed:
                data["users"][username][key] = value
        data["users"][username]["updated_at"] = time.time()
        if modified_by:
            data["users"][username]["modified_by"] = modified_by
        _write_user_db(data)
        return {
            k: v
            for k, v in data["users"][username].items()
            if k not in ("password_hash", "salt", "api_token")
        }

    def rotate_token(self, username: str) -> str | None:
        """Rotate a user's API token. Returns the new token."""
        data = _read_user_db()
        if username not in data.get("users", {}):
            return None
        new_token = _generate_token()
        data["users"][username]["api_token"] = new_token
        data["users"][username]["updated_at"] = time.time()
        _write_user_db(data)
        return new_token

    def change_password(self, username: str, old_password: str, new_password: str) -> bool:
        """Change a user's password after verifying the old one."""
        data = _read_user_db()
        user = data.get("users", {}).get(username)
        if not user:
            return False
        if not _verify_password(old_password, user["password_hash"], user["salt"]):
            return False
        pwd_hash, salt = _hash_password(new_password)
        data["users"][username]["password_hash"] = pwd_hash
        data["users"][username]["salt"] = salt
        data["users"][username]["updated_at"] = time.time()
        _write_user_db(data)
        return True

    def delete_user(self, username: str) -> bool:
        """Delete a user (cannot delete super_admin)."""
        if username == SUPER_ADMIN_USERNAME:
            return False
        data = _read_user_db()
        if username not in data.get("users", {}):
            return False
        del data["users"][username]
        _write_user_db(data)
        return True

    def generate_token_for_email(self, email: str) -> dict[str, Any] | None:
        """Generate a new API token for the user with the given email address.
        Returns the user info with the new token, or None if not found."""
        data = _read_user_db()
        for username, user in data.get("users", {}).items():
            if user.get("email", "").lower() == email.lower():
                new_token = _generate_token()
                user["api_token"] = new_token
                user["updated_at"] = time.time()
                _write_user_db(data)
                return {
                    "username": username,
                    "email": user.get("email"),
                    "role": user.get("role"),
                    "status": user.get("status"),
                    "api_token": new_token,
                }
        return None

    # ------------------------------------------------------------------ access control

    def can_access_asin(self, username: str, asin: str) -> bool:
        """Check if a user can access a specific ASIN."""
        user = self.get_user(username)
        if not user:
            return False
        if user.get("role") in ("super_admin", "admin"):
            return True
        asin_access = user.get("asin_access", [])
        return asin in asin_access or not asin_access  # empty = all

    def can_access_folder(self, username: str, folder: str) -> bool:
        """Check if a user can access a specific folder."""
        user = self.get_user(username)
        if not user:
            return False
        if user.get("role") in ("super_admin", "admin"):
            return True
        folder_access = user.get("folder_access", [])
        return folder in folder_access or not folder_access  # empty = all


# Singleton instance
user_manager = UserManager()
