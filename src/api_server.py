"""Authenticated local API and durable jobs for the Gemini image pipeline.

Run with ``python -m src.api_server``. The default listener is loopback only.
The dashboard uses a bearer token from API_TOKEN or the local .api-token file.
"""
from __future__ import annotations

import copy
import csv
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import zipfile
import urllib.error
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from filelock import Timeout
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api_settings import SettingsUpdate, StrictModel, persist_settings, public_settings, validate_cdp_url
from .config import Config, ConfigError, load_config, validate_out_folder
from .browser import _gemini_cdp_endpoint
from .gemini_session import (cdp_reachable, dedicated_profile_dir, open_automation_chrome,
                             open_normal_login, verify_chatgpt_ui, verify_gemini_ui)
from .jobs import JobConflict, JobManager, UNFINISHED, public_job, utc_now
from .pipeline import Pipeline, write_bundle_index
from .provenance import current_proof as _current_proof
from .prompt_gallery import SLOT_IDS
from .utils import PROJECT_ROOT, image_fingerprint, operation_lock as pipeline_lock, read_json, sha256_file, verify_generated_image, write_json
from .user_management import user_manager, UserManager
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
    user_id: str = Field(default="default", max_length=64)

    @field_validator("asins")
    @classmethod
    def valid_asins(cls, values):
        return list(dict.fromkeys(normalize_asin(value) for value in values))

    @field_validator("out")
    @classmethod
    def valid_out(cls, value):
        return validate_out_folder(value)

    @field_validator("user_id")
    @classmethod
    def valid_user_id(cls, value):
        import re as _re
        if not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value or ""):
            raise ValueError("User ID must be letters, digits, dot, underscore or hyphen (max 64 chars).")
        return value or "default"


class GenerateRequest(ASINRequest):
    notes: str = Field(default="", max_length=10000)
    onlySlots: list[str] | None = Field(default=None, min_length=1, max_length=8)
    force: bool = False

    @field_validator("onlySlots")
    @classmethod
    def valid_slots(cls, values):
        return list(dict.fromkeys(normalize_slot(value) for value in values)) if values else values


class DownloadRequest(ASINRequest):
    """Generated images of one or more products, packed into a single ZIP."""
    asins: list[str] = Field(min_length=1, max_length=200)
    slotIds: list[str] | None = Field(default=None, min_length=1, max_length=8)
    approvedOnly: bool = False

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


class JobControlRequest(StrictModel):
    jobId: str = Field(min_length=1, max_length=80, pattern=r"^job-[a-f0-9]+$")
    action: Literal["pause", "resume", "cancel", "retry"]


class SettingsRequest(StrictModel):
    settings: SettingsUpdate


class ReviewRequest(StrictModel):
    approved: bool
    notes: str = Field(default="", max_length=2000)
    slot_ids: list[str] | None = Field(default=None, min_length=1, max_length=8)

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


