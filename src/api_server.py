"""Authenticated local API and durable jobs for the Gemini image pipeline.

Run with ``python -m src.api_server``. The default listener is loopback only.
The dashboard uses individual accounts and revocable server-side sessions.
"""
from __future__ import annotations

import copy
import csv
import json
import logging
import ipaddress
import mimetypes
import re
import shutil
import tempfile
import threading
import time
import zipfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from filelock import Timeout
from pydantic import Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from .auth import AuthError, AuthStore, auth_path
from .sellers import SellerStore, seller_folder
from .tracker import tracking_csv_path
from .api_settings import SettingsUpdate, StrictModel, persist_settings, public_settings, validate_cdp_url
from .config import Config, ConfigError, load_config, validate_out_folder
from .browser import _gemini_cdp_endpoint
from .gemini_session import (cdp_reachable, dedicated_profile_dir, open_automation_chrome,
                             open_normal_login, verify_chatgpt_ui, verify_gemini_ui)
from .jobs import JobConflict, JobManager, UNFINISHED, public_job, utc_now
from .pipeline import Pipeline, PipelineCancelled, write_bundle_index
from . import shot_examples
from .marketplaces import (active_ids, export_jpeg, product_for,
                           profile_for, scoped_market_config, validate_marketplace, scoped_master_config, preview_digest)
from .provenance import current_proof as _current_proof
from .prompt_gallery import SLOT_IDS
from .utils import PROJECT_ROOT, direct_child, image_fingerprint, operation_lock as pipeline_lock, read_json, sha256_file, verify_generated_image, write_json
from .worker_profiles import worker_mode, worker_config, assert_worker_browser, topology
from .wm_clean import _engine_dir, _resolve_model, clean_generated_image

log = logging.getLogger("amz.api")
ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")
SLOT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
bearer = HTTPBearer(auto_error=False)


def api_ok(data: Any = None, message: str = "") -> dict:
    return {"success": True, "data": data, "error": None, "message": message}


def api_error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"success": False, "data": None, "error": message, "message": message})


def normalize_asin(value: str) -> str:
    if not isinstance(value, str) or not ASIN_PATTERN.fullmatch(value.strip().upper()):
        raise ValueError("ASIN must contain exactly 10 letters or digits.")
    return value.strip().upper()


def normalize_slot(value: str) -> str:
    if not isinstance(value, str) or not SLOT_PATTERN.fullmatch(value):
        raise ValueError("Slot ID must contain only letters, digits, underscores or hyphens.")
    return value


class ASINRequest(StrictModel):
    asins: list[str] = Field(min_length=1, max_length=1000)
    out: str = Field(default="", max_length=64)

    @field_validator("asins")
    @classmethod
    def valid_asins(cls, values):
        return list(dict.fromkeys(normalize_asin(value) for value in values))

    @field_validator("out")
    @classmethod
    def valid_out(cls, value):
        return validate_out_folder(value)



class ScrapeRequest(ASINRequest):
    scrapeOnly: bool = False


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class CreateUserRequest(LoginRequest):
    name: str = Field(min_length=1, max_length=100)
    role: Literal["admin", "employee"] = "employee"


class UpdateUserRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    role: Literal["admin", "employee"]
    active: bool


class PasswordRequest(StrictModel):
    password: str = Field(min_length=15, max_length=128)


class ChangePasswordRequest(PasswordRequest):
    currentPassword: str = Field(min_length=1, max_length=128)


Marketplace = Literal["amazon", "myntra", "flipkart", "ajio"]


class MarketplacePreviewRequest(ASINRequest):
    marketplace: Marketplace
    qualityTier: Literal["standard", "highQuality", "highRes"] | None = None


class GenerateRequest(ASINRequest):
    marketplace: Marketplace | None = None
    qualityTier: Literal["standard", "highQuality", "highRes"] | None = None
    slotSelections: dict[str, list[str]] | None = None
    profileDigests: dict[str, str] | None = None
    notes: str = Field(default="", max_length=10000)
    onlySlots: list[str] | None = Field(default=None, min_length=1, max_length=8)
    force: bool = False

    @field_validator("onlySlots")
    @classmethod
    def valid_slots(cls, values):
        return list(dict.fromkeys(normalize_slot(value) for value in values)) if values else values


class ExportTarget(StrictModel):
    marketplace: Marketplace
    qualityTier: Literal["standard", "highQuality", "highRes"] | None = None


class ExampleUpload(StrictModel):
    content: str = Field(min_length=1, max_length=7_000_000)


class ExampleRemove(StrictModel):
    id: str


class DownloadRequest(ASINRequest):
    """Generated images of one or more products, packed into a single ZIP."""
    asins: list[str] = Field(min_length=1, max_length=200)
    slotIds: list[str] | None = Field(default=None, min_length=1, max_length=100)
    approvedOnly: bool = False
    marketplace: Marketplace | None = None
    qualityTier: Literal["standard", "highQuality", "highRes"] | None = None
    exportTargets: list[ExportTarget] | None = Field(default=None, min_length=1, max_length=4)
    requireMain: bool = False

    @field_validator("slotIds")
    @classmethod
    def valid_slots(cls, values):
        return list(dict.fromkeys(normalize_slot(value) for value in values)) if values else values


class OutputFolderRequest(StrictModel):
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        name = validate_out_folder(value)
        if not name:
            raise ValueError("Enter a folder name.")
        # A ten-character name would be listed as a product, not as a folder.
        if ASIN_PATTERN.fullmatch(name.upper()):
            raise ValueError("A folder name cannot look like an ASIN (ten letters or digits).")
        return name


class CreateSellerRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    folder: str = Field(min_length=1, max_length=64)
    employeeIds: list[str] = Field(default_factory=list, max_length=1000)
    adoptExisting: bool = False

    @field_validator("folder")
    @classmethod
    def valid_folder(cls, value):
        return seller_folder(value)


class UpdateSellerRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    active: bool = True
    employeeIds: list[str] = Field(max_length=1000)


class JobControlRequest(StrictModel):
    jobId: str = Field(min_length=1, max_length=80, pattern=r"^job-[a-f0-9]+$")
    action: Literal["pause", "resume", "cancel", "retry"]


class SettingsRequest(StrictModel):
    settings: SettingsUpdate


class ReviewRequest(StrictModel):
    approved: bool
    notes: str = Field(default="", max_length=2000)
    slot_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("slot_ids")
    @classmethod
    def valid_slots(cls, values):
        return list(dict.fromkeys(normalize_slot(value) for value in values)) if values else values


def _safe_detail(value: Any) -> str:
    text = str(value or "")[:1500]
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)(authorization|api[_-]?key|token|password)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", text)
    text = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[redacted]@", text)
    return text


def _scoped_config(base: Config, folder: str | None) -> Config:
    """A per-request/job config scoped to <output.root>/<folder>."""
    text = validate_out_folder(folder)
    if not text:
        return base
    scoped = Config(copy.deepcopy(base.data), base.path)
    return scoped.set_out_folder(text)


def _asin_dir(cfg: Config, asin: str) -> Path:
    asin = normalize_asin(asin)
    return cfg.asin_dir(asin)


def _asin_location(cfg: Config, asin: str) -> Path:
    """Return the ASIN directory, checking marketplace-scoped subdirectories.

    The same product can have separate plans, slots and generated images under
    ``<output.root>/<out>/marketplaces/<marketplace>/<ASIN>``. When no manifest
    exists at the top-level ASIN directory, look for one there.
    """
    directory = _asin_dir(cfg, asin)
    if cfg.get("studio.marketplace_profile.sharedMaster"):
        return directory
    if directory.is_dir() and (directory / "manifest.json").is_file():
        return directory
    root = cfg.out_root().resolve()
    marketplaces_dir = root / "marketplaces"
    if marketplaces_dir.is_dir():
        for mp_dir in marketplaces_dir.iterdir():
            if not mp_dir.is_dir() or mp_dir.is_symlink():
                continue
            candidate = mp_dir / asin
            if (candidate.is_dir() and not candidate.is_symlink()
                    and (candidate / "manifest.json").is_file()):
                return candidate
    return directory


def _manifest(cfg: Config, asin: str) -> dict:
    directory = _asin_location(cfg, asin)
    path = directory / "manifest.json"
    if path.is_symlink() or not path.resolve().is_relative_to(directory):
        raise ValueError("Manifest path is outside its ASIN directory.")
    result = read_json(path, {})
    return result if isinstance(result, dict) else {}


def _product(cfg: Config, asin: str) -> dict:
    directory = cfg.source_asin_dir(asin)
    path = directory / "product.json"
    if path.is_symlink() or not path.resolve().is_relative_to(directory):
        raise ValueError("Product path is outside its ASIN directory.")
    result = read_json(path, {})
    return result if isinstance(result, dict) else {}


def _image_path(cfg: Config, asin: str, slot: dict) -> Path | None:
    filename = slot.get("file")
    if not isinstance(filename, str) or not filename or "\\" in filename:
        return None
    candidate = Path(filename)
    if candidate.is_absolute() or any(part in {".", ".."} or part.startswith(".") for part in candidate.parts):
        return None
    if len(candidate.parts) == 1:
        candidate = Path("generated") / candidate
    if len(candidate.parts) != 2 or candidate.parts[0] != "generated" or candidate.suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    directory = _asin_location(cfg, asin)
    path = (directory / candidate).resolve()
    if not path.is_relative_to(directory / "generated") or not path.is_file():
        return None
    return path


def _digest(path: Path) -> str:
    # Timestamps can be restored, and Windows ctime is creation time.
    # Always read the bytes before reusing expensive decoded image checks.
    return sha256_file(path)


@lru_cache(maxsize=2048)
def _checked_image(path: str, digest: str, width: int, height: int) -> dict:
    try:
        return verify_generated_image(path, targets=[width / height],
                                      expected_size=(width, height), expected_format="PNG")
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"Image validation failed: {exc}"}


