"""Atomic CSV or Google Sheets job tracking with explicit disabled mode."""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Any

from filelock import FileLock

from .config import Config
from .utils import atomic_write_bytes, direct_child, ensure_dir, log, utc_now

DEFAULT_COLUMNS = ["asin", "status", "product_title", "brand", "base_images_found",
                   "slots_done", "bundle_path", "error", "updated_at"]


def _col_letter(n: int) -> str:
    text = ""
    while n:
        n, remainder = divmod(n - 1, 26)
        text = chr(65 + remainder) + text
    return text


class Tracker:
    columns: list[str] = DEFAULT_COLUMNS

    def upsert(self, job: dict[str, Any]) -> None:
        raise NotImplementedError

    def _row(self, job: dict[str, Any], columns: list[str] | None = None) -> list[str]:
        values = {**job, "updated_at": job.get("updated_at") or utc_now()}
        # Product copy is untrusted spreadsheet data, never an executable formula.
        def cell(value):
            text = str(value)
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
        return [cell(values.get(c, "")) for c in (columns or self.columns)]


class NullTracker(Tracker):
    def upsert(self, job: dict[str, Any]) -> None:
        pass


class CsvTracker(Tracker):
    def __init__(self, path: str | Path, columns: list[str] | None = None):
        self.path = Path(path)
        self.columns = list(columns or DEFAULT_COLUMNS)
        if "asin" not in self.columns or len(set(self.columns)) != len(self.columns):
            raise ValueError("Tracking columns must be unique and include asin")
        ensure_dir(self.path.parent)
        self.lock = FileLock(str(self.path) + ".lock", timeout=30)
        with self.lock:
            if not self.path.exists():
                self._write(self.columns, [])

    def _write(self, header: list[str], rows: list[list[str]]) -> None:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)
        atomic_write_bytes(self.path, stream.getvalue().encode("utf-8"))

    def upsert(self, job: dict[str, Any]) -> None:
        with self.lock:
            with self.path.open(newline="", encoding="utf-8") as stream:
                rows = list(csv.reader(stream))
            header = rows[0] if rows else self.columns
            if "asin" not in header or len(set(header)) != len(header):
                raise ValueError("Existing CSV has an invalid header; refusing to corrupt it")
            asin_index = header.index("asin")
            body = [row for row in rows[1:] if row and
                    (len(row) <= asin_index or row[asin_index] != str(job.get("asin", "")))]
            body.append(self._row(job, header))
            self._write(header, body)


class SheetsTracker(Tracker):
    def __init__(self, cfg: Config):
        import gspread
        from google.oauth2.service_account import Credentials
        self.columns = list(cfg.get("sheet.columns", DEFAULT_COLUMNS) or DEFAULT_COLUMNS)
        if "asin" not in self.columns:
            raise ValueError("Tracking columns must include asin")
        credentials = cfg.get("sheet.credentials_file") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
        path = cfg.resolve(credentials)
        if not path.is_file() and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            path = cfg.resolve(os.environ["GOOGLE_APPLICATION_CREDENTIALS"])
        creds = Credentials.from_service_account_file(str(path), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.client = gspread.authorize(creds)
        self.sheet = self.client.open_by_key(cfg.get("sheet.spreadsheet_id")).worksheet(cfg.get("sheet.worksheet_name", "ASIN Jobs"))
        existing = self.sheet.row_values(1)
        if not existing:
            self.sheet.update(range_name="A1", values=[self.columns], value_input_option="RAW")
        elif set(existing) != set(self.columns):
            raise ValueError("Existing Google Sheet columns do not match configuration")
        else:
            self.columns = existing

    def upsert(self, job: dict[str, Any]) -> None:
        asin_column = self.columns.index("asin") + 1
        values = self.sheet.col_values(asin_column)
        try:
            index = values.index(str(job["asin"])) + 1
        except ValueError:
            index = max(2, len(values) + 1)
        self.sheet.update(range_name=f"A{index}:{_col_letter(len(self.columns))}{index}",
                          values=[self._row(job)], value_input_option="RAW")


def tracking_csv_path(cfg: Config) -> Path:
    # An ASIN may exist in multiple sellers. A globally keyed CSV or shared
    # Google sheet would overwrite data and leak titles/status across sellers.
    if cfg.out_folder:
        return direct_child(cfg.out_root(), "tracking.csv")
    return cfg.resolve(cfg.get("sheet.csv_path", "data/tracking.csv"))


def build_tracker(cfg: Config) -> Tracker:
    if not cfg.get("sheet.enabled", True):
        return NullTracker()
    if cfg.out_folder:
        return CsvTracker(tracking_csv_path(cfg), cfg.get("sheet.columns", DEFAULT_COLUMNS))
    backend = str(cfg.get("sheet.backend", "csv")).lower()
    if backend not in {"csv", "gspread"}:
        raise ValueError("sheet.backend must be csv or gspread")
    if backend == "gspread":
        try:
            return SheetsTracker(cfg)
        except Exception as exc:
            log.error("Google Sheets unavailable (%s); using the configured CSV fallback", exc)
    return CsvTracker(tracking_csv_path(cfg),
                      cfg.get("sheet.columns", DEFAULT_COLUMNS))
