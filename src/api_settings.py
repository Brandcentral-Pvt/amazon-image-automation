"""Validated, deliberately limited dashboard settings and safe persistence."""
from __future__ import annotations

import copy
import ipaddress
import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import Config
from .catalog_rules import CatalogRules, effective_rules


def validate_cdp_url(value: str) -> str:
    """A health check must never become an arbitrary-network request proxy."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        local = host == "localhost" or (bool(host) and ipaddress.ip_address(host).is_loopback)
    except (ValueError, TypeError):
        raise ValueError("CDP URL must use a loopback address and a valid port.") from None
    if (parsed.scheme != "http" or not local or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}
            or port is None):
        raise ValueError("CDP URL must be http://127.0.0.1:port, http://[::1]:port or http://localhost:port.")
    return value.rstrip("/")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerationSettings(StrictModel):
    provider: Literal["gemini", "chatgpt"] | None = None


class GeminiSettings(StrictModel):
    browserMode: Literal["existing", "isolated"] | None = None
    cdpUrl: str | None = Field(default=None, max_length=200)
    maxReferenceImages: int | None = Field(default=None, ge=1, le=20)
    attachReferencesEverySlot: bool | None = None
    slotRetries: int | None = Field(default=None, ge=0, le=5)
    parallelTabs: int | None = Field(default=None, ge=1, le=8)
    parallelAnchorFirst: bool | None = None
    generationTimeoutSec: int | None = Field(default=None, ge=30, le=900)
    uploadWaitSec: int | None = Field(default=None, ge=1, le=120)
    betweenSlotsSec: tuple[float, float] | None = None
    newChatPerSlot: bool | None = None
    aspectRatio: Literal["3:4"] | None = None

    @field_validator("cdpUrl")
    @classmethod
    def cdp_loopback(cls, value):
        return validate_cdp_url(value) if value is not None else value

    @field_validator("betweenSlotsSec")
    @classmethod
    def delay_range(cls, value):
        if value is not None and not (0 <= value[0] <= value[1] <= 3600):
            raise ValueError("Delay range must be ordered and between 0 and 3600 seconds.")
        return value


class ChatGPTSettings(StrictModel):
    parallelTabs: int | None = Field(default=None, ge=1, le=8)
    maxReferenceImages: int | None = Field(default=None, ge=1, le=20)
    generationTimeoutSec: int | None = Field(default=None, ge=30, le=900)
    planningTimeoutSec: int | None = Field(default=None, ge=30, le=900)
    uploadTimeoutSec: int | None = Field(default=None, ge=10, le=180)


class StudioSettings(StrictModel):
    panelWidth: int | None = Field(default=None, ge=1000, le=8192)
    panelHeight: int | None = Field(default=None, ge=1000, le=8192)
    panelCount: Literal[8] | None = None
    aiPlanning: bool | None = None
    aiShotValidation: bool | None = None
    autoGenerateAfterScrape: bool | None = None


class ScraperSettings(StrictModel):
    domain: str | None = Field(default=None, max_length=40)
    locale: str | None = Field(default=None, max_length=20, pattern=r"^[A-Za-z]{2,3}[-_][A-Za-z]{2,4}$")
    maxGalleryImages: int | None = Field(default=None, ge=1, le=50)
    minImagePx: int | None = Field(default=None, ge=100, le=4096)
    scrollPasses: int | None = Field(default=None, ge=0, le=20)
    pageTimeoutMs: int | None = Field(default=None, ge=5000, le=300000)
    delayBetweenAsins: tuple[float, float] | None = None

    @field_validator("domain")
    @classmethod
    def amazon_domain(cls, value):
        if value is not None and not re.fullmatch(r"amazon\.(?:in|com|co\.uk|de|fr|it|es|ca|com\.au|co\.jp|ae|sa|com\.br|com\.mx|nl|se|pl|com\.be|sg|com\.tr|co\.za|eg)", value):
            raise ValueError("Choose a supported Amazon marketplace domain without scheme or path.")
        return value

    @field_validator("delayBetweenAsins")
    @classmethod
    def delay_range(cls, value):
        return GeminiSettings.delay_range(value)


class PAAPISettings(StrictModel):
    accessKey: str | None = Field(default=None, max_length=100)
    secretKey: str | None = Field(default=None, max_length=100)
    associateTag: str | None = Field(default=None, max_length=100)
    marketplace: str | None = Field(default=None, max_length=10)


class SPAPISettings(StrictModel):
    clientId: str | None = Field(default=None, max_length=100)
    clientSecret: str | None = Field(default=None, max_length=100)
    refreshToken: str | None = Field(default=None, max_length=500)
    marketplaceId: str | None = Field(default=None, max_length=20)
    region: str | None = Field(default=None, max_length=10)


class WatermarkSettings(StrictModel):
    enabled: bool | None = None
    engineDir: str | None = Field(default=None, max_length=1000)
    python: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=1000)
    device: Literal["auto", "cpu", "cuda"] | None = None
    threads: int | None = Field(default=None, ge=0, le=128)
    timeoutSec: int | None = Field(default=None, ge=10, le=900)


class OutputSettings(StrictModel):
    root: str | None = Field(default=None, min_length=1, max_length=1000)
    keepBaseImages: Literal[True] | None = None


class SettingsUpdate(StrictModel):
    catalog: CatalogRules | None = None
    generation: GenerationSettings | None = None
    gemini: GeminiSettings | None = None
    chatgpt: ChatGPTSettings | None = None
    studio: StudioSettings | None = None
    scraper: ScraperSettings | None = None
    watermark: WatermarkSettings | None = None
    output: OutputSettings | None = None
    paapi: PAAPISettings | None = None
    spapi: SPAPISettings | None = None


SETTINGS_MAP = {
    "generation": {"provider": ("generation.provider", "gemini")},
    "gemini": {
        "browserMode": ("gemini.browser_mode", "existing"),
        "cdpUrl": ("gemini.cdp_url", "http://127.0.0.1:9222"),
        "maxReferenceImages": ("gemini.max_reference_images", 6),
        "attachReferencesEverySlot": ("gemini.attach_references_every_slot", True),
        "slotRetries": ("gemini.slot_retries", 2),
        "parallelTabs": ("gemini.parallel_tabs", 8),
        "parallelAnchorFirst": ("gemini.parallel_anchor_first", True),
        "generationTimeoutSec": ("gemini.generation_timeout_sec", 180),
        "uploadWaitSec": ("gemini.upload_wait_sec", 8),
        "betweenSlotsSec": ("gemini.between_slots_sec", [15, 30]),
        "newChatPerSlot": ("gemini.new_chat_per_slot", False),
        "aspectRatio": ("gemini.aspect_ratio", "3:4"),
    },
    "chatgpt": {
        "parallelTabs": ("chatgpt.parallel_tabs", 7),
        "maxReferenceImages": ("chatgpt.max_reference_images", 6),
        "generationTimeoutSec": ("chatgpt.generation_timeout_sec", 300),
        "planningTimeoutSec": ("chatgpt.planning_timeout_sec", 240),
        "uploadTimeoutSec": ("chatgpt.upload_timeout_sec", 45),
    },
    "studio": {
        "panelWidth": ("studio.panel_width", 1536),
        "panelHeight": ("studio.panel_height", 2048),
        "aiPlanning": ("studio.ai_planning", True),
        "aiShotValidation": ("studio.ai_shot_validation", True),
        "autoGenerateAfterScrape": ("studio.auto_generate_after_scrape", True),
    },
    "scraper": {
        "domain": ("amazon.domain", "amazon.in"), "locale": ("amazon.locale", "en-IN"),
        "maxGalleryImages": ("amazon.max_gallery_images", 12),
        "minImagePx": ("amazon.min_image_px", 500),
        "scrollPasses": ("amazon.scroll_passes", 4),
        "pageTimeoutMs": ("amazon.page_timeout_ms", 45000),
        "delayBetweenAsins": ("amazon.delay_between_asins", [4, 9]),
    },
    "watermark": {
        "enabled": ("watermark.enabled", False), "engineDir": ("watermark.engine_dir", ""),
        "python": ("watermark.python", ""), "model": ("watermark.model", ""),
        "device": ("watermark.device", "cpu"), "threads": ("watermark.threads", 0),
        "timeoutSec": ("watermark.timeout_sec", 180),
    },
    "output": {
        "root": ("output.root", "output"), "keepBaseImages": ("output.keep_base_images", True),
    },
    "paapi": {
        "accessKey": ("paapi.access_key", ""),
        "secretKey": ("paapi.secret_key", ""),
        "associateTag": ("paapi.associate_tag", ""),
        "marketplace": ("paapi.marketplace", "IN"),
    },
    "spapi": {
        "clientId": ("spapi.client_id", ""),
        "clientSecret": ("spapi.client_secret", ""),
        "refreshToken": ("spapi.refresh_token", ""),
        "marketplaceId": ("spapi.marketplace_id", "A21TJRUUN4KGV"),
        "region": ("spapi.region", "eu"),
    },
}


# API credentials are write-only. A blank form value preserves the existing
# credential; deliberate removal is performed in local config.yaml.
PRIVATE_FIELDS = {"paapi": {"accessKey", "secretKey"},
                  "spapi": {"clientId", "clientSecret", "refreshToken"}}


def public_settings(cfg: Config) -> dict:
    result = {group: {name: cfg.get(key, default) for name, (key, default) in fields.items()}
              for group, fields in SETTINGS_MAP.items()}
    for group, fields in PRIVATE_FIELDS.items():
        for field in fields:
            result[group][field] = ""
    result["catalog"] = effective_rules(cfg)
    result["generation"]["provider"] = str(cfg.get("generation.provider", "gemini"))
    result["studio"]["panelCount"] = 8
    result["output"]["keepBaseImages"] = True
    return result


def persist_settings(cfg: Config, update: SettingsUpdate, project_root: Path) -> Config:
    """Merge into raw YAML, preserving environment placeholders and secrets."""
    source = cfg.path
    target = project_root / "config.yaml" if not source or source.name == "config.example.yaml" else source
    if target.exists():
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    elif source and source.exists():
        raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    else:
        raw = copy.deepcopy(cfg.data)
    if not isinstance(raw, dict):
        raise ValueError("Configuration must contain a YAML mapping.")
    incoming = update.model_dump(exclude_unset=True, exclude_none=True, mode="json")
    if "catalog" in incoming:
        raw.setdefault("catalog", {})["rules"] = update.catalog.model_dump(mode="json")
    for group, values in incoming.items():
        if group == "catalog":
            continue
        for name, value in values.items():
            if name in PRIVATE_FIELDS.get(group, set()) and not str(value).strip():
                continue
            if group == "studio" and name == "panelCount":
                continue
            dotted, _default = SETTINGS_MAP[group][name]
            section, key = dotted.split(".", 1)
            if raw.get(section) is None:
                raw[section] = {}
            if not isinstance(raw[section], dict):
                raise ValueError(f"{section} must contain a configuration mapping.")
            raw[section][key] = value
    raw.setdefault("generation", {}).setdefault("provider", "gemini")
    candidate = Config(raw, target)
    width = int(candidate.get("studio.panel_width", 1536))
    height = int(candidate.get("studio.panel_height", 2048))
    if width * 4 != height * 3:
        raise ValueError("Panel dimensions must have the exact 3:4 portrait ratio.")
    validate_cdp_url(str(candidate.get("gemini.cdp_url", "http://127.0.0.1:9222")))
    candidate.validate()
    from .worker_profiles import topology
    if topology(candidate) != topology(cfg):
        raise ValueError("Worker topology changed on disk. Restart the API before saving settings.")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".yaml", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(raw, handle, sort_keys=False, allow_unicode=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return candidate