def _technical_state(cfg: Config, slot: dict, path: Path | None, source_current: bool,
                     expected_input: str | None) -> tuple[str, str]:
    state = slot.get("status", "pending")
    if state == "failed":
        return "failed", _safe_detail(slot.get("error"))
    if not source_current and state != "pending":
        return "stale", "The source scrape is not current. Scrape and generate this ASIN again."
    if state != "ok":
        return (state if state in {"pending", "generating", "stale", "failed"} else "pending", _safe_detail(slot.get("error")))
    if not path:
        return "failed", "The generated file is missing or outside its permitted directory."
    if not all(slot.get(key) for key in ("file_sha256", "image_fingerprint", "input_digest")):
        return "stale", "This legacy output lacks verified fingerprints. Run generation to validate it."
    if not expected_input or expected_input != slot["input_digest"]:
        return "stale", "The source, saved prompt or output settings changed. Regenerate this slot before approval."
    digest = _digest(path)
    quality = _checked_image(str(path), digest,
                             int(cfg.get("studio.panel_width", 1536)), int(cfg.get("studio.panel_height", 2048)))
    if not quality["ok"]:
        return "failed", _safe_detail(quality["reason"])
    if (digest != slot["file_sha256"] or quality["sha256"] != digest
            or quality["fingerprint"] != slot["image_fingerprint"]):
        return "stale", "The generated file changed after validation. Regenerate it before approval."
    return "completed", ""


def _review(slot: dict, image_path: Path | None, technical_current: bool) -> dict:
    result = slot.get("review") or {}
    if (not technical_current or not image_path or result.get("status") not in {"approved", "rejected"}
            or not result.get("file_sha256") or result.get("file_sha256") != _digest(image_path)):
        return {"status": "pending", "notes": "", "at": None}
    return result


def _watermark(slot: dict) -> dict:
    result = slot.get("watermark_final") or slot.get("watermark") or {}
    return {**result, "status": "ghost" if result.get("ghost") else result.get("status", "unverified")}


def _tracking_rows(cfg: Config) -> list[dict]:
    path = tracking_csv_path(cfg)
    if not path.is_file() or path.is_symlink():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _catalog(cfg: Config) -> list[dict]:
    from .prompts import load_studio
    slots, _rules = load_studio(cfg)
    return [{"id": slot.id, "order": slot.order, "title": slot.title,
             "intent": slot.intent, "targetFile": slot.file,
             "source": "aiie"} for slot in slots]


def _slots(cfg: Config, asin: str) -> list[dict]:
    manifest = _manifest(cfg, asin)
    if not manifest and not _product(cfg, asin):
        raise HTTPException(404, "ASIN not found.")
    saved = manifest.get("slots", {})
    specs = {item["id"]: item for item in _catalog(cfg)}
    source_current, expected_inputs = _current_proof(cfg, asin, manifest)
    result = []
    for slot_id, spec in specs.items():
        data = saved.get(slot_id, {})
        path = _image_path(cfg, asin, data)
        status, validation_detail = _technical_state(cfg, data, path, source_current, expected_inputs.get(slot_id))
        review = _review(data, path, status == "completed")
        watermark = _watermark(data)
        query = {"out": cfg.out_folder} if cfg.out_folder else {}
        profile = cfg.get("studio.marketplace_profile")
        if profile:
            query["marketplace"] = getattr(cfg, "_display_marketplace", "amazon") if profile.get("sharedMaster") else profile["marketplace"]
        from urllib.parse import urlencode
        suffix = "?" + urlencode(query) if query else ""
        result.append({**spec, "status": status, "file": data.get("file"),
                       "validationDetail": validation_detail,
                       "visualQa": data.get("visual_qa"),
                       "imageUrl": (f"/api/asins/{asin}/slots/{slot_id}/image{suffix}"
                                    if path else None),
                       "imageVersion": _digest(path) if path else None,
                       "watermarkStatus": watermark["status"], "watermarkDetail": _safe_detail(watermark.get("detail")),
                       "attempts": data.get("attempts", 0), "error": _safe_detail(data.get("error")) or None,
                       "generatedAt": data.get("at"), "reviewStatus": review["status"],
                       "reviewNotes": review.get("notes", ""), "reviewedAt": review.get("at")})
    return sorted(result, key=lambda item: item["order"])


def _job_in_scope(job: dict, settings: Config) -> bool:
    payload = job.get("payload") or {}
    return (str(payload.get("out") or "") == settings.out_folder and
            (not settings.seller_id or payload.get("seller_id") == settings.seller_id))


def _asin_records(cfg: Config, manager: JobManager) -> list[dict]:
    rows = {}
    # Only discover ASINs that actually exist in the scoped output folder
    root = cfg.out_root().resolve()
    if root.exists():
        for directory in root.iterdir():
            if (directory.is_dir() and ASIN_PATTERN.fullmatch(directory.name) and not directory.is_symlink()
                    and not getattr(directory, "is_junction", lambda: False)()):
                rows[directory.name] = {"marketplace": None}
        # Also discover ASINs scoped under marketplaces/<marketplace>/<ASIN>
        # so the same product can appear once per marketplace with its own
        # slots, plan and generated images.
        marketplaces_dir = root / "marketplaces"
        if marketplaces_dir.is_dir():
            for mp_dir in marketplaces_dir.iterdir():
                if not mp_dir.is_dir() or mp_dir.is_symlink():
                    continue
                for directory in mp_dir.iterdir():
                    if (directory.is_dir() and ASIN_PATTERN.fullmatch(directory.name)
                            and not directory.is_symlink()
                            and not getattr(directory, "is_junction", lambda: False)()):
                        rows[directory.name] = {"marketplace": mp_dir.name}
    # Supplement with tracking CSV metadata (only for ASINs that exist in this folder)
    for row in _tracking_rows(cfg):
        try:
            asin = normalize_asin(row.get("asin", ""))
        except ValueError:
            continue
        if asin in rows:
            rows[asin] = row
    active = {}
    latest_jobs = {}
    for job in manager.store.records():
        if not _job_in_scope(job, cfg):
            continue
        for asin in job["asins"]:
            if asin not in rows and job["status"] not in UNFINISHED:
                continue  # Do not resurrect historical ASINs with removed files.
            rows.setdefault(asin, {})
            latest_jobs.setdefault(asin, job)
            if job["status"] in UNFINISHED and asin not in active:
                active[asin] = job
    result = []
    for asin, row in rows.items():
        try:
            product_cfg = cfg
            product = _product(cfg, asin)
            if product and product.get("scrape_status") == "ok":
                if (cfg.source_asin_dir(asin) / "catalog-master" / "manifest.json").is_file():
                    product_cfg = scoped_master_config(cfg, asin)
            manifest = _manifest(product_cfg, asin)
            product = product or manifest.get("product", {})
        except ValueError:
            continue
        saved = manifest.get("slots", {})
        shared = bool(product_cfg.get("studio.marketplace_profile.sharedMaster"))
        ids = active_ids(product_cfg)
        if shared:
            ids = [sid for sid in ids if sid in saved or sid in manifest.get("selected_slots", [])]
        total_expected = len(ids)
        source_current, expected_inputs = _current_proof(product_cfg, asin, manifest)
        valid = []
        for slot_id in ids:
            slot = saved.get(slot_id, {})
            path = _image_path(product_cfg, asin, slot)
            technical, _detail = _technical_state(product_cfg, slot, path, source_current, expected_inputs.get(slot_id))
            valid.append((slot, path, technical))
        completed = sum(technical == "completed" for slot, path, technical in valid)
        failed = sum(technical == "failed" for slot, path, technical in valid)
        approved = sum(_review(slot, path, technical == "completed")["status"] == "approved" for slot, path, technical in valid)
        rejected = sum(_review(slot, path, technical == "completed")["status"] == "rejected" for slot, path, technical in valid)
        state = "generated" if completed == total_expected and total_expected else "partial" if completed else "failed" if failed else "scraped" if product.get("scrape_status") == "ok" else row.get("status", "pending")
        if manifest.get("stages", {}).get("scrape", {}).get("status") == "failed" or product.get("scrape_status") == "failed":
            state = "failed"
        elif not completed and any(technical == "stale" for slot, path, technical in valid):
            state = "stale"
        if not manifest and not product and asin in latest_jobs:
            state = latest_jobs[asin]["status"]
        job = active.get(asin)
        if job:
            state = {"generate": "generating", "scrape": "scraping", "watermark": "cleaning"}[job["kind"]] if job["status"] in {"running", "pausing", "cancelling"} else job["status"]
        review_state = "approved" if total_expected and approved == total_expected else "rejected" if rejected and not approved else "mixed" if approved or rejected else "pending"
        bases = _asin_dir(cfg, asin) / "base_images"
        image_count = sum(p.is_file() and not p.is_symlink() and p.suffix.lower() in IMAGE_EXTENSIONS for p in bases.iterdir()) if bases.is_dir() and not bases.is_symlink() else 0
        result.append({"asin": asin, "title": product.get("title") or row.get("product_title", ""),
                       "brand": product.get("brand") or row.get("brand", ""), "category": product.get("category", ""),
                       "marketplace": "amazon" if shared else row.get("marketplace"),
                       "price": product.get("price") or None, "status": state, "imageCount": image_count,
                       "slotsCompleted": completed, "slotsTotal": total_expected,
                       "createdAt": manifest.get("created_at") or row.get("updated_at", ""),
                       "updatedAt": manifest.get("updated_at") or row.get("updated_at", ""),
                       "lastError": _safe_detail(row.get("error") or manifest.get("stages", {}).get("generate", {}).get("error")) or None,
                       "reviewStatus": review_state, "approvedSlots": approved, "rejectedSlots": rejected})
    return sorted(result, key=lambda row: (row["updatedAt"], row["asin"]), reverse=True)


