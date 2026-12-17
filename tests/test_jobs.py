"""Offline durability, concurrency and actual cooperative-control checks."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.jobs import JobConflict, JobManager, JobStore


def wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for the expected job state")


class DurableJobs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "jobs.sqlite3"
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            manager.stop(timeout=3)
        self.temp.cleanup()

    def manager(self, execute):
        manager = JobManager(self.path, execute)
        self.managers.append(manager)
        return manager

    def test_connections_close_after_commit_rollback_and_early_reader_close(self):
        connections = []
        connect = sqlite3.connect

        def tracked_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connections.append(connection)
            return connection

        with patch("src.jobs.sqlite3.connect", side_effect=tracked_connect):
            store = JobStore(self.path)
            job = store.create("generate", {"asins": ["B012345678"]})
            with self.assertRaisesRegex(RuntimeError, "abort transaction"):
                with store._connect() as db:
                    db.execute("DELETE FROM jobs")
                    raise RuntimeError("abort transaction")
            self.assertEqual(store.get(job["id"])["status"], "queued")
            self.assertEqual(store.active_count(), 1)
            self.assertEqual(len(store.list()), 1)
            store.mutate(job["id"], lambda row: row.update(status="paused"))
            self.assertIsNone(store.claim())
            store.recover()
            records = store.records()
            self.assertEqual(next(records)["id"], job["id"])
            records.close()

        for connection in connections:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                connection.execute("SELECT 1")

    def test_restart_preserves_history_and_marks_active_work_interrupted(self):
        store = JobStore(self.path)
        active = store.create("generate", {"asins": ["B012345678"]})
        claimed = store.claim()
        self.assertEqual(claimed["id"], active["id"])
        store.mutate(active["id"], lambda row: row.update(slotsCompleted=3, slotsTotal=8, progress=37.5))
        restarted = self.manager(lambda *_args: {"ok": 1})
        restarted.start()
        record = restarted.store.get(active["id"])
        self.assertEqual(record["status"], "interrupted")
        self.assertEqual(record["slotsCompleted"], 3)
        self.assertIn("Retry", record["error"])
        retry = restarted.control(active["id"], "retry")
        self.assertEqual(retry["retryOf"], active["id"])
        wait_until(lambda: restarted.store.get(retry["id"])["status"] == "completed")
        self.assertEqual(restarted.store.get(active["id"])["status"], "interrupted")

    def test_only_one_worker_can_own_database(self):
        first = self.manager(lambda *_args: {"ok": 1})
        second = self.manager(lambda *_args: {"ok": 1})
        first.start()
        with self.assertRaisesRegex(RuntimeError, "already owns"):
            second.start()

    def test_worker_serializes_jobs_and_reports_each_completed_slot(self):
        order = []
        simultaneous = 0
        peak = 0
        def execute(_kind, payload, event, checkpoint):
            nonlocal simultaneous, peak
            simultaneous += 1
            peak = max(peak, simultaneous)
            asin = payload["asins"][0]
            order.append(asin)
            event({"type": "plan", "slots_total": 2})
            for slot in ("01_hero_white", "02_back_view"):
                checkpoint()
                event({"type": "slot_start", "asin": asin, "slot_id": slot})
                event({"type": "slot_complete", "asin": asin, "slot_id": slot, "status": "ok"})
            simultaneous -= 1
            return {"ok": 1, "failed": 0, "slots_ok": 2, "slots_failed": 0}
        manager = self.manager(execute)
        one = manager.enqueue("generate", {"asins": ["B012345678"]})
        two = manager.enqueue("generate", {"asins": ["B012345679"]})
        manager.start()
        wait_until(lambda: manager.store.get(two["id"])["status"] == "completed")
        self.assertEqual(order, ["B012345678", "B012345679"])
        self.assertEqual(peak, 1)
        result = manager.store.get(one["id"])
        self.assertEqual((result["slotsCompleted"], result["slotsTotal"], result["progress"]), (2, 2, 100))

    def test_running_pause_resume_cancel_act_at_checkpoints(self):
        entered = threading.Event()
        passed = threading.Event()
        release = threading.Event()
        def execute(_kind, _payload, event, checkpoint):
            event({"type": "plan", "slots_total": 2})
            event({"type": "slot_complete", "asin": "B012345678", "slot_id": "01_hero_white", "status": "ok"})
            entered.set()
            while not release.wait(0.01):
                checkpoint()
            checkpoint()
            passed.set()
            return {"ok": 1, "slots_ok": 2}
        manager = self.manager(execute)
        job = manager.enqueue("generate", {"asins": ["B012345678"]})
        manager.start()
        self.assertTrue(entered.wait(2))
        manager.control(job["id"], "pause")
        wait_until(lambda: manager.store.get(job["id"])["status"] == "paused")
        self.assertFalse(passed.is_set())
        self.assertEqual(manager.store.get(job["id"])["progress"], 50)
        manager.control(job["id"], "resume")
        wait_until(lambda: manager.store.get(job["id"])["status"] == "running")
        manager.control(job["id"], "cancel")
        wait_until(lambda: manager.store.get(job["id"])["status"] == "cancelled")
        self.assertFalse(passed.is_set())
        self.assertEqual(manager.store.get(job["id"])["slotsCompleted"], 1)
        release.set()

    def test_failed_slot_retry_events_replace_counts_instead_of_double_counting(self):
        manager = self.manager(lambda *_args: {"ok": 1})
        job = manager.enqueue("generate", {"asins": ["B012345678"]})
        manager._event(job["id"], {"type": "plan", "slots_total": 1})
        for state in ("failed", "ok"):
            manager._event(job["id"], {"type": "slot_complete", "asin": "B012345678", "slot_id": "hero", "status": state})
        record = manager.store.get(job["id"])
        self.assertEqual((record["slotsCompleted"], record["slotsFailed"], record["unitsCompleted"]), (1, 0, 1))

    def test_queued_cancel_does_not_execute_and_invalid_transition_fails(self):
        calls = []
        manager = self.manager(lambda *_args: calls.append(True))
        job = manager.enqueue("generate", {"asins": ["B012345678"]})
        manager.control(job["id"], "cancel")
        manager.start()
        self.assertEqual(manager.store.get(job["id"])["status"], "cancelled")
        self.assertEqual(calls, [])
        with self.assertRaises(JobConflict):
            manager.control(job["id"], "resume")

    def test_retry_of_forced_generation_preserves_successful_outputs(self):
        manager = self.manager(lambda *_args: {"ok": 1})
        job = manager.enqueue("generate", {"asins": ["B012345678"], "force": True,
                                           "notes": "Preserve the product", "onlySlots": ["01_hero_white"]})
        manager.store.mutate(job["id"], lambda row: row.update(status="partial"))
        retry = manager.control(job["id"], "retry")
        payload = manager.store.get(retry["id"])["payload"]
        self.assertFalse(payload["force"])
        self.assertEqual(payload["onlySlots"], ["01_hero_white"])
        self.assertEqual(payload["notes"], "Preserve the product")
        self.assertTrue(manager.store.get(job["id"])["payload"]["force"])


if __name__ == "__main__":
    unittest.main()


def test_scrape_followup_is_linked_and_atomic(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    parent = store.create("scrape", {"asins": ["B012345678", "B023456789"], "out": "seller-a", "user_id": "default"})
    assert store.claim()["id"] == parent["id"]
    finished = store.finish(parent["id"], lambda row: row.update(status="partial"),
                            {"asins": ["B012345678"]})
    assert finished["childJobId"]
    child = store.get(finished["childJobId"])
    assert child["parentJobId"] == parent["id"]
    assert child["kind"] == "generate"
    assert child["payload"] == {"asins": ["B012345678"], "out": "seller-a", "user_id": "default", "force": False}
    # Re-entering completion cannot enqueue a duplicate child.
    store.finish(parent["id"], lambda row: row.update(status="partial"), {"asins": ["B012345678"]})
    assert len(store.list()) == 2
    reopened = JobStore(store.path)
    assert reopened.claim()["id"] == child["id"]


def test_cancelled_scrape_never_schedules_generation(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    parent = store.create("scrape", {"asins": ["B012345678"]})
    store.claim()
    result = store.finish(parent["id"], lambda row: row.update(status="cancelled"),
                          {"asins": ["B012345678"]})
    assert result["childJobId"] is None
    assert len(store.list()) == 1


def test_parallel_workers_isolate_owner_seller_and_cancel(tmp_path):
    entered = set()
    guard = threading.Lock()
    release = threading.Event()

    def execute(kind, payload, event, checkpoint):
        with guard:
            entered.add(payload["asins"][0])
        while not release.wait(.01):
            checkpoint()
        checkpoint()
        return {"ok": 1}

    manager = JobManager(tmp_path / "jobs.sqlite3", execute, max_workers=3)
    a = manager.enqueue("generate", {"asins": ["A"], "out": "seller-a", "user_id": "u1"})
    same_user = manager.enqueue("generate", {"asins": ["B"], "out": "seller-b", "user_id": "u1"})
    same_seller = manager.enqueue("generate", {"asins": ["C"], "out": "SELLER-A", "user_id": "u2"})
    independent = manager.enqueue("generate", {"asins": ["D"], "out": "seller-d", "user_id": "u3"})
    manager.start()
    try:
        wait_until(lambda: entered == {"A", "D"})
        assert manager.store.get(same_user["id"])["status"] == "queued"
        assert manager.store.get(same_seller["id"])["status"] == "queued"
        manager.control(a["id"], "pause")
        wait_until(lambda: manager.store.get(a["id"])["status"] == "paused")
        assert manager.store.get(same_user["id"])["status"] == "queued"
        manager.control(a["id"], "cancel")
        wait_until(lambda: manager.store.get(a["id"])["status"] == "cancelled")
        wait_until(lambda: {"B", "C"}.issubset(entered))
        assert manager.store.get(independent["id"])["status"] == "running"
        release.set()
        wait_until(lambda: manager.store.get(independent["id"])["status"] == "completed")
    finally:
        release.set()
        manager.stop()


def test_scrapers_and_default_workspace_are_exclusive(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    scrape = store.create("scrape", {"out": "seller-a", "user_id": "u1"})
    waiting = store.create("scrape", {"out": "seller-b", "user_id": "u2"})
    legacy = store.create("generate", {"out": "", "user_id": "u3"})
    other = store.create("generate", {"out": "seller-c", "user_id": "u4"})
    assert store.claim()["id"] == scrape["id"]
    assert store.claim()["id"] == other["id"]
    assert store.claim() is None
    store.mutate(scrape["id"], lambda row: row.update(status="completed"))
    assert store.claim()["id"] == waiting["id"]
    assert store.get(legacy["id"])["status"] == "queued"