def _lan_dashboard_origins(cfg: Config) -> list[str]:
    """Concrete dashboard origins for this PC when the API is bound to the LAN."""
    if str(cfg.get("api.host", "127.0.0.1")) in {"127.0.0.1", "::1", "localhost"}:
        return []
    port = int(cfg.get("dashboard.port", 5173))
    addresses: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.append(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            addresses.append(probe.getsockname()[0])
    except OSError:
        pass
    return [f"http://{ip}:{port}" for ip in dict.fromkeys(addresses)
            if ip and not ip.startswith("127.")]


def _scoped_config(base: Config, folder: str | None) -> Config:
    """A per-request/job config scoped to <output.root>/<folder>."""
    text = validate_out_folder(folder)
    if not text:
        return base
    scoped = Config(copy.deepcopy(base.data), base.path)
    return scoped.set_out_folder(text)


def _asin_dir(cfg: Config, asin: str) -> Path:
    asin = normalize_asin(asin)
    root = cfg.out_root().resolve()
    path = (root / asin).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("ASIN directory is outside the configured output directory.")
    return path


def _manifest(cfg: Config, asin: str) -> dict:
    directory = _asin_dir(cfg, asin)
    path = directory / "manifest.json"
    if path.is_symlink() or not path.resolve().is_relative_to(directory):
        raise ValueError("Manifest path is outside its ASIN directory.")
    result = read_json(path, {})
    return result if isinstance(result, dict) else {}


def _product(cfg: Config, asin: str) -> dict:
    directory = _asin_dir(cfg, asin)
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
    directory = _asin_dir(cfg, asin)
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
    path = cfg.resolve(cfg.get("sheet.csv_path", "data/tracking.csv"))
    if not path.is_file():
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
        suffix = f"?out={cfg.out_folder}" if cfg.out_folder else ""
        result.append({**spec, "status": status, "file": data.get("file"),
                       "validationDetail": validation_detail,
                       "imageUrl": (f"/api/asins/{asin}/slots/{slot_id}/image{suffix}"
                                    if path else None),
                       "imageVersion": _digest(path) if path else None,
                       "watermarkStatus": watermark["status"], "watermarkDetail": _safe_detail(watermark.get("detail")),
                       "attempts": data.get("attempts", 0), "error": _safe_detail(data.get("error")) or None,
                       "generatedAt": data.get("at"), "reviewStatus": review["status"],
                       "reviewNotes": review.get("notes", ""), "reviewedAt": review.get("at")})
    return sorted(result, key=lambda item: item["order"])


def _asin_records(cfg: Config, manager: JobManager) -> list[dict]:
    rows = {}
    # Only discover ASINs that actually exist in the scoped output folder
    root = cfg.out_root().resolve()
    if root.exists():
        for directory in root.iterdir():
            if directory.is_dir() and ASIN_PATTERN.fullmatch(directory.name) and not directory.is_symlink():
                rows[directory.name] = {}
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
        if str((job.get("payload") or {}).get("out", "") or "") != cfg.out_folder:
            continue
        for asin in job["asins"]:
            if asin not in rows:
                continue  # Only include jobs for ASINs in this folder
            rows.setdefault(asin, {})
            latest_jobs.setdefault(asin, job)
            if job["status"] in UNFINISHED and asin not in active:
                active[asin] = job
    result = []
    total_expected = len(_catalog(cfg))
    for asin, row in rows.items():
        try:
            manifest = _manifest(cfg, asin)
            product = _product(cfg, asin) or manifest.get("product", {})
        except ValueError:
            continue
        saved = manifest.get("slots", {})
        source_current, expected_inputs = _current_proof(cfg, asin, manifest)
        valid = []
        for slot_id in SLOT_IDS:
            slot = saved.get(slot_id, {})
            path = _image_path(cfg, asin, slot)
            technical, _detail = _technical_state(cfg, slot, path, source_current, expected_inputs.get(slot_id))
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
                       "price": product.get("price") or None, "status": state, "imageCount": image_count,
                       "slotsCompleted": completed, "slotsTotal": total_expected,
                       "createdAt": manifest.get("created_at") or row.get("updated_at", ""),
                       "updatedAt": manifest.get("updated_at") or row.get("updated_at", ""),
                       "lastError": _safe_detail(row.get("error") or manifest.get("stages", {}).get("generate", {}).get("error")) or None,
                       "reviewStatus": review_state, "approvedSlots": approved, "rejectedSlots": rejected})
    return sorted(result, key=lambda row: (row["updatedAt"], row["asin"]), reverse=True)


