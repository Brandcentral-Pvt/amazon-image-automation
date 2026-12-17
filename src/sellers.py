"""Seller registry and assignment rules backed by the existing private auth DB.

Folder names are immutable, case-insensitive identities (including on Linux).
Employees never discover or access an unregistered folder or the legacy root.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

from .auth import AuthError, AuthStore
from .config import validate_out_folder
from .utils import direct_child


def seller_folder(value: str) -> str:
    value = validate_out_folder(value)
    if not value or re.fullmatch(r"[A-Z0-9]{10}", value.upper()):
        raise ValueError("Choose a seller folder that is not empty or an ASIN.")
    return value


def _name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 100:
        raise AuthError("Enter a seller name (1 to 100 characters).", 422)
    return value


class SellerStore:
    def __init__(self, auth: AuthStore):
        self.auth = auth

    def assert_storage(self, root: Path):
        canonical = os.path.normcase(str(root.resolve()))
        with self.auth._db() as db:
            if db.execute("SELECT 1 FROM sellers WHERE storage_root<>? LIMIT 1", (canonical,)).fetchone():
                raise AuthError("The output root differs from the registered seller storage. Restore the original root before continuing.", 409)

    def bound_folder(self, seller_id: str, folder: str, root: Path):
        """Verify durable execution scope without depending on a request session."""
        self.assert_storage(root)
        with self.auth._db() as db:
            row = db.execute("SELECT * FROM sellers WHERE id=? AND active=1 AND folder=?", (seller_id, folder)).fetchone()
            if not row or not direct_child(root, folder).is_dir():
                raise AuthError("The job's registered seller folder is unavailable.", 409)

    @staticmethod
    def _workspace_user(db, user_id: str):
        user = AuthStore._user(db, user_id)
        if not user["active"] or user["must_change"]:
            raise AuthError("An active account with a permanent password is required.", 403)
        return user

    @staticmethod
    def _public(db, row, *, admin: bool) -> dict:
        result = {"id": row["id"], "name": row["name"], "folder": row["folder"],
                  "active": bool(row["active"]), "createdAt": row["created_at"]}
        if admin:
            result["employeeIds"] = [r["user_id"] for r in db.execute(
                "SELECT user_id FROM seller_members WHERE seller_id=? ORDER BY user_id", (row["id"],))]
        return result

    @staticmethod
    def _audit(db, actor: str, seller: str, action: str, detail: dict):
        db.execute("INSERT INTO seller_audit(at,actor_id,seller_id,action,detail) VALUES(?,?,?,?,?)",
                   (int(time.time()), actor, seller, action, json.dumps(detail)))

    @staticmethod
    def _check_members(db, employee_ids: list[str]):
        for user_id in set(employee_ids):
            user = AuthStore._user(db, user_id)
            if not user["active"] or user["role"] != "employee":
                raise AuthError("Assign only active employee accounts.", 422)

    @staticmethod
    def _members(db, seller_id: str, employee_ids: list[str]):
        db.execute("DELETE FROM seller_members WHERE seller_id=?", (seller_id,))
        db.executemany("INSERT INTO seller_members(seller_id,user_id) VALUES(?,?)",
                       [(seller_id, u) for u in sorted(set(employee_ids))])

    def list(self, actor: str) -> list[dict]:
        with self.auth._db() as db:
            user = self._workspace_user(db, actor)
            admin = user["role"] == "admin"
            rows = (db.execute("SELECT * FROM sellers ORDER BY name COLLATE NOCASE, id") if admin else
                    db.execute("""SELECT s.* FROM sellers s JOIN seller_members m ON m.seller_id=s.id
                                  WHERE m.user_id=? AND s.active=1 ORDER BY s.name COLLATE NOCASE,s.id""", (actor,)))
            return [self._public(db, row, admin=admin) for row in rows]

    def audit(self, actor: str) -> list[dict]:
        with self.auth._db() as db:
            self.auth._require_admin(db, actor)
            return [{**dict(row), "detail": json.loads(row["detail"])} for row in db.execute(
                "SELECT * FROM seller_audit ORDER BY id DESC LIMIT 200")]

    def create(self, actor: str, name: str, folder: str, employee_ids: list[str],
               root: Path, *, adopt_existing: bool) -> dict:
        name, folder = _name(name), seller_folder(folder)
        self.assert_storage(root)
        with self.auth._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.auth._require_admin(db, actor)
            self._check_members(db, employee_ids)
            if db.execute("SELECT 1 FROM sellers WHERE folder_key=?", (folder.casefold(),)).fetchone():
                raise AuthError("This folder is already registered to a seller.", 409)
            # Reject case variants, aliases, reparse points and ASIN-shaped folders.
            matches = [entry for entry in root.iterdir() if entry.name.casefold() == folder.casefold()]
            if len(matches) > 1 or (matches and matches[0].name != folder):
                raise AuthError("Use the exact existing folder name, with no conflicting case variant.", 409)
            target = direct_child(root, folder)
            if target.exists():
                if not target.is_dir():
                    raise AuthError("The seller folder name is already used by a file.", 409)
                if not adopt_existing:
                    raise AuthError("Confirm adoption of the existing folder before assigning its data to a seller.", 409)
            else:
                if adopt_existing:
                    raise AuthError("The existing folder was not found.", 404)
                target.mkdir()
            seller_id = uuid.uuid4().hex
            db.execute("INSERT INTO sellers(id,name,folder,folder_key,active,created_at,created_by,storage_root) VALUES(?,?,?,?,1,?,?,?)",
                       (seller_id, name, folder, folder.casefold(), int(time.time()), actor, os.path.normcase(str(root.resolve()))))
            self._members(db, seller_id, employee_ids)
            self._audit(db, actor, seller_id, "seller_created", {"folder": folder, "employeeIds": sorted(set(employee_ids)),
                                                                "adopted": adopt_existing})
            return self._public(db, db.execute("SELECT * FROM sellers WHERE id=?", (seller_id,)).fetchone(), admin=True)

    def update(self, actor: str, seller_id: str, name: str, active: bool, employee_ids: list[str]) -> dict:
        name = _name(name)
        with self.auth._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.auth._require_admin(db, actor)
            row = db.execute("SELECT * FROM sellers WHERE id=?", (seller_id,)).fetchone()
            if not row:
                raise AuthError("Seller not found.", 404)
            self._check_members(db, employee_ids)
            previous = self._public(db, row, admin=True)
            db.execute("UPDATE sellers SET name=?,active=? WHERE id=?", (name, int(active), seller_id))
            self._members(db, seller_id, employee_ids)
            self._audit(db, actor, seller_id, "seller_updated",
                        {"previous": previous, "name": name, "active": active, "employeeIds": sorted(set(employee_ids))})
            return self._public(db, db.execute("SELECT * FROM sellers WHERE id=?", (seller_id,)).fetchone(), admin=True)

    def scope(self, actor: str, folder: str, *, write: bool = False) -> dict | None:
        """Resolve a request's folder against fresh account and assignment state.

        Administrators retain legacy access. Archived sellers are read-only to admins.
        A failed employee lookup deliberately does not reveal folder existence.
        """
        folder = validate_out_folder(folder)
        with self.auth._db() as db:
            user = self._workspace_user(db, actor)
            row = db.execute("SELECT * FROM sellers WHERE folder_key=?", (folder.casefold(),)).fetchone() if folder else None
            if user["role"] != "admin":
                if not row or not row["active"] or not db.execute(
                        "SELECT 1 FROM seller_members WHERE seller_id=? AND user_id=?", (row["id"], actor)).fetchone():
                    raise AuthError("Select a seller assigned to your account.", 403)
            if row and write and not row["active"]:
                raise AuthError("This seller is archived and cannot be changed.", 409)
            return self._public(db, row, admin=False) if row else None