def _probe_cdp(url: str) -> bool:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    target = validate_cdp_url(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(target + "/json/version", timeout=1.5) as response:
            data = json.loads(response.read(65537))
            return isinstance(data, dict) and bool(data.get("webSocketDebuggerUrl"))
    except (OSError, ValueError, urllib.error.URLError):
        return False


@contextmanager
def _write_lock(cfg: Config):
    try:
        with pipeline_lock(cfg, timeout=0):
            yield
    except Timeout:
        raise HTTPException(409, "Another pipeline process is working. Finish or cancel it before modifying files or settings.") from None


def _clean_batch(settings: Config, payload: dict, event: Callable, control: Callable) -> dict:
    from .wm_clean import reconcile_cleaned_slot
    if not settings.get("watermark.enabled", False):
        raise ValueError("Watermark cleanup is disabled.")
    images = []
    proofs = {}
    missing = 0
    for asin in payload["asins"]:
        manifest = _manifest(settings, asin)
        source_current, inputs = _current_proof(settings, asin, manifest)
        generation_current, generations = _current_proof(settings, asin, manifest, include_watermark=False)
        proofs[asin] = (source_current and generation_current, inputs, generations)
        found = 0
        for slot_id, slot in manifest.get("slots", {}).items():
            if slot_id not in SLOT_IDS:
                continue
            path = _image_path(settings, asin, slot)
            if path:
                images.append((asin, slot_id, path))
                found += 1
        if not found:
            missing += 1
            event({"type": "asin_failed", "asin": asin, "error": "No generated images available for cleanup."})
    event({"type": "plan", "total": len(images)})
    good, bad = 0, missing
    for asin, slot_id, path in images:
        control()
        event({"type": "slot_start", "asin": asin, "slot_id": slot_id})
        result = clean_generated_image(path, settings)
        manifest = _manifest(settings, asin)
        slot = manifest["slots"][slot_id]
        source_current, inputs, generations = proofs[asin]
        success = reconcile_cleaned_slot(slot, path, result, settings,
                                         source_current=source_current, expected_input=inputs.get(slot_id),
                                         expected_generation=generations.get(slot_id))
        manifest["updated_at"] = utc_now()
        write_json(_asin_dir(settings, asin) / "manifest.json", manifest)
        write_bundle_index(settings, asin, manifest)
        good += int(success)
        bad += int(not success)
        event({"type": "image_complete", "asin": asin, "slot_id": slot_id,
               "status": "ok" if success else "failed"})
    return {"ok": good, "failed": bad}


def create_app(*, config_loader: Callable[[], Config] | None = None,
               project_root: Path | None = None,
               job_executor: Callable | None = None, start_worker: bool = True) -> FastAPI:
    root = (project_root or PROJECT_ROOT).resolve()
    config = config_loader or load_config
    operation_lock = threading.RLock()
    current_config: list[Config | None] = [None]
    gemini_check: dict[str, Any] = {}
    worker_checks: dict[str, dict] = {}
    initial_topology: list[tuple | None] = [None]

    def cfg() -> Config:
        settings = current_config[0] or config()
        if initial_topology[0] is not None and topology(settings) != initial_topology[0]:
            raise ConfigError("Worker topology changed. Restart the API before submitting or controlling work.")
        return settings

    def scoped_settings(request: Request, out: str = "", *, write: bool = False) -> Config:
        try:
            if write:
                request.state.user = request.app.state.auth.session(request.state.session_token)
            sellers = request.app.state.sellers
            base = cfg()
            sellers.assert_storage(base.out_root())
            seller = sellers.scope(request.state.user["id"], out, write=write)
            settings = _scoped_config(base, seller["folder"] if seller else out)
            if seller:
                settings.seller_id = seller["id"]
                if not settings.out_root().is_dir():
                    raise HTTPException(409, "The registered seller folder is unavailable. Contact your administrator.")
            return settings
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def execute(kind: str, payload: dict, event: Callable, control: Callable) -> dict:
        settings = _scoped_config(cfg(), payload.get("out", ""))
        if payload.get("seller_id"):
            application.state.sellers.bound_folder(payload["seller_id"], settings.out_folder, cfg().out_root())
            settings.seller_id = payload["seller_id"]
        user_id = str(payload.get("user_id", "default"))
        if worker_mode(settings) == "dedicated":
            # Revalidate durable ownership at execution and at every safe
            # checkpoint, so revoked seller assignments cannot continue.
            original_control = control
            def authorized_control():
                original_control()
                try:
                    seller = application.state.sellers.scope(user_id, settings.out_folder, write=True)
                    if (seller["id"] if seller else None) != payload.get("seller_id"):
                        raise AuthError("The job's seller assignment changed.", 403)
                except AuthError as exc:
                    raise PipelineCancelled("User or seller authorization was revoked.") from exc
            authorized_control()
            control = authorized_control
            if kind == "generate":
                settings = worker_config(settings, user_id)
        auto_generate = bool(settings.get("studio.auto_generate_after_scrape", True))
        if kind == "generate" and payload.get("marketplace"):
            selections = payload["slotSelections"]
            totals = {"ok": 0, "failed": 0, "slots_ok": 0, "slots_failed": 0}
            event({"type": "plan", "slots_total": sum(map(len, selections.values()))})
            for asin in payload["asins"]:
                control()
                selected = selections[asin]
                try:
                    product = product_for(settings, asin)
                    profile = profile_for(product, payload["marketplace"], settings, payload.get("qualityTier"))
                    market_settings = scoped_master_config(settings, asin)
                    if preview_digest(settings, product, profile) != payload["profileDigests"][asin]:
                        raise ValueError("Marketplace profile changed after queueing. Preview and submit a new job.")
                    pipe = Pipeline(market_settings, force=payload.get("force", False),
                                    on_event=lambda e: event(e) if e.get("type") != "plan" else None,
                                    check_control=control, user_id=user_id)
                    result = pipe.generate([asin], only_slots=selected, user_id=user_id)
                    manifest = pipe.load_manifest(asin)
                    manifest.setdefault("exportTiers", {})[payload["marketplace"]] = profile["qualityTier"]
                    pipe.save_manifest(asin, manifest)
                except PipelineCancelled:
                    raise
                except (ValueError, ConfigError) as exc:
                    event({"type": "asin_failed", "asin": asin, "error": str(exc)})
                    result = {"failed": 1, "slots_failed": len(selected)}
                for key in totals:
                    totals[key] += result.get(key, 0)
            return totals
        if kind in {"generate", "scrape"}:
            pipe = Pipeline(settings, force=payload.get("force", False), on_event=event, check_control=control,
                           user_id=user_id)
            if kind == "generate":
                return pipe.generate(payload["asins"], only_slots=payload.get("onlySlots"),
                                     extra_notes=payload.get("notes", ""), user_id=user_id)
            products = pipe.scrape(payload["asins"])
            successful = [asin for asin, product in products.items() if product.scrape_status == "ok"]
            good, failed = len(successful), len(payload["asins"]) - len(successful)
            result = {"ok": good, "failed": failed}
            if auto_generate and successful and not payload.get("scrapeOnly"):
                # JobManager commits the completed scrape and the queued generation
                # child in one database transaction. Never mix their progress.
                result["generation_followup"] = {"asins": successful}
            return result
        if kind != "watermark":
            raise ValueError("Unsupported job type.")
        with pipeline_lock(settings):
            return _clean_batch(settings, payload, event, control)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        initial = config()
        initial.validate()
        initial.out_root().mkdir(parents=True, exist_ok=True)
        root.mkdir(parents=True, exist_ok=True)
        application.state.auth = AuthStore(auth_path(initial, root))
        application.state.sellers = SellerStore(application.state.auth)
        application.state.sellers.assert_storage(initial.out_root())
        database = initial.resolve(initial.get("api.jobs_db", str(root / "data" / "jobs.sqlite3")))
        initial_topology[0] = topology(initial)
        if worker_mode(initial) == "dedicated":
            # Worker topology is host-owned and changes require an API restart.
            current_config[0] = initial
        manager = JobManager(database, job_executor or execute, initial.get("api.max_workers", 1))
        application.state.jobs = manager
        if start_worker:
            manager.start()
        try:
            yield
        finally:
            manager.stop()

    application = FastAPI(title="Gemini Image Automation API", version="2.0.0", lifespan=lifespan,
                          docs_url=None, redoc_url=None, openapi_url=None)
    initial_config = config()
    origins = initial_config.get("api.allowed_origins", ["http://127.0.0.1:5173", "http://localhost:5173"])
    if not isinstance(origins, list) or not all(isinstance(origin, str) and origin.startswith(("http://", "https://")) and "*" not in origin for origin in origins):
        raise ValueError("api.allowed_origins must contain explicit HTTP(S) origins, never wildcards.")
    origins = list(dict.fromkeys(origins))
    application.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                               allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

    @application.middleware("http")
    async def prevent_shared_cache(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @application.exception_handler(StarletteHTTPException)
    async def http_error(_request, exc):
        return api_error(str(exc.detail), exc.status_code)

    @application.exception_handler(RequestValidationError)
    async def validation_error(_request, exc):
        fields = "; ".join(".".join(str(item) for item in error["loc"]) + ": " + _safe_detail(error["msg"])
                           for error in exc.errors())
        return api_error(f"Invalid request: {fields}", 422)

    @application.exception_handler((ValueError))
    async def value_error(_request, exc):
        return api_error(_safe_detail(exc), 422)

    @application.exception_handler(ConfigError)
    async def config_error(_request, exc):
        # Invalid operator configuration is a client validation error, not a 500.
        return api_error(_safe_detail(exc), 422)

    @application.exception_handler(Exception)
    async def unexpected_error(_request, exc):
        log.exception("API request failed", exc_info=exc)
        return api_error("Request failed. Check local server logs for details.", 500)

    @application.exception_handler(AuthError)
    async def auth_error(_request, exc):
        response = api_error(str(exc), exc.status)
        response.headers["Cache-Control"] = "no-store"
        return response

    def require_secure_transport(request: Request) -> None:
        host = request.client.host if request.client else ""
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if request.url.scheme != "https" and not local:
            raise HTTPException(403, "HTTPS is required for non-local authentication and workspace access.")
        origin = request.headers.get("origin")
        if origin:
            source = urlsplit(origin)
            if source.scheme != "https" and not (
                source.scheme == "http" and source.hostname in {"localhost", "127.0.0.1", "::1"}
            ):
                raise HTTPException(403, "Open the dashboard over HTTPS before signing in remotely.")

    def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
        require_secure_transport(request)
        if not credentials or credentials.scheme.lower() != "bearer":
            raise HTTPException(401, "Sign in to continue.")
        user = request.app.state.auth.session(credentials.credentials)
        request.state.user = user
        request.state.session_token = credentials.credentials
        return user

    def require_workspace(user: dict = Depends(authorize)) -> dict:
        if user["mustChangePassword"]:
            raise HTTPException(403, "Change your temporary password before opening the workspace.")
        return user

    def require_admin(user: dict = Depends(require_workspace)) -> dict:
        if user["role"] != "admin":
            raise HTTPException(403, "Administrator access required.")
        return user

    def manager(request: Request) -> JobManager:
        return request.app.state.jobs

    # Operational routes require both authenticated workspace access and a
    # server-checked seller scope. Global settings/provider/user controls stay admin-only.
    protected = [Depends(require_admin)]
    workspace = [Depends(require_workspace)]

    @application.post("/api/auth/login", dependencies=[Depends(require_secure_transport)])
    def login(req: LoginRequest, request: Request):
        result = request.app.state.auth.login(req.username, req.password, request.client.host if request.client else "")
        return JSONResponse(api_ok(result), headers={"Cache-Control": "no-store"})

    @application.get("/api/auth/me")
    def current_user(user: dict = Depends(authorize)):
        return JSONResponse(api_ok(user), headers={"Cache-Control": "no-store"})

    @application.post("/api/auth/logout", dependencies=[Depends(authorize)])
    def logout(request: Request):
        request.app.state.auth.logout(request.state.session_token, request.state.user["id"])
        return api_ok(None, "Signed out.")

    @application.post("/api/auth/password", dependencies=[Depends(authorize)])
    def change_password(req: ChangePasswordRequest, request: Request):
        request.app.state.auth.change_password(request.state.user["id"], req.currentPassword, req.password)
        return api_ok(None, "Password changed. Sign in again.")

    @application.get("/api/users", dependencies=protected)
    def list_users(request: Request):
        return JSONResponse(api_ok(request.app.state.auth.list_users(request.state.user["id"])),
                            headers={"Cache-Control": "no-store"})

    @application.post("/api/users", dependencies=protected, status_code=201)
    def create_user(req: CreateUserRequest, request: Request):
        return api_ok(request.app.state.auth.create_user(req.username, req.name, req.password, req.role,
                                                         actor=request.state.user["id"]))

    @application.post("/api/users/{user_id}/update", dependencies=protected)
    def update_user(user_id: str, req: UpdateUserRequest, request: Request):
        with operation_lock:
            return api_ok(request.app.state.auth.update_user(request.state.user["id"], user_id,
                                                            req.name, req.role, req.active))

    @application.post("/api/users/{user_id}/reset-password", dependencies=protected)
    def reset_password(user_id: str, req: PasswordRequest, request: Request):
        with operation_lock:
            request.app.state.auth.reset_password(request.state.user["id"], user_id, req.password)
        return api_ok(None, "Temporary password saved. Existing sessions were revoked.")

    @application.get("/api/users/audit", dependencies=protected)
    def user_audit(request: Request):
        return JSONResponse(api_ok(request.app.state.auth.audit(request.state.user["id"])),
                            headers={"Cache-Control": "no-store"})

    @application.get("/api/sellers", dependencies=workspace)
    def list_sellers(request: Request):
        return api_ok(request.app.state.sellers.list(request.state.user["id"]))

    @application.get("/api/sellers/audit", dependencies=protected)
    def seller_audit(request: Request):
        return api_ok(request.app.state.sellers.audit(request.state.user["id"]))

    def unfinished_folder(request: Request, folder: str) -> bool:
        return any(str((job.get("payload") or {}).get("out") or "").casefold() == folder.casefold()
                   for job in manager(request).store.records(unfinished=True))

    @application.post("/api/sellers", dependencies=protected, status_code=201)
    def create_seller(req: CreateSellerRequest, request: Request):
        with operation_lock:
            request.state.user = request.app.state.auth.session(request.state.session_token)
            require_admin(request.state.user)
            if unfinished_folder(request, req.folder):
                raise HTTPException(409, "Finish or cancel jobs in this folder before registering it.")
            result = request.app.state.sellers.create(request.state.user["id"], req.name, req.folder, req.employeeIds,
                                                     cfg().out_root(), adopt_existing=req.adoptExisting)
        return api_ok(result, "Seller created and access assigned.")

    @application.post("/api/sellers/{seller_id}/update", dependencies=protected)
    def update_seller(seller_id: str, req: UpdateSellerRequest, request: Request):
        with operation_lock:
            request.state.user = request.app.state.auth.session(request.state.session_token)
            require_admin(request.state.user)
            sellers = request.app.state.sellers
            sellers.assert_storage(cfg().out_root())
            seller = next((s for s in sellers.list(request.state.user["id"]) if s["id"] == seller_id), None)
            if not seller:
                raise HTTPException(404, "Seller not found.")
            if not req.active and unfinished_folder(request, seller["folder"]):
                raise HTTPException(409, "Finish or cancel this seller's jobs before archiving it.")
            result = sellers.update(request.state.user["id"], seller_id, req.name, req.active, req.employeeIds)
        return api_ok(result, "Seller and assignments updated.")

    def output_folders(request: Request) -> dict[str, Any]:
        base = cfg().out_root()
        sellers = request.app.state.sellers
        sellers.assert_storage(base)
        allowed = sellers.list(request.state.user["id"])
        admin = request.state.user["role"] == "admin"

        def products(directory: Path) -> int:
            try:
                return sum(entry.is_dir() and not entry.is_symlink()
                           and not getattr(entry, "is_junction", lambda: False)()
                           and bool(ASIN_PATTERN.fullmatch(entry.name)) for entry in directory.iterdir())
            except OSError:
                return 0

        folders = []
        registered = {s["folder"].casefold(): s for s in allowed}
        for seller in allowed:
            try:
                path = direct_child(base, seller["folder"])
                available = path.is_dir()
            except ValueError:
                available = False
                path = base
            folders.append({"name": seller["folder"], "label": seller["name"], "sellerId": seller["id"],
                            "active": seller["active"], "available": available,
                            "products": products(path) if available else 0})
        if admin and base.is_dir():
            for entry in base.iterdir():
                if (entry.is_dir() and not entry.is_symlink()
                        and not getattr(entry, "is_junction", lambda: False)()
                        and not ASIN_PATTERN.fullmatch(entry.name.upper())
                        and entry.name.casefold() not in registered):
                    try:
                        name = validate_out_folder(entry.name)
                        direct_child(base, name)
                    except ValueError:
                        continue
                    if name:
                        folders.append({"name": name, "products": products(entry)})
        folders.sort(key=lambda item: (item.get("label") or item["name"]).casefold())
        return {"default": "", "defaultProducts": products(base) if admin and base.is_dir() else 0,
                "folders": [item["name"] for item in folders], "details": folders}

    @application.get("/api/outputs", dependencies=workspace)
    def list_outputs(request: Request):
        return api_ok(output_folders(request))

    @application.post("/api/outputs", dependencies=protected, status_code=201)
    def create_output(req: OutputFolderRequest, request: Request):
        """Legacy admin-only batch folders; employees require registered sellers."""
        with operation_lock:
            base = cfg().out_root()
            request.state.user = request.app.state.auth.session(request.state.session_token)
            require_admin(request.state.user)
            if request.app.state.sellers.scope(request.state.user["id"], req.name):
                raise HTTPException(409, "That folder belongs to a registered seller. Manage it in Seller management.")
            if any(entry.name.casefold() == req.name.casefold() and entry.name != req.name for entry in base.iterdir()):
                raise HTTPException(409, "Use the exact existing folder name.")
            target = direct_child(base, req.name)
            existed = target.is_dir()
            target.mkdir(exist_ok=True)
        return api_ok({**output_folders(request), "created": req.name},
                      f"Folder {req.name} already exists." if existed else f"Folder {req.name} created.")

    @application.get("/api/workspace/options", dependencies=workspace)
    def workspace_options(request: Request, out: str = ""):
        settings = scoped_settings(request, out)
        return api_ok({"provider": str(settings.get("generation.provider", "gemini")).lower(),
                       "watermarkEnabled": bool(settings.get("watermark.enabled", False)),
                       "workerMode": worker_mode(settings),
                       "workerAssigned": (worker_mode(settings) == "shared" or
                                          request.state.user["id"] in settings.get("api.worker_profiles", {})),
                       "maxWorkers": manager(request).max_workers})

    def marketplace_settings(settings: Config, asin: str, marketplace: str | None) -> Config:
        # Default review, master download and plan routes must resolve the
        # same shared workspace as explicitly marketplace-scoped routes.
        if (settings.source_asin_dir(asin) / "catalog-master" / "manifest.json").is_file():
            master = scoped_master_config(settings, asin)
            master._display_marketplace = marketplace or "amazon"
            return master
        if not marketplace:
            return settings
        scoped = scoped_market_config(settings, asin, validate_marketplace(marketplace))
        manifest = _manifest(scoped, asin)
        tier = manifest.get("qualityTier")
        if tier in {"standard", "highQuality", "highRes"}:
            scoped = scoped_market_config(settings, asin, marketplace, tier)
        return scoped

    @application.post("/api/generation/preview", dependencies=workspace)
    def preview_generation(req: MarketplacePreviewRequest, request: Request):
        settings = scoped_settings(request, req.out)
        products = []
        for asin in req.asins:
            product = product_for(settings, asin)
            profile = profile_for(product, req.marketplace, settings, req.qualityTier)
            market_settings = scoped_master_config(settings, asin)
            market_settings._display_marketplace = req.marketplace
            states = {slot["id"]: slot for slot in _slots(market_settings, asin)}
            products.append({"asin": asin, "title": product.title, "scrapedCategory": product.category,
                             **profile, "profileDigest": preview_digest(settings, product, profile),
                             "masterWidth": market_settings.get("studio.panel_width"), "masterHeight": market_settings.get("studio.panel_height"),
                             "slots": [{**slot, "status": states[slot["id"]]["status"],
                                        "reviewStatus": states[slot["id"]]["reviewStatus"],
                                        "examples": shot_examples.describe(settings, asin, slot["id"])}
                                       for slot in profile["slots"]]})
        return api_ok(products)

    def example_settings(request, asin, shot, out, write=False):
        settings = scoped_settings(request, out, write=write)
        master = scoped_master_config(settings, asin)
        if shot not in active_ids(master):
            raise HTTPException(404, "Shot not found.")
        if write and any(asin in job["asins"] for job in manager(request).store.records(unfinished=True)
                         if _job_in_scope(job, settings)):
            raise HTTPException(409, "Wait for this ASIN's active jobs before editing examples.")
        return settings

    @application.post("/api/asins/{asin}/shots/{shot}/examples", dependencies=workspace)
    def upload_example(asin: str, shot: str, req: ExampleUpload, request: Request, out: str = ""):
        asin, shot = normalize_asin(asin), normalize_slot(shot)
        with operation_lock:
            settings = example_settings(request, asin, shot, out, write=True)
            with _write_lock(settings):
                examples = shot_examples.upload(settings, asin, shot, req.content)
        return api_ok(examples)

    @application.post("/api/asins/{asin}/shots/{shot}/examples/remove", dependencies=workspace)
    def remove_example(asin: str, shot: str, req: ExampleRemove, request: Request, out: str = ""):
        asin, shot = normalize_asin(asin), normalize_slot(shot)
        with operation_lock:
            settings = example_settings(request, asin, shot, out, write=True)
            with _write_lock(settings):
                examples = shot_examples.remove(settings, asin, shot, req.id)
        return api_ok(examples)

    @application.get("/api/asins/{asin}/shots/{shot}/examples/{example_id}", dependencies=workspace)
    def get_example(asin: str, shot: str, example_id: str, request: Request, out: str = ""):
        asin, shot = normalize_asin(asin), normalize_slot(shot)
        settings = example_settings(request, asin, shot, out)
        path = next((p for p in shot_examples.paths(settings, asin, shot) if p.stem == example_id), None)
        if path is None:
            raise HTTPException(404, "Example not found.")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @application.get("/api/asins/{asin}/export-options", dependencies=workspace)
    def export_options(asin: str, request: Request, out: str = ""):
        settings = scoped_settings(request, out)
        asin = normalize_asin(asin)
        product = product_for(settings, asin)
        master = scoped_master_config(settings, asin)
        manifest = _manifest(master, asin)
        from .marketplaces import MARKETPLACES
        results = []
        for market in MARKETPLACES:
            p = profile_for(product, market, settings, manifest.get("exportTiers", {}).get(market))
            results.append({key: p[key] for key in ("marketplace", "sizes", "qualityTier", "ratio", "maxImages", "whiteMain")})
        return api_ok({"shared": bool(manifest), "targets": results})

    @application.post("/api/download", dependencies=workspace)
    def download_images(req: DownloadRequest, request: Request):
        """Stream the current, verified generated images of the requested products as a ZIP."""
        settings = scoped_settings(request, req.out)
        wanted = set(req.slotIds or [])
        files = []
        if req.exportTargets and (req.marketplace or req.qualityTier):
            raise HTTPException(422, "Use either a single marketplace or exportTargets.")
        targets = req.exportTargets or ([ExportTarget(marketplace=req.marketplace, qualityTier=req.qualityTier)] if req.marketplace else [None])
        if len({target.marketplace for target in targets if target}) != len(targets) and targets != [None]:
            raise HTTPException(422, "Choose each marketplace only once.")
        active_asins = {asin for job in manager(request).store.records(unfinished=True) if _job_in_scope(job, settings) for asin in job["asins"]}
        for asin in req.asins:
            if asin in active_asins and (settings.source_asin_dir(asin) / "catalog-master" / "manifest.json").is_file():
                raise HTTPException(409, f"{asin}: wait for generation and visual review to finish before exporting.")
            for target in targets:
                market = target.marketplace if target else None
                try:
                    product_settings = marketplace_settings(settings, asin, market)
                    slots = _slots(product_settings, asin)
                except HTTPException:
                    continue
                eligible = [slot for slot in slots if slot["status"] == "completed"
                            and (not wanted or slot["id"] in wanted)
                            and (not req.approvedOnly or slot["reviewStatus"] == "approved")]
                stored = product_settings.get("studio.marketplace_profile")
                shared = bool(stored and stored.get("sharedMaster"))
                if req.exportTargets and not shared:
                    raise HTTPException(409, f"{asin}: generate shared masters before multi-marketplace export.")
                profile = stored if target else None
                if target and shared:
                    tier = target.qualityTier or _manifest(product_settings, asin).get("exportTiers", {}).get(market)
                    profile = profile_for(product_for(settings, asin), market, settings, tier)
                if target and not shared and target.qualityTier and target.qualityTier != stored.get("qualityTier"):
                    raise HTTPException(409, "Generate shared masters before exporting a different quality tier.")
                if req.exportTargets and not eligible:
                    raise HTTPException(409, f"{asin}: no eligible completed images for {market}. Review or generate the requested shots first.")
                if shared and profile:
                    master_specs = {s["id"]: s for s in stored["slots"]}
                    export_specs = {s["id"]: s for s in profile["slots"]}
                    incompatible = [s["title"] for s in eligible if master_specs[s["id"]]["model"] and not export_specs[s["id"]]["model"]]
                    if incompatible:
                        raise HTTPException(422, f"{asin}: {market} requires product-only images for: {', '.join(incompatible)}. Select compatible shots.")
                if profile and profile["maxImages"] is not None and len(eligible) > profile["maxImages"]:
                    raise HTTPException(422, f"{asin}: select at most {profile['maxImages']} completed shots for {market} export.")
                if target and wanted and len(req.asins) == 1:
                    missing = wanted - {s["id"] for s in eligible}
                    if missing:
                        raise HTTPException(409, f"{asin}: requested shots are not eligible for export: {', '.join(sorted(missing))}.")
                if profile and req.requireMain and profile["mainSlot"] not in {s["id"] for s in eligible}:
                    raise HTTPException(422, f"{asin}: {market} requires the {profile['mainSlot']} main image. Generate, review and select it, or choose a partial export.")
                if profile:
                    eligible.sort(key=lambda s: s["id"] != profile["mainSlot"])
                extra = 0
                for slot in eligible:
                    path = _image_path(product_settings, asin, {"file": slot.get("file")})
                    if not path:
                        continue
                    if profile:
                        if market == "amazon":
                            if slot["id"] == profile["mainSlot"]:
                                export_file = f"{asin}.MAIN.jpg"
                            else:
                                extra += 1
                                export_file = f"{asin}.PT{extra:02d}.jpg"
                        elif market == "ajio":
                            extra += 1
                            export_file = "MODEL.jpg" if extra == 1 else f"MODEL{extra}.jpg"
                        else:
                            export_file = next(spec["exportFile"] for spec in profile["slots"] if spec["id"] == slot["id"])
                        name = f"{asin}/{market}/{export_file}"
                    else:
                        name = f"{asin}/{path.name}"
                    files.append((path, name, profile, slot.get("imageVersion"), shared, slot["id"] == "shot_white"))
        if not files:
            raise HTTPException(404, "No approved images to download yet." if req.approvedOnly
                                else "No completed images to download yet.")
        # Images are already compressed, so they are stored rather than deflated.
        archive = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
                for path, name, profile, digest, shared, white in files:
                    if profile:
                        data = export_jpeg(path, profile, shared=shared, white=white)
                        if _digest(path) != digest:
                            raise ValueError("Image changed during export; refresh and try again.")
                        bundle.writestr(name, data)
                    else:
                        bundle.write(path, name)
        except (OSError, ValueError) as exc:
            archive.close()
            raise HTTPException(409, str(exc)) from exc
        size = archive.tell()
        archive.seek(0)

        def chunks():
            try:
                while block := archive.read(1024 * 1024):
                    yield block
            finally:
                archive.close()

        label = req.asins[0] if len(req.asins) == 1 else f"{len(req.asins)}-products"
        filename = f"{settings.out_folder or 'images'}-{label}{'-' + req.marketplace if req.marketplace else ''}.zip"
        return StreamingResponse(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Content-Length": str(size),
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "X-Image-Count": str(len(files))})

    @application.get("/api/asins/{asin}/plan", dependencies=workspace)
    def get_plan(asin: str, request: Request, out: str = "", marketplace: Marketplace | None = None):
        """The saved creative plan: who planned it, the invented model, and each panel prompt."""
        asin = normalize_asin(asin)
        settings = marketplace_settings(scoped_settings(request, out), asin, marketplace)
        directory = _asin_dir(settings, asin)
        path = directory / "prompts" / "prompts.json"
        if path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError("Prompt path is outside its ASIN directory.")
        document = read_json(path, {})
        if isinstance(document, dict) and document.get("slots"):
            casting = document.get("casting") if isinstance(document.get("casting"), dict) else {}
            return api_ok({
                "plannedBy": str(document.get("planned_by") or "local"),
                "provider": str(document.get("provider") or ""),
                "modelRequired": bool(casting.get("model_required")),
                "modelCard": _safe_detail(casting.get("model_card")),
                "backgroundFamily": _safe_detail(casting.get("background_family")),
                "audience": _safe_detail(casting.get("audience")),
                "panels": [{"id": str(item.get("slot_id")), "order": item.get("order"),
                            "title": str(item.get("title") or ""),
                            "promptSource": str(item.get("prompt_source") or ""),
                            "direction": item.get("direction", {}), "unsupported": item.get("unsupported"),
                            "prompt": str(item.get("prompt") or "")}
                           for item in document["slots"] if isinstance(item, dict)],
            })
        if marketplace or settings.get("studio.marketplace_profile.sharedMaster"):
            raise HTTPException(404, "No selected-shot plan has been prepared yet.")
        # No saved plan yet; build one from the scraped product and catalog so the
        # frontend can show panels immediately instead of a 404.
        product = _product(settings, asin)
        if not product:
            raise HTTPException(404, "No prompts have been prepared for this product yet.")
        catalog = _catalog(settings)
        panels = []
        for item in catalog:
            panels.append({
                "id": str(item.get("id")),
                "order": item.get("order", 0),
                "title": str(item.get("title") or ""),
                "promptSource": "catalog",
                "prompt": f"Create a {str(item.get('title') or 'product')} image for {str(product.get('title') or asin)}.",
            })
        casting = {}
        profile = settings.get("studio.marketplace_profile")
        if profile:
            casting = {
                "model_required": bool(profile.get("modelRequired")),
                "model_card": profile.get("categoryLabel", ""),
                "background_family": profile.get("background", ""),
                "audience": profile.get("marketplace", ""),
            }
        return api_ok({
            "plannedBy": "local",
            "provider": "",
            "modelRequired": bool(casting.get("model_required")),
            "modelCard": _safe_detail(casting.get("model_card")),
            "backgroundFamily": _safe_detail(casting.get("background_family")),
            "audience": _safe_detail(casting.get("audience")),
            "panels": panels,
        })

    @application.get("/api/asins", dependencies=workspace)
    def list_asins(request: Request, search: str = "", status: list[str] = Query(default=[]),
                   brand: list[str] = Query(default=[]), date_from: str | None = None,
                   date_to: str | None = None, out: str = ""):
        records = _asin_records(scoped_settings(request, out), manager(request))
        text = search.casefold()
        states = {value.casefold() for value in status}
        brands = {value.casefold() for value in brand}
        return api_ok([row for row in records
                       if (not text or text in f"{row['asin']} {row['title']} {row['brand']}".casefold())
                       and (not states or row["status"].casefold() in states)
                       and (not brands or row["brand"].casefold() in brands)
                       and (not date_from or row["createdAt"][:10] >= date_from[:10])
                       and (not date_to or row["createdAt"][:10] <= date_to[:10])])

    @application.get("/api/asins/{asin}", dependencies=workspace)
    def get_asin(asin: str, request: Request, out: str = ""):
        asin = normalize_asin(asin)
        for row in _asin_records(scoped_settings(request, out), manager(request)):
            if row["asin"] == asin:
                return api_ok(row)
        raise HTTPException(404, "ASIN not found.")

    def enqueue(request: Request, kind: str, payload: dict) -> dict:
        with operation_lock:
            settings = scoped_settings(request, payload.get("out", ""), write=True)
            if kind == "generate" and worker_mode(settings) == "dedicated":
                try:
                    worker_config(settings, request.state.user["id"])
                except (ValueError, ConfigError) as exc:
                    raise HTTPException(409, str(exc)) from exc
            job = manager(request).enqueue(kind, {**payload, "out": settings.out_folder,
                                                 "seller_id": settings.seller_id, "user_id": request.state.user["id"]})
        return api_ok({"jobId": job["id"]}, "Job queued.")

    @application.post("/api/asins", dependencies=workspace, status_code=202)
    def add_asins(req: ScrapeRequest, request: Request):
        return enqueue(request, "scrape", req.model_dump())

    @application.get("/api/asins/{asin}/slots", dependencies=workspace)
    def get_slots(asin: str, request: Request, out: str = "", marketplace: Marketplace | None = None):
        asin = normalize_asin(asin)
        return api_ok(_slots(marketplace_settings(scoped_settings(request, out), asin, marketplace), asin))

    @application.get("/api/asins/{asin}/slots/{slot_id}/image", dependencies=workspace)
    def get_slot_image(asin: str, slot_id: str, request: Request, out: str = "", marketplace: Marketplace | None = None):
        asin, slot_id = normalize_asin(asin), normalize_slot(slot_id)
        settings = marketplace_settings(scoped_settings(request, out), asin, marketplace)
        if slot_id not in active_ids(settings):
            raise HTTPException(404, "Slot not found.")
        slot = _manifest(settings, asin).get("slots", {}).get(slot_id, {})
        path = _image_path(settings, asin, slot)
        if not path:
            raise HTTPException(404, "Generated image not found.")
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @application.post("/api/asins/{asin}/review", dependencies=workspace)
    def review_asin(asin: str, req: ReviewRequest, request: Request, out: str = "", marketplace: Marketplace | None = None):
        asin = normalize_asin(asin)
        with operation_lock:
            settings = marketplace_settings(scoped_settings(request, out, write=True), asin, marketplace)
            return save_review(asin, req, request, settings)

    def save_review(asin: str, req: ReviewRequest, request: Request, settings: Config):
        with _write_lock(settings):
            if any(asin in job["asins"] for job in manager(request).store.records(unfinished=True)
                   if _job_in_scope(job, settings)):
                raise HTTPException(409, "Wait until this ASIN's queued or active job finishes before reviewing it.")
            manifest = _manifest(settings, asin)
            if not manifest:
                raise HTTPException(404, "ASIN not found.")
            slots = manifest.get("slots", {})
            selected = req.slot_ids or [slot_id for slot_id in active_ids(settings) if slots.get(slot_id, {}).get("status") == "ok"]
            if not set(selected).issubset(active_ids(settings)):
                raise HTTPException(422, "Review must use canonical slot IDs.")
            if not selected:
                raise HTTPException(409, "There are no generated images to review.")
            prepared = []
            source_current, expected_inputs = _current_proof(settings, asin, manifest)
            for slot_id in selected:
                slot = slots.get(slot_id, {})
                path = _image_path(settings, asin, slot)
                technical, reason = _technical_state(settings, slot, path, source_current, expected_inputs.get(slot_id))
                if technical != "completed":
                    raise HTTPException(409, f"Slot {slot_id} cannot be reviewed: {reason}")
                prepared.append((slot, path))
            for slot, path in prepared:
                state = "approved" if req.approved else "rejected"
                slot["review"] = {"status": state, "notes": req.notes, "at": utc_now(), "file_sha256": _digest(path),
                                  "reviewer_id": request.state.user["id"]}
                slot["review_status"] = state
                slot["file_sha256"] = _digest(path)
                slot["image_fingerprint"] = image_fingerprint(path)
            manifest["updated_at"] = utc_now()
            write_json(_asin_dir(settings, asin) / "manifest.json", manifest)
            write_bundle_index(settings, asin, manifest)
        return api_ok(_slots(settings, asin), "Review saved for the selected generated images.")

    @application.post("/api/generate", dependencies=workspace, status_code=202)
    def start_generation(req: GenerateRequest, request: Request):
        settings = scoped_settings(request, req.out, write=True)
        if req.marketplace:
            if req.notes or req.onlySlots or not req.slotSelections or not req.profileDigests:
                raise HTTPException(422, "Marketplace jobs require previewed per-product selections, not creative notes or global slots.")
            if set(req.slotSelections) != set(req.asins) or set(req.profileDigests) != set(req.asins):
                raise HTTPException(422, "Preview and select slots for every requested ASIN.")
            for asin in req.asins:
                profile = profile_for(product_for(settings, asin), req.marketplace, settings, req.qualityTier)
                selected = req.slotSelections[asin]
                if (not selected or len(selected) != len(set(selected))
                        or (profile["maxImages"] is not None and len(selected) > profile["maxImages"])
                        or not set(selected).issubset({slot["id"] for slot in profile["slots"]})):
                    raise HTTPException(422, f"{asin}: select valid shots within the marketplace image limit.")
                if req.profileDigests[asin] != preview_digest(settings, product_for(settings, asin), profile):
                    raise HTTPException(409, f"{asin}: profile changed; refresh the generation preview.")
            return enqueue(request, "generate", req.model_dump())
        if req.slotSelections is not None or req.profileDigests is not None or req.qualityTier is not None:
            raise HTTPException(422, "Select a marketplace for per-product slot selections.")
        if req.onlySlots:
            allowed = {item["id"] for item in _catalog(cfg())}
            if not set(req.onlySlots).issubset(allowed):
                raise HTTPException(422, "Requested slot IDs are not in the configured template pack.")
        return enqueue(request, "generate", req.model_dump())

    def job_view(request: Request, job: dict) -> dict:
        payload = job.get("payload") or {}
        viewer = request.state.user
        return {**public_job(job), "sellerId": payload.get("seller_id"), "outputFolder": payload.get("out", ""),
                "canControl": viewer["role"] == "admin" or job.get("ownerId") == viewer["id"]}

    def visible_job(request: Request, job_id: str) -> dict:
        job = manager(request).store.get(job_id)
        if job and request.state.user["role"] != "admin":
            payload = job.get("payload") or {}
            try:
                seller = request.app.state.sellers.scope(request.state.user["id"], payload.get("out", ""))
                if not seller or payload.get("seller_id") != seller["id"]:
                    job = None
            except (AuthError, ValueError):
                job = None
        if not job:
            raise HTTPException(404, "Job not found.")
        return job

    @application.get("/api/jobs", dependencies=workspace)
    def list_jobs(request: Request, limit: int = Query(default=200, ge=1, le=1000), out: str | None = None):
        admin = request.state.user["role"] == "admin"
        if out is not None or not admin:
            settings = scoped_settings(request, out or "")
            records = (job for job in manager(request).store.records() if _job_in_scope(job, settings))
        else:
            records = manager(request).store.records()
        # Filter before limiting; unrelated sellers cannot hide or reveal records.
        return api_ok([job_view(request, job) for job in islice(records, limit)])

    @application.get("/api/jobs/{job_id}", dependencies=workspace)
    def get_job(job_id: str, request: Request):
        return api_ok(job_view(request, visible_job(request, job_id)))

    @application.post("/api/jobs/control", dependencies=workspace)
    def control_job(req: JobControlRequest, request: Request):
        try:
            with operation_lock:
                request.state.user = request.app.state.auth.session(request.state.session_token)
                job = visible_job(request, req.jobId)
                if not job_view(request, job)["canControl"]:
                    raise HTTPException(403, "Only the job owner or an administrator can control this job.")
                # Cancellation never opens the filesystem. An administrator must
                # be able to stop a job even when storage is missing or damaged.
                retry_scope = None
                if req.action != "cancel":
                    payload = job.get("payload") or {}
                    settings = scoped_settings(request, payload.get("out", ""), write=True)
                    if payload.get("seller_id") and settings.seller_id != payload["seller_id"]:
                        raise HTTPException(409, "Job seller scope no longer matches its registered folder.")
                    if req.action == "retry" and job["kind"] == "generate" and worker_mode(settings) == "dedicated":
                        try:
                            worker_config(settings, request.state.user["id"])
                        except (ValueError, ConfigError) as exc:
                            raise HTTPException(409, str(exc)) from exc
                    retry_scope = {"out": settings.out_folder, "seller_id": settings.seller_id,
                                   "user_id": request.state.user["id"]}
                result = manager(request).control(req.jobId, req.action, retry_scope=retry_scope)
                result = job_view(request, manager(request).store.get(result["id"]))
        except KeyError:
            raise HTTPException(404, "Job not found.") from None
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None
        return api_ok(result, "Job control applied. Running operations stop or pause at their next safe checkpoint.")

    @application.get("/api/watermark/jobs", dependencies=workspace)
    def watermark_jobs(request: Request, out: str = ""):
        settings = scoped_settings(request, out)
        records = []
        for row in _asin_records(settings, manager(request)):
            asin = row["asin"]
            for slot_id, slot in _manifest(settings, asin).get("slots", {}).items():
                if slot_id not in SLOT_IDS:
                    continue
                watermark = _watermark(slot)
                records.append({"id": f"wm-{asin}-{slot_id}", "asin": asin, "slotId": slot_id,
                                "status": watermark["status"], "method": watermark.get("method"),
                                "probeBefore": watermark.get("probe_before"), "probeAfter": watermark.get("probe_after"),
                                "seconds": watermark.get("seconds"), "detail": _safe_detail(watermark.get("detail") or watermark.get("verdict")),
                                "generatedAt": slot.get("at")})
        return api_ok(records)

    @application.post("/api/watermark/clean", dependencies=workspace, status_code=202)
    def run_watermark_clean(req: ASINRequest, request: Request):
        scoped_settings(request, req.out, write=True)
        if not cfg().get("watermark.enabled", False):
            raise HTTPException(409, "Enable and configure the watermark engine before starting cleanup.")
        return enqueue(request, "watermark", req.model_dump())

    @application.get("/api/stats", dependencies=workspace)
    def get_stats(request: Request, out: str = ""):
        settings = scoped_settings(request, out)
        rows = _asin_records(settings, manager(request))
        total_images = failures = removed = issues = approved = rejected = pending = completed_today = 0
        today = datetime.now(timezone.utc).date().isoformat()
        completed = sum(row["slotsCompleted"] == row["slotsTotal"] and row["slotsTotal"] > 0 for row in rows)
        for row in rows:
            manifest = _manifest(settings, row["asin"])
            at = str(manifest.get("stages", {}).get("generate", {}).get("at") or "")[:10]
            if row["slotsCompleted"] == row["slotsTotal"] and at == today:
                completed_today += 1
            source_current, expected_inputs = _current_proof(settings, row["asin"], manifest)
            for slot_id in SLOT_IDS:
                slot = manifest.get("slots", {}).get(slot_id, {})
                path = _image_path(settings, row["asin"], slot)
                technical, _detail = _technical_state(settings, slot, path, source_current, expected_inputs.get(slot_id))
                if technical == "completed":
                    total_images += 1
                    state = _review(slot, path, True)["status"]
                    approved += state == "approved"
                    rejected += state == "rejected"
                    pending += state == "pending"
                elif technical == "failed":
                    failures += 1
                watermark = _watermark(slot)
                issues += watermark["status"] in {"ghost", "error", "skipped"}
                removed += technical == "completed" and watermark["status"] not in {"ghost", "error", "skipped"} and any(
                    (slot.get(key) or {}).get("status") == "removed" for key in ("watermark", "watermark_final"))
        durations = []
        for job in manager(request).store.records():
            if (job["kind"] == "generate" and job.get("startedAt") and job.get("completedAt")
                    and _job_in_scope(job, settings)):
                durations.append(max(0, (datetime.fromisoformat(job["completedAt"]) - datetime.fromisoformat(job["startedAt"])).total_seconds()))
        return api_ok({"totalASINs": len(rows), "completedToday": completed_today,
                       "inProgress": sum(row["status"] in {"queued", "generating", "scraping", "cleaning", "paused"} for row in rows),
                       "failed": sum(row["status"] in {"failed", "partial"} for row in rows),
                       "totalImagesGenerated": total_images, "successRate": round(100 * total_images / (total_images + failures), 1) if total_images + failures else 0,
                       "watermarkRemoved": removed, "watermarkIssues": issues, "ok": completed,
                       "slotsOk": total_images, "slotsFailed": failures, "totalTime": round(sum(durations), 1),
                       "avgGenerationTime": round(sum(durations) / len(durations), 1) if durations else 0,
                       "reviewPending": pending, "reviewApproved": approved, "reviewRejected": rejected})

    def require_local_gemini_action(request: Request, *, dedicated: bool = False) -> None:
        """Allow Chrome process controls only when explicitly configured."""
        if (worker_mode(cfg()) == "dedicated") != dedicated:
            raise HTTPException(409, "Use dedicated browser controls in User management." if not dedicated
                                else "Enable dedicated worker mode in the server configuration first.")
        client_host = request.client.host if request.client else ""
        allow_remote = bool(cfg().get("api.allow_remote_browser_controls", False))
        if not allow_remote and client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(403, "Gemini browser controls are available only on the computer running this API.")
        if manager(request).store.active_count():
            raise HTTPException(409, "Finish or cancel current jobs before changing or verifying the Gemini browser.")
        if cfg().get("gemini.browser_mode", "existing") != "existing":
            raise HTTPException(409, "Select Existing Chrome in Settings and save before connecting Gemini.")

    def provider_labels() -> tuple[str, str, str]:
        """Selected provider, its display name, and the account its site signs in with."""
        provider = str(cfg().get("generation.provider", "gemini")).strip().lower()
        return (("chatgpt", "ChatGPT", "ChatGPT") if provider == "chatgpt"
                else ("gemini", "Gemini", "Google"))

    def gemini_connection() -> dict[str, Any]:
        settings = cfg()
        provider, label, account = provider_labels()
        mode = str(settings.get("gemini.browser_mode", "existing"))
        if worker_mode(settings) == "dedicated":
            return {"provider": provider, "providerLabel": label, "state": "unsupported",
                    "detail": "Dedicated browsers are managed separately in User management.",
                    "browserMode": "dedicated", "browserConnected": False, "profileSaved": False,
                    "profilePath": "", "checkedAt": None, "editorReady": False}
        profile = dedicated_profile_dir(settings)
        connected = False
        if mode == "existing":
            connected = cdp_reachable(_gemini_cdp_endpoint(settings))
        # A check made for the other provider says nothing about this one.
        if gemini_check and gemini_check.get("provider", provider) != provider:
            gemini_check.clear()
        if not connected and gemini_check.get("state") not in (None, "sign_in_open"):
            gemini_check.clear()
        recent = (connected and gemini_check.get("checkedMonotonic") is not None
                  and time.monotonic() - gemini_check["checkedMonotonic"] <= 120)
        if mode != "existing":
            state = "unsupported"
            detail = f"Set browser connection to Existing Chrome in Settings to use the secure {label} connect flow."
        elif connected:
            state = gemini_check.get("state", "browser_ready") if recent else "browser_ready"
            detail = (gemini_check.get("detail") if recent else
                      f"Chrome is connected. Check the {label} tab to confirm that the prompt editor is available.")
        elif gemini_check.get("state") == "sign_in_open":
            state = "sign_in_open"
            detail = f"Sign in to {account} in the normal Chrome window. Close that Chrome profile, then start the saved session."
        else:
            state = "disconnected"
            detail = (f"A saved browser profile is available. Start the saved session, then check {label}."
                      if profile.is_dir() else
                      f"{label} is not connected. Select Connect {label} to sign in using installed Google Chrome.")
        return {
            "provider": provider,
            "providerLabel": label,
            "state": state,
            "detail": detail,
            "browserMode": mode,
            "browserConnected": connected,
            "profileSaved": profile.is_dir(),
            "profilePath": str(profile),
            "checkedAt": gemini_check.get("checkedAt") if recent else None,
            "editorReady": state == "ready",
        }

    @application.get("/api/gemini/connection", dependencies=protected)
    def get_gemini_connection():
        return api_ok(gemini_connection())

    @application.post("/api/gemini/connect", dependencies=protected)
    def connect_gemini(request: Request):
        with operation_lock:
            require_local_gemini_action(request)
            with _write_lock(cfg()):
                try:
                    open_normal_login(cfg())
                except (RuntimeError, OSError, ValueError) as exc:
                    raise HTTPException(409, _safe_detail(exc)) from exc
            provider, _label, account = provider_labels()
            gemini_check.clear()
            gemini_check.update(state="sign_in_open", provider=provider)
        return api_ok(gemini_connection(), f"Normal Chrome opened for {account} sign-in. Close it after signing in.")

    @application.post("/api/gemini/start", dependencies=protected)
    def start_gemini_browser(request: Request):
        with operation_lock:
            require_local_gemini_action(request)
            with _write_lock(cfg()):
                label = provider_labels()[1]
                if not dedicated_profile_dir(cfg()).is_dir():
                    raise HTTPException(409, f"No saved Chrome profile yet. Select Connect {label} and sign in first.")
                try:
                    open_automation_chrome(cfg())
                except (RuntimeError, OSError, ValueError) as exc:
                    raise HTTPException(409, _safe_detail(exc)) from exc
            gemini_check.clear()
        return api_ok(gemini_connection(), "Chrome started using the same saved profile.")

    @application.post("/api/gemini/verify", dependencies=protected)
    def verify_gemini_connection(request: Request):
        with operation_lock:
            require_local_gemini_action(request)
            provider, label, _account = provider_labels()
            with _write_lock(cfg()):
                result = (verify_chatgpt_ui if provider == "chatgpt" else verify_gemini_ui)(cfg())
            gemini_check.clear()
            if result["state"] != "disconnected":
                gemini_check.update({
                    "provider": provider,
                    "state": result["state"],
                    "detail": result["detail"],
                    "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "checkedMonotonic": time.monotonic(),
                })
        return api_ok(gemini_connection(), f"{label} browser check completed.")

    def worker_status(user: dict) -> dict:
        settings = cfg()
        uid = user["id"]
        info = {"userId": uid, "username": user["username"], "name": user["name"],
                "active": user["active"], "assigned": False, "state": "unassigned",
                "detail": "Assign this user a dedicated port in config.yaml."}
        if worker_mode(settings) != "dedicated" or uid not in settings.get("api.worker_profiles", {}):
            return info
        info["assigned"] = True
        try:
            bound = worker_config(settings, uid)
            profile = dedicated_profile_dir(bound)
            info.update(profileSaved=profile.is_dir(), port=settings.get("api.worker_profiles")[uid],
                        state="disconnected", detail="Sign in or start the saved Chrome profile on the API computer.")
            assert_worker_browser(bound)
            if cdp_reachable(_gemini_cdp_endpoint(bound)):
                check = worker_checks.get(uid, {})
                recent = (check.get("provider") == provider_labels()[0]
                          and time.monotonic() - check.get("at", 0) <= 120)
                info.update(state=check.get("state", "browser_ready") if recent else "browser_ready",
                            detail=check.get("detail") if recent else "Chrome is open. Check the signed-in editor.")
        except (ValueError, RuntimeError, OSError) as exc:
            info["detail"] = _safe_detail(exc)
            worker_checks.pop(uid, None)
        return info

    @application.get("/api/workers", dependencies=protected)
    def list_workers(request: Request):
        users = request.app.state.auth.list_users(request.state.user["id"])
        return api_ok({"mode": worker_mode(cfg()), "maxWorkers": manager(request).max_workers,
                       "tabBudget": cfg().get("api.max_parallel_tabs", 8),
                       "profiles": [worker_status(user) for user in users]})

    @application.post("/api/workers/{user_id}/{action}", dependencies=protected)
    def worker_action(user_id: str, action: Literal["connect", "start", "verify"], request: Request):
        with operation_lock:
            require_local_gemini_action(request, dedicated=True)
            users = request.app.state.auth.list_users(request.state.user["id"])
            user = next((u for u in users if u["id"] == user_id and u["active"]), None)
            if not user:
                raise HTTPException(404, "Active user not found.")
            try:
                bound = worker_config(cfg(), user_id)
                worker_checks.pop(user_id, None)
                if action == "connect":
                    open_normal_login(bound)
                elif action == "start":
                    if not dedicated_profile_dir(bound).is_dir():
                        raise ValueError("Sign in using Connect before starting this profile.")
                    open_automation_chrome(bound)
                else:
                    result = (verify_chatgpt_ui if provider_labels()[0] == "chatgpt" else verify_gemini_ui)(bound)
                    worker_checks[user_id] = {**result, "provider": provider_labels()[0], "at": time.monotonic()}
            except (RuntimeError, ValueError, OSError) as exc:
                raise HTTPException(409, _safe_detail(exc)) from exc
        return api_ok(worker_status(user), "Browser action completed on the API computer.")

    @application.get("/health", include_in_schema=False)
    def liveness():
        """Minimal unauthenticated liveness for local health monitors."""
        return {"status": "ok"}

    @application.get("/api/health", dependencies=protected)
    def get_health(request: Request):
        settings = cfg()
        mode = settings.get("gemini.browser_mode", "existing")
        dedicated = worker_mode(settings) == "dedicated"
        if dedicated:
            mode = "dedicated"
        reachable = _probe_cdp(settings.get("gemini.cdp_url", "http://127.0.0.1:9222")) if mode == "existing" else None
        provider = str(settings.get("generation.provider", "gemini")).lower()
        checked = bool(reachable and gemini_check.get("state") == "ready"
                       and gemini_check.get("checkedMonotonic") is not None
                       and time.monotonic() - gemini_check["checkedMonotonic"] <= 120)
        checked_provider = gemini_check.get("provider", "gemini")
        gemini_verified = checked and checked_provider == "gemini"
        verified = checked and checked_provider == provider
        provider_label = "ChatGPT" if provider == "chatgpt" else "Gemini"
        gemini_detail = (
            "Gemini editor was verified recently. Quota and future login validity are not guaranteed."
            if gemini_verified else
            "Chrome is reachable. Open Gemini connection to check the signed-in editor."
            if reachable else
            "Gemini Chrome is disconnected. Open Settings to connect."
            if mode == "existing" else
            "Isolated browser mode is configured. Browser authentication has not been tested.")
        provider_detail = (
            "ChatGPT editor was verified recently. Image quota and future login validity are not guaranteed."
            if provider == "chatgpt" and verified else
            "Chrome is reachable. Open the ChatGPT connection to check that chatgpt.com is signed in."
            if provider == "chatgpt" and reachable else
            "The local Chrome session is disconnected. Start the saved browser session."
            if provider == "chatgpt" else
            "Gemini editor was verified recently. Quota and future login validity are not guaranteed."
            if verified else
            "Chrome is reachable. Open Gemini connection to check the signed-in editor."
            if reachable else
            "Gemini Chrome is disconnected. Open Settings to connect."
            if mode == "existing" else
            "Isolated browser mode is configured. Browser authentication has not been tested.")
        if dedicated:
            provider_detail = gemini_detail = "Dedicated user browser sessions are managed in User management."
        engine = Path(_engine_dir(settings))
        model = _resolve_model(settings, str(engine))
        engine_ok = (engine / "wm_core.py").is_file() and model.is_file()
        enabled = settings.get("watermark.enabled", False)
        usage = shutil.disk_usage(settings.out_root())
        jobs = list(manager(request).store.records(unfinished=True))
        return api_ok({"scraper": {"status": "unverified", "detail": "Configuration loaded. No live Amazon scrape was performed by this health check."},
                       "provider": {"name": provider_label,
                                   "status": "reachable" if reachable else "unreachable" if mode == "existing" else "unverified",
                                   "browserMode": mode, "cdpReachable": reachable,
                                   "authentication": "ui_ready" if verified else "unverified",
                                   "detail": provider_detail},
                       "gemini": {"status": "reachable" if reachable else "unreachable" if mode == "existing" else "unverified",
                                  "browserMode": mode, "cdpReachable": reachable,
                                  "authentication": "ui_ready" if gemini_verified else "unverified",
                                  "detail": gemini_detail},
                       "watermark": {"status": "disabled" if not enabled else "available" if engine_ok else "unavailable",
                                     "detail": "Watermark cleanup disabled." if not enabled else "Engine and model files found; execution has not been tested." if engine_ok else "Watermark engine or model file is missing."},
                       "storage": {"status": "healthy" if usage.free > 1024 ** 3 else "warning", "freeBytes": usage.free, "totalBytes": usage.total},
                       "jobs": {"active": sum(job["status"] in {"running", "pausing", "paused", "cancelling"} for job in jobs),
                                "queued": sum(job["status"] == "queued" for job in jobs), "workerRunning": manager(request).running,
                                "workerCapacity": manager(request).max_workers}})

    @application.get("/api/settings", dependencies=protected)
    def get_settings():
        return api_ok(public_settings(cfg()))

    @application.post("/api/settings", dependencies=protected)
    def save_settings(req: SettingsRequest, request: Request):
        with operation_lock:
            require_admin(request.app.state.auth.session(request.state.session_token))
            if manager(request).store.active_count():
                raise HTTPException(409, "Finish or cancel queued and active jobs before changing settings.")
            if req.settings.output and req.settings.output.root is not None:
                candidate = Config({"output": {"root": req.settings.output.root}}).out_root()
                request.app.state.sellers.assert_storage(candidate)
            with _write_lock(cfg()):
                saved = persist_settings(cfg(), req.settings, root)
                saved.out_root().mkdir(parents=True, exist_ok=True)
                if topology(saved) != initial_topology[0]:
                    raise HTTPException(409, "Worker topology changed on disk. Restart the API to apply it.")
                current_config[0] = saved
                worker_checks.clear()
        return api_ok(public_settings(saved), "Settings validated and saved.")

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    startup_config = load_config()
    uvicorn.run(app, host=str(startup_config.get("api.host", "127.0.0.1")),
                port=int(startup_config.get("api.port", 8000)), workers=1)
