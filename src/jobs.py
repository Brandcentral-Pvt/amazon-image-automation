"""Durable, bounded local jobs with cooperative lifecycle controls.

SQLite records survive process restarts. A process lock prevents two servers
from driving the same browser/profile concurrently. Interrupted jobs require an
explicit retry; a retry resumes validated pipeline outputs instead of silently
submitting another image request after a crash.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from filelock import FileLock, Timeout

log = logging.getLogger("amz.jobs")
TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}
UNFINISHED = {"queued", "running", "pausing", "paused", "cancelling"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobConflict(ValueError):
    """The requested transition does not apply to the current job state."""


class JobStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL,
                created_at TEXT NOT NULL, record TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at)")
        os.chmod(self.path, 0o600)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=10000")
            # Connection.__exit__ commits or rolls back but does not close it.
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _write(db: sqlite3.Connection, record: dict[str, Any]) -> None:
        db.execute("UPDATE jobs SET status=?, record=? WHERE id=?",
                   (record["status"], json.dumps(record), record["id"]))

    @staticmethod
    def _new_record(kind: str, payload: dict[str, Any], *, retry_of: str | None = None,
                    parent_id: str | None = None) -> dict[str, Any]:
        asins = list(payload.get("asins", []))
        return {
            "id": f"job-{uuid.uuid4().hex}", "kind": kind, "asins": asins,
            "asin": ",".join(asins), "status": "queued", "progress": 0,
            "progressUnit": "asins" if kind == "scrape" else "images" if kind == "watermark" else "slots",
            "unitsCompleted": 0, "unitsTotal": len(asins) if kind == "scrape" else 0,
            "slotsCompleted": 0, "slotsFailed": 0, "slotsTotal": 0,
            "currentAsin": None, "currentSlot": None, "createdAt": utc_now(),
            "startedAt": None, "completedAt": None, "error": None,
            "retryOf": retry_of, "parentJobId": parent_id, "childJobId": None,
            "payload": payload, "results": {},
            "ownerId": payload.get("user_id"),
            "sellerId": payload.get("seller_id"), "outputFolder": payload.get("out", ""),
            "marketplace": payload.get("marketplace"),
        }

    @staticmethod
    def _insert(db, record):
        db.execute("INSERT INTO jobs(id,status,created_at,record) VALUES(?,?,?,?)",
                   (record["id"], record["status"], record["createdAt"], json.dumps(record)))

    def create(self, kind: str, payload: dict[str, Any], *, retry_of: str | None = None) -> dict[str, Any]:
        record = self._new_record(kind, payload, retry_of=retry_of)
        with self._lock, self._connect() as db:
            self._insert(db, record)
        return record

    def finish(self, job_id: str, change: Callable[[dict[str, Any]], None],
               followup: dict[str, Any] | None = None) -> dict[str, Any]:
        """Commit a completed scrape and its generation child atomically."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            found = db.execute("SELECT record FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not found:
                raise KeyError(job_id)
            record = json.loads(found["record"])
            change(record)
            if (followup and record["kind"] == "scrape" and
                    record["status"] in {"completed", "partial"} and not record.get("childJobId")):
                asins = list(dict.fromkeys(followup["asins"]))
                if not asins or not set(asins).issubset(record["asins"]):
                    raise ValueError("Follow-up ASINs must be a nonempty subset of the scrape job.")
                payload = {**record["payload"], "asins": asins, "force": False}
                child = self._new_record("generate", payload, parent_id=job_id)
                record["childJobId"] = child["id"]
                self._insert(db, child)
            self._write(db, record)
        return record

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT record FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row["record"]) if row else None

    def list(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT record FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                              (limit,)).fetchall()
        return [json.loads(row["record"]) for row in rows]

    def active_count(self) -> int:
        with self._lock, self._connect() as db:
            return db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running','pausing','paused','cancelling')").fetchone()[0]

    def records(self, *, unfinished: bool = False):
        """Stream all durable records for accurate totals, without a UI page limit."""
        query = "SELECT record FROM jobs"
        if unfinished:
            query += " WHERE status IN ('queued','running','pausing','paused','cancelling')"
        query += " ORDER BY created_at DESC, rowid DESC"
        with self._connect() as db:
            for row in db.execute(query):
                yield json.loads(row["record"])

    def mutate(self, job_id: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT record FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            record = json.loads(row["record"])
            change(record)
            self._write(db, record)
        return record

    def recover(self) -> None:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT record FROM jobs WHERE status IN ('running','pausing','paused','cancelling')").fetchall()
            for row in rows:
                record = json.loads(row["record"])
                # A deliberately paused job that never started remains paused.
                if record["status"] == "paused" and not record.get("startedAt"):
                    continue
                record.update(status="interrupted", completedAt=utc_now(),
                              error="The server stopped before this job finished. Retry to resume validated outputs.")
                self._write(db, record)

    def claim(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = [json.loads(row["record"]) for row in db.execute(
                "SELECT record FROM jobs WHERE status IN ('running','pausing','paused','cancelling')")]
            active = [row for row in active if row.get("startedAt")]
            def conflicts(candidate):
                owner = candidate.get("ownerId")
                folder = str(candidate.get("outputFolder") or "").casefold()
                for other in active:
                    other_folder = str(other.get("outputFolder") or "").casefold()
                    if (owner == other.get("ownerId") or not folder or not other_folder
                            or folder == other_folder
                            or candidate["kind"] == other["kind"] == "scrape"):
                        return True
                return False
            for row in db.execute("SELECT record FROM jobs WHERE status='queued' ORDER BY created_at,rowid"):
                record = json.loads(row["record"])
                if conflicts(record):
                    continue
                record.update(status="running", startedAt=utc_now())
                self._write(db, record)
                return record
        return None


def public_job(record: dict[str, Any]) -> dict[str, Any]:
    """Keep execution payloads and internal result bookkeeping off the API."""
    return {key: value for key, value in record.items() if key not in {"payload", "results"}}


class JobManager:
    def __init__(self, path: Path | str,
                 execute: Callable[[str, dict[str, Any], Callable, Callable], dict[str, Any]],
                 max_workers: int = 1):
        self.store = JobStore(path)
        self.execute = execute
        if type(max_workers) is not int or not 1 <= max_workers <= 3:
            raise ValueError("max_workers must be an integer from 1 to 3")
        self.max_workers = max_workers
        self._process_lock = FileLock(str(self.store.path) + ".worker.lock", thread_local=False)
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stopping.is_set())

    def start(self) -> None:
        if self.running:
            return
        if self._thread and self._thread.is_alive():
            raise RuntimeError("The previous worker is still stopping.")
        try:
            self._process_lock.acquire(timeout=0)
        except Timeout as exc:
            raise RuntimeError("A job worker already owns this database. Start one API server process only.") from exc
        try:
            self.store.recover()
            self._stopping.clear()
            self._thread = threading.Thread(target=self._loop, name="image-job-worker", daemon=True)
            self._thread.start()
        except BaseException:
            self._process_lock.release()
            raise

    def stop(self, timeout: float = 5) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def enqueue(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        record = self.store.create(kind, payload)
        self._wake.set()
        return public_job(record)

    def control(self, job_id: str, action: str, *, retry_scope: dict | None = None) -> dict[str, Any]:
        if action == "retry":
            previous = self.store.get(job_id)
            if not previous:
                raise KeyError(job_id)
            if previous["status"] not in {"failed", "partial", "cancelled", "interrupted"}:
                raise JobConflict("Only failed, partial, cancelled or interrupted jobs can be retried.")
            payload = {**previous["payload"], **(retry_scope or {})}
            if previous["kind"] == "generate":
                payload["force"] = False
            record = self.store.create(previous["kind"], payload, retry_of=job_id)
            self._wake.set()
            return public_job(record)

        def transition(record: dict[str, Any]) -> None:
            state = record["status"]
            if action == "pause" and state in {"queued", "running"}:
                record["status"] = "paused" if state == "queued" else "pausing"
            elif action == "resume" and state in {"paused", "pausing"}:
                record["status"] = "running" if record.get("startedAt") is not None else "queued"
            elif action == "cancel" and state in {"queued", "running", "paused", "pausing"}:
                if record.get("startedAt") is not None:
                    record["status"] = "cancelling"
                else:
                    record.update(status="cancelled", completedAt=utc_now())
            else:
                raise JobConflict(f"Cannot {action} a job in state {state}.")

        result = self.store.mutate(job_id, transition)
        self._wake.set()
        return public_job(result)

    def _checkpoint(self, job_id: str) -> None:
        from .pipeline import PipelineCancelled

        while True:
            if self._stopping.is_set():
                raise PipelineCancelled("Server shutdown interrupted the job.")
            record = self.store.get(job_id)
            if not record or record["status"] in {"cancelled", "cancelling"}:
                raise PipelineCancelled("Job cancelled by the operator.")
            if record["status"] == "pausing":
                def acknowledge(row):
                    if row["status"] == "pausing":
                        row["status"] = "paused"
                self.store.mutate(job_id, acknowledge)
            elif record["status"] != "paused":
                if record["status"] == "queued":
                    self.store.mutate(job_id, lambda row: row.update(status="running"))
                return
            self._wake.wait(0.15)
            self._wake.clear()

    def _event(self, job_id: str, event: dict[str, Any]) -> None:
        def apply(record: dict[str, Any]) -> None:
            kind = event.get("type") or event.get("event")
            asin = event.get("asin")
            slot = event.get("slot_id")
            if kind == "plan":
                total = int(event.get("slots_total", event.get("total", 0)) or 0)
                if total:
                    record["unitsTotal"] = total
                    if record["kind"] == "generate":
                        record["slotsTotal"] = total
            if asin:
                record["currentAsin"] = asin
            if kind == "slot_start":
                record["currentSlot"] = slot
            if kind in {"slot_complete", "image_complete"}:
                key = f"{asin}/{slot}"
                record["results"][key] = str(event.get("status", "failed"))
            if record["kind"] == "scrape" and kind in {"asin_complete", "asin_failed"}:
                record["results"][str(asin)] = "ok" if kind == "asin_complete" else "failed"
            if record["kind"] == "generate" and kind == "asin_failed":
                from .prompt_gallery import SLOT_IDS
                selected = (record["payload"].get("slotSelections") or {}).get(asin) or record["payload"].get("onlySlots") or SLOT_IDS
                for selected_slot in selected:
                    record["results"].setdefault(f"{asin}/{selected_slot}", "failed")
            successes = sum(value in {"ok", "completed", "removed", "no-mark"} for value in record["results"].values())
            failed = len(record["results"]) - successes
            record["unitsCompleted"] = len(record["results"])
            if record["kind"] == "generate":
                record["slotsCompleted"] = successes
                record["slotsFailed"] = failed
            total = record["unitsTotal"]
            if total:
                record["progress"] = min(100, round(record["unitsCompleted"] * 100 / total, 1))
        self.store.mutate(job_id, apply)

    def _run_one(self, record: dict[str, Any]) -> None:
        from .pipeline import PipelineCancelled

        job_id = record["id"]
        try:
            self._checkpoint(job_id)
            result = self.execute(record["kind"], record["payload"],
                                  lambda event: self._event(job_id, event),
                                  lambda: self._checkpoint(job_id))
            self._checkpoint(job_id)

            def finish(row):
                if row["status"] in {"cancelled", "cancelling"}:
                    row.update(status="cancelled", completedAt=utc_now(),
                               error="Cancelled at a safe checkpoint.")
                    return
                successes = int(result.get("ok", 0) or result.get("slots_ok", 0) or 0)
                failures = int(result.get("failed", 0) or result.get("slots_failed", 0) or 0)
                row["status"] = "partial" if failures and successes else "failed" if failures else "completed"
                row["completedAt"] = utc_now()
                row["currentSlot"] = None
                if row["status"] == "completed":
                    row["progress"] = 100
                if failures:
                    row["error"] = "Some work failed. Inspect ASIN and slot details, then retry."
                if row["kind"] == "generate":
                    row["slotsCompleted"] = int(result.get("slots_ok", row["slotsCompleted"]))
                    row["slotsFailed"] = int(result.get("slots_failed", row["slotsFailed"]))
                    row["unitsCompleted"] = row["slotsCompleted"] + row["slotsFailed"]
                    if row["unitsTotal"]:
                        row["progress"] = min(100, round(row["unitsCompleted"] * 100 / row["unitsTotal"], 1))
            self.store.finish(job_id, finish, result.get("generation_followup"))
            self._wake.set()
        except PipelineCancelled:
            interrupted = self._stopping.is_set()
            self.store.mutate(job_id, lambda row: row.update(
                status="interrupted" if interrupted else "cancelled", completedAt=utc_now(),
                error="Server stopped. Retry to resume validated outputs." if interrupted else "Cancelled at a safe checkpoint."))
        except Exception:
            log.exception("Job %s failed", job_id)
            def failure(row):
                if self._stopping.is_set():
                    row.update(status="interrupted", completedAt=utc_now(), error="Server stopped. Retry to resume validated outputs.")
                elif row["status"] in {"cancelled", "cancelling"}:
                    row.update(status="cancelled", completedAt=utc_now(), error="Job cancelled before further processing.")
                else:
                    row.update(status="failed", completedAt=utc_now(),
                               error="Job execution failed. Inspect local server logs and ASIN details before retrying.")
            self.store.mutate(job_id, failure)

    def _loop(self) -> None:
        try:
            with ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="image-job") as pool:
                futures = set()
                while not self._stopping.is_set():
                    for future in list(futures):
                        if future.done():
                            futures.remove(future)
                            future.result()
                    record = self.store.claim() if len(futures) < self.max_workers else None
                    if record:
                        futures.add(pool.submit(self._run_one, record))
                    else:
                        self._wake.wait(0.25)
                        self._wake.clear()
                # The executor waits for all unfinished jobs to reach a safe
                # checkpoint before the process-wide ownership lock is released.
        finally:
            self._process_lock.release()