def _get_token(cfg: Config, project_root: Path, override: str | None) -> str:
    token = override or os.environ.get("API_TOKEN") or cfg.get("api.auth_token")
    if not token:
        path = project_root / ".api-token"
        if path.is_symlink():
            raise RuntimeError("Refusing to read a symlink for .api-token.")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            token = path.read_text(encoding="utf-8").strip()
            os.chmod(path, 0o600)
        else:
            token = secrets.token_urlsafe(32)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token + "\n")
            log.info("Dashboard access token created at %s. Keep this file private.", path)
    if not isinstance(token, str) or not token.isascii() or len(token) < 24 or any(char.isspace() for char in token):
        raise RuntimeError("API token must be at least 24 characters without whitespace.")
    return token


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
               project_root: Path | None = None, token: str | None = None,
               job_executor: Callable | None = None, start_worker: bool = True) -> FastAPI:
    root = (project_root or PROJECT_ROOT).resolve()
    config = config_loader or load_config
    operation_lock = threading.RLock()
    current_config: list[Config | None] = [None]
    gemini_check: dict[str, Any] = {}

    def cfg() -> Config:
        return current_config[0] or config()

    def scoped_settings(out: str = "") -> Config:
        try:
            return _scoped_config(cfg(), out)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def execute(kind: str, payload: dict, event: Callable, control: Callable) -> dict:
        settings = _scoped_config(cfg(), payload.get("out", ""))
        user_id = str(payload.get("user_id", "default"))
        if kind in {"generate", "scrape"}:
            pipe = Pipeline(settings, force=payload.get("force", False), on_event=event, check_control=control,
                           user_id=user_id)
            if kind == "generate":
                return pipe.generate(payload["asins"], only_slots=payload.get("onlySlots"),
                                     extra_notes=payload.get("notes", ""), user_id=user_id)
            products = pipe.scrape(payload["asins"])
            good = sum(product.scrape_status == "ok" for product in products.values())
            return {"ok": good, "failed": len(payload["asins"]) - good}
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
        application.state.auth_token = _get_token(initial, root, token)
        database = initial.resolve(initial.get("api.jobs_db", str(root / "data" / "jobs.sqlite3")))
        manager = JobManager(database, job_executor or execute)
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
    origins = list(dict.fromkeys([*origins, *_lan_dashboard_origins(initial_config)]))
    application.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                               allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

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

    def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
        expected = getattr(request.app.state, "auth_token", None)
        if not expected:
            raise HTTPException(503, "API has not completed startup.")
        if not credentials or credentials.scheme.lower() != "bearer" or not secrets.compare_digest(credentials.credentials.encode(), expected.encode()):
            raise HTTPException(401, "A valid dashboard API token is required.")

    def authorize_user(request: Request) -> dict[str, Any]:
        """Validate per-user API token from X-User-Token header."""
        token = request.headers.get("x-user-token")
        if not token:
            raise HTTPException(401, "Authentication required. Provide X-User-Token header.")
        user = user_manager.get_user_by_token(token)
        if not user:
            raise HTTPException(401, "Invalid or expired user token. Please log in again.")
        if user.get("status") != "active":
            raise HTTPException(403, "User account is not active.")
        return user

    def manager(request: Request) -> JobManager:
        return request.app.state.jobs

    # Public endpoints (no auth required) vs user-authenticated endpoints
    public = []
    protected = [Depends(authorize_user)]

    def output_folders() -> dict[str, Any]:
        """Existing batch/seller folders under output.root (never nested paths)."""
        base = cfg().out_root()

        def products(directory: Path) -> int:
            try:
                return sum(entry.is_dir() and bool(ASIN_PATTERN.fullmatch(entry.name))
                           for entry in directory.iterdir())
            except OSError:
                return 0

        folders = []
        if base.is_dir() and not base.is_symlink():
            for entry in base.iterdir():
                # Names starting with "_" or "." are working directories, not batches.
                if (entry.is_dir() and not entry.is_symlink()
                        and not ASIN_PATTERN.fullmatch(entry.name)):
                    try:
                        name = validate_out_folder(entry.name)
                    except ValueError:
                        continue
                    if name:
                        folders.append({"name": name, "products": products(entry)})
        folders.sort(key=lambda item: item["name"].casefold())
        return {"default": "", "defaultProducts": products(base) if base.is_dir() else 0,
                "folders": [item["name"] for item in folders], "details": folders}

    @application.get("/api/outputs", dependencies=protected)
    def list_outputs():
        return api_ok(output_folders())

    @application.post("/api/outputs", dependencies=protected, status_code=201)
    def create_output(req: OutputFolderRequest):
        """Create output/<name> so a batch or seller can be selected before its first job."""
        base = cfg().out_root().resolve()
        target = (base / req.name).resolve()
        if target.parent != base:
            raise HTTPException(422, "Output folder must be directly inside the output directory.")
        existed = target.is_dir()
        with operation_lock:
            target.mkdir(parents=True, exist_ok=True)
        return api_ok({**output_folders(), "created": req.name},
                      f"Folder {req.name} already exists." if existed else f"Folder {req.name} created.")

    @application.post("/api/download", dependencies=protected)
    def download_images(req: DownloadRequest):
        """Stream the current, verified generated images of the requested products as a ZIP."""
        settings = scoped_settings(req.out)
        wanted = set(req.slotIds or [])
        files: list[tuple[Path, str]] = []
        for asin in req.asins:
            try:
                slots = _slots(settings, asin)
            except HTTPException:
                continue  # unknown here; other requested products are still packed
            for slot in slots:
                if slot["status"] != "completed" or (wanted and slot["id"] not in wanted):
                    continue
                if req.approvedOnly and slot["reviewStatus"] != "approved":
                    continue
                path = _image_path(settings, asin, {"file": slot.get("file")})
                if path:
                    files.append((path, f"{asin}/{path.name}"))
        if not files:
            raise HTTPException(404, "No approved images to download yet." if req.approvedOnly
                                else "No completed images to download yet.")
        # Images are already compressed, so they are stored rather than deflated.
        archive = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
            for path, name in files:
                bundle.write(path, name)
        size = archive.tell()
        archive.seek(0)

        def chunks():
            try:
                while block := archive.read(1024 * 1024):
                    yield block
            finally:
                archive.close()

        label = req.asins[0] if len(req.asins) == 1 else f"{len(req.asins)}-products"
        filename = f"{settings.out_folder or 'images'}-{label}.zip"
        return StreamingResponse(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Content-Length": str(size),
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "X-Image-Count": str(len(files))})

    @application.get("/api/asins/{asin}/plan", dependencies=protected)
    def get_plan(asin: str, out: str = ""):
        """The saved creative plan: who planned it, the invented model, and each panel prompt."""
        asin = normalize_asin(asin)
        settings = scoped_settings(out)
        directory = _asin_dir(settings, asin)
        path = directory / "prompts" / "prompts.json"
        if path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError("Prompt path is outside its ASIN directory.")
        document = read_json(path, {})
        if not isinstance(document, dict) or not document.get("slots"):
            raise HTTPException(404, "No prompts have been prepared for this product yet.")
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
                        "prompt": str(item.get("prompt") or "")}
                       for item in document["slots"] if isinstance(item, dict)],
        })

    @application.get("/api/asins", dependencies=protected)
    def list_asins(request: Request, search: str = "", status: list[str] = Query(default=[]),
                   brand: list[str] = Query(default=[]), date_from: str | None = None,
                   date_to: str | None = None, out: str = ""):
        records = _asin_records(scoped_settings(out), manager(request))
        text = search.casefold()
        states = {value.casefold() for value in status}
        brands = {value.casefold() for value in brand}
        return api_ok([row for row in records
                       if (not text or text in f"{row['asin']} {row['title']} {row['brand']}".casefold())
                       and (not states or row["status"].casefold() in states)
                       and (not brands or row["brand"].casefold() in brands)
                       and (not date_from or row["createdAt"][:10] >= date_from[:10])
                       and (not date_to or row["createdAt"][:10] <= date_to[:10])])

    @application.get("/api/asins/{asin}", dependencies=protected)
    def get_asin(asin: str, request: Request, out: str = ""):
        asin = normalize_asin(asin)
        for row in _asin_records(scoped_settings(out), manager(request)):
            if row["asin"] == asin:
                return api_ok(row)
        raise HTTPException(404, "ASIN not found.")

    def enqueue(request: Request, kind: str, payload: dict) -> dict:
        with operation_lock:
            job = manager(request).enqueue(kind, payload)
        return api_ok({"jobId": job["id"]}, "Job queued.")

    @application.post("/api/asins", dependencies=protected, status_code=202)
    def add_asins(req: ASINRequest, request: Request):
        return enqueue(request, "scrape", req.model_dump())

    @application.get("/api/asins/{asin}/slots", dependencies=protected)
    def get_slots(asin: str, out: str = ""):
        return api_ok(_slots(scoped_settings(out), normalize_asin(asin)))

    @application.get("/api/asins/{asin}/slots/{slot_id}/image", dependencies=protected)
    def get_slot_image(asin: str, slot_id: str, out: str = ""):
        asin, slot_id = normalize_asin(asin), normalize_slot(slot_id)
        if slot_id not in SLOT_IDS:
            raise HTTPException(404, "Slot not found.")
        settings = scoped_settings(out)
        slot = _manifest(settings, asin).get("slots", {}).get(slot_id, {})
        path = _image_path(settings, asin, slot)
        if not path:
            raise HTTPException(404, "Generated image not found.")
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @application.post("/api/asins/{asin}/review", dependencies=protected)
    def review_asin(asin: str, req: ReviewRequest, request: Request, out: str = ""):
        asin = normalize_asin(asin)
        settings = scoped_settings(out)
        with operation_lock, _write_lock(settings):
            if any(asin in job["asins"] for job in manager(request).store.records(unfinished=True)
                   if str((job.get("payload") or {}).get("out", "") or "") == settings.out_folder):
                raise HTTPException(409, "Wait until this ASIN's queued or active job finishes before reviewing it.")
            manifest = _manifest(settings, asin)
            if not manifest:
                raise HTTPException(404, "ASIN not found.")
            slots = manifest.get("slots", {})
            selected = req.slot_ids or [slot_id for slot_id in SLOT_IDS if slots.get(slot_id, {}).get("status") == "ok"]
            if not set(selected).issubset(SLOT_IDS):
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
                slot["review"] = {"status": state, "notes": req.notes, "at": utc_now(), "file_sha256": _digest(path)}
                slot["review_status"] = state
                slot["file_sha256"] = _digest(path)
                slot["image_fingerprint"] = image_fingerprint(path)
            manifest["updated_at"] = utc_now()
            write_json(_asin_dir(settings, asin) / "manifest.json", manifest)
            write_bundle_index(settings, asin, manifest)
        return api_ok(_slots(settings, asin), "Review saved for the selected generated images.")

    @application.post("/api/generate", dependencies=protected, status_code=202)
    def start_generation(req: GenerateRequest, request: Request):
        if req.onlySlots:
            allowed = {item["id"] for item in _catalog(cfg())}
            if not set(req.onlySlots).issubset(allowed):
                raise HTTPException(422, "Requested slot IDs are not in the configured template pack.")
        return enqueue(request, "generate", req.model_dump())

    @application.get("/api/jobs", dependencies=protected)
    def list_jobs(request: Request, limit: int = Query(default=200, ge=1, le=1000)):
        return api_ok([public_job(job) for job in manager(request).store.list(limit)])

    @application.get("/api/jobs/{job_id}", dependencies=protected)
    def get_job(job_id: str, request: Request):
        job = manager(request).store.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found.")
        return api_ok(public_job(job))

    @application.post("/api/jobs/control", dependencies=protected)
    def control_job(req: JobControlRequest, request: Request):
        try:
            with operation_lock:
                result = manager(request).control(req.jobId, req.action)
        except KeyError:
            raise HTTPException(404, "Job not found.") from None
        except JobConflict as exc:
            raise HTTPException(409, str(exc)) from None
        return api_ok(result, "Job control applied. Running operations stop or pause at their next safe checkpoint.")

    @application.get("/api/watermark/jobs", dependencies=protected)
    def watermark_jobs(request: Request, out: str = ""):
        settings = scoped_settings(out)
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

    @application.post("/api/watermark/clean", dependencies=protected, status_code=202)
    def run_watermark_clean(req: ASINRequest, request: Request):
        if not cfg().get("watermark.enabled", False):
            raise HTTPException(409, "Enable and configure the watermark engine before starting cleanup.")
        return enqueue(request, "watermark", req.model_dump())

    @application.get("/api/stats", dependencies=protected)
    def get_stats(request: Request, out: str = ""):
        settings = scoped_settings(out)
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
            if job["kind"] == "generate" and job.get("startedAt") and job.get("completedAt"):
                durations.append(max(0, (datetime.fromisoformat(job["completedAt"]) - datetime.fromisoformat(job["startedAt"])).total_seconds()))
        return api_ok({"totalASINs": len(rows), "completedToday": completed_today,
                       "inProgress": sum(row["status"] in {"queued", "generating", "scraping", "cleaning", "paused"} for row in rows),
                       "failed": sum(row["status"] in {"failed", "partial"} for row in rows),
                       "totalImagesGenerated": total_images, "successRate": round(100 * total_images / (total_images + failures), 1) if total_images + failures else 0,
                       "watermarkRemoved": removed, "watermarkIssues": issues, "ok": completed,
                       "slotsOk": total_images, "slotsFailed": failures, "totalTime": round(sum(durations), 1),
                       "avgGenerationTime": round(sum(durations) / len(durations), 1) if durations else 0,
                       "reviewPending": pending, "reviewApproved": approved, "reviewRejected": rejected})

    def require_local_gemini_action(request: Request) -> None:
        """Allow Chrome process controls only when explicitly configured."""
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
        require_local_gemini_action(request)
        with operation_lock:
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
        require_local_gemini_action(request)
        with operation_lock:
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
        require_local_gemini_action(request)
        with operation_lock:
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

    @application.get("/health", include_in_schema=False)
    def liveness():
        """Minimal unauthenticated liveness for local health monitors."""
        return {"status": "ok"}

    @application.get("/api/health", dependencies=protected)
    def get_health(request: Request):
        settings = cfg()
        mode = settings.get("gemini.browser_mode", "existing")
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
                                "queued": sum(job["status"] == "queued" for job in jobs), "workerRunning": manager(request).running}})

    @application.get("/api/settings", dependencies=protected)
    def get_settings():
        return api_ok(public_settings(cfg()))

    @application.post("/api/settings", dependencies=protected)
    def save_settings(req: SettingsRequest, request: Request):
        with operation_lock:
            if manager(request).store.active_count():
                raise HTTPException(409, "Finish or cancel queued and active jobs before changing settings.")
            with _write_lock(cfg()):
                saved = persist_settings(cfg(), req.settings, root)
                saved.out_root().mkdir(parents=True, exist_ok=True)
                current_config[0] = saved
        return api_ok(public_settings(saved), "Settings validated and saved.")

    # ------------------------------------------------------------------ auth models (regular BaseModel, no extra="forbid")

    class LoginRequest(BaseModel):
        username: str = Field(min_length=1, max_length=64)
        password: str = Field(min_length=1, max_length=128)

    class RegisterRequest(BaseModel):
        username: str = Field(min_length=3, max_length=64)
        password: str = Field(min_length=6, max_length=128)
        email: str = Field(max_length=128)
        role: str = Field(default="user")

    class ChangePasswordRequest(BaseModel):
        old_password: str = Field(min_length=1, max_length=128)
        new_password: str = Field(min_length=6, max_length=128)

    class EmailTokenRequest(BaseModel):
        email: str = Field(max_length=128)

    # ------------------------------------------------------------------ auth routes (no auth required)

    @application.post("/api/auth/login")
    def api_login(req: LoginRequest):
        try:
            user = user_manager.authenticate(req.username, req.password)
        except Exception as exc:
            log.exception("Login authentication error for user %s", req.username)
            raise HTTPException(500, "Authentication service error.") from exc
        if not user:
            log.warning("Failed login attempt for user: %s", req.username)
            raise HTTPException(401, "Invalid username or password.")
        log.info("Successful login for user: %s (role=%s)", req.username, user.get("role"))
        return api_ok({
            "token": user["api_token"],
            "user": {k: v for k, v in user.items() if k not in ("password_hash", "salt", "api_token")},
        }, "Login successful.")

    @application.post("/api/auth/register")
    def api_register(req: RegisterRequest):
        user = user_manager.create_user(
            req.username, req.password, req.email, req.role
        )
        if not user:
            raise HTTPException(409, "User already exists.")
        return api_ok({
            "token": user["api_token"],
            "user": {k: v for k, v in user.items() if k not in ("password_hash", "salt", "api_token")},
        }, "Registration successful.")

    @application.post("/api/auth/logout")
    def api_logout():
        return api_ok(None, "Logged out. Clear your stored token on the client side.")

    @application.get("/api/auth/me")
    def api_me(request: Request):
        user = authorize_user(request)
        return api_ok({"user": user})

    @application.post("/api/auth/change-password")
    def api_change_password(req: ChangePasswordRequest, request: Request):
        user = authorize_user(request)
        if not user_manager.change_password(user["username"], req.old_password, req.new_password):
            raise HTTPException(400, "Current password is incorrect.")
        return api_ok(None, "Password changed successfully.")

    @application.post("/api/auth/rotate-token")
    def api_rotate_token(request: Request):
        user = authorize_user(request)
        new_token = user_manager.rotate_token(user["username"])
        if not new_token:
            raise HTTPException(404, "User not found.")
        return api_ok({"token": new_token}, "API token rotated successfully.")

    @application.post("/api/auth/token-from-email")
    def api_token_from_email(req: EmailTokenRequest):
        """Generate a new API token for the user with the given email address.
        No authentication required - any existing user can request their token."""
        result = user_manager.generate_token_for_email(req.email)
        if not result:
            raise HTTPException(404, "No user found with that email address.")
        return api_ok(
            {
                "token": result["api_token"],
                "user": {
                    "username": result["username"],
                    "email": result["email"],
                    "role": result["role"],
                    "status": result["status"],
                },
            },
            "API token generated successfully.",
        )

    # ------------------------------------------------------------------ user management routes (admin only)

    def _require_admin(user: dict[str, Any]) -> dict[str, Any]:
        if user.get("role") not in ("super_admin", "admin"):
            raise HTTPException(403, "Admin access required.")
        return user

    @application.get("/api/users")
    def api_list_users(request: Request):
        current = authorize_user(request)
        _require_admin(current)
        return api_ok({"users": user_manager.list_users()})

    @application.get("/api/users/{username}")
    def api_get_user(username: str, request: Request):
        current = authorize_user(request)
        if username != current["username"] and current.get("role") != "super_admin":
            raise HTTPException(403, "Can only view your own profile unless super admin.")
        user = user_manager.get_user(username)
        if not user:
            raise HTTPException(404, "User not found.")
        return api_ok({"user": user})

    @application.put("/api/users/{username}")
    def api_update_user(username: str, req: RegisterRequest, request: Request):
        current = authorize_user(request)
        if username != current["username"] and current.get("role") != "super_admin":
            raise HTTPException(403, "Can only edit your own profile unless super admin.")
        user = user_manager.update_user(username, {
            "email": req.email,
            "role": req.role,
        }, modified_by=current["username"])
        if not user:
            raise HTTPException(404, "User not found.")
        return api_ok({"user": user}, "User updated.")

    @application.delete("/api/users/{username}")
    def api_delete_user(username: str, request: Request):
        current = authorize_user(request)
        _require_admin(current)
        if not user_manager.delete_user(username):
            raise HTTPException(404, "User not found or cannot be deleted.")
        return api_ok(None, "User deleted.")

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    startup_config = load_config()
    uvicorn.run(app, host=str(startup_config.get("api.host", "127.0.0.1")),
                port=int(startup_config.get("api.port", 8000)), workers=1)
