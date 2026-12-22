"""Config loader: config.yaml + ${ENV} expansion + .env support."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .utils import PROJECT_ROOT, log, parse_aspect, direct_child, validate_asin

_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")
_OUT_FOLDER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                     *(f"lpt{i}" for i in range(1, 10))}


def validate_out_folder(value: str | None) -> str:
    """Return one safe batch/seller folder name, or an empty default marker."""
    text = str(value or "").strip()
    if not text:
        return ""
    if (not _OUT_FOLDER_PATTERN.fullmatch(text) or text.endswith(".")
            or text.split(".", 1)[0].casefold() in _WINDOWS_RESERVED):
        raise ValueError(
            "Output folder must be one safe name using letters, digits, dot, "
            "underscore or hyphen (maximum 64 characters).")
    return text


class ConfigError(RuntimeError):
    """Raised when config.yaml is missing required fields or has invalid values."""


# Dotted paths that must exist in config.yaml for the pipeline to run.
# watermark.engine_dir is conditionally required (only when watermark.enabled).
REQUIRED_FIELDS = (
    "amazon.domain",
    "output.root",
)

CONDITIONAL_REQUIRED = (
    ("watermark.enabled", "watermark.engine_dir"),
)


def _load_dotenv(path: Path) -> None:
    from dotenv import load_dotenv
    load_dotenv(path, override=False)


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


class Config:
    """Thin dict wrapper with dotted access: cfg.get('gemini.selectors.file_input')."""

    def __init__(self, data: dict[str, Any], path: Path | None = None):
        self.data = _expand(data)
        self.path = path
        self.out_folder = ""
        self.seller_id: str | None = None

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def root(self) -> Path:
        return PROJECT_ROOT

    def validate(self) -> None:
        """Ensure all required fields are present; raises ConfigError otherwise."""
        if not isinstance(self.data, dict):
            raise ConfigError("Configuration must be a YAML mapping")
        missing: list[str] = []
        for field in REQUIRED_FIELDS:
            if not self.get(field):
                missing.append(field)
        for enabled_field, required_field in CONDITIONAL_REQUIRED:
            if self.get(enabled_field) and not self.get(required_field):
                missing.append(required_field)
        if missing:
            joined = ", ".join(sorted(missing))
            raise ConfigError(
                f"config.yaml is missing required fields: {joined}. "
                f"Copy config.example.yaml -> config.yaml and fill them in."
            )
        from .worker_profiles import validate_worker_settings
        validate_worker_settings(self)
        provider = str(self.get("generation.provider", "gemini")).strip().lower()
        if provider not in {"gemini", "chatgpt"}:
            raise ConfigError("generation.provider must be gemini or chatgpt.")
        backend = str(self.get("image.backend", "chatgpt_web" if provider == "chatgpt" else "gemini_web")).lower()
        aliases = {"gemini": {"gemini", "gemini_web"},
                   "chatgpt": {"chatgpt", "chatgpt_web"}}
        if backend not in aliases[provider]:
            raise ConfigError("image.backend conflicts with generation.provider; use the selected web provider.")
        if provider == "gemini" and self.get("gemini.enabled", True) is False:
            raise ConfigError("Gemini generation is selected but gemini.enabled is false.")
        if provider == "chatgpt":
            chatgpt_url = urlsplit(str(self.get("chatgpt.url", "https://chatgpt.com/")))
            if (chatgpt_url.scheme != "https" or chatgpt_url.hostname != "chatgpt.com"
                    or chatgpt_url.username or chatgpt_url.password):
                raise ConfigError("chatgpt.url must be an HTTPS URL on chatgpt.com")
            if self.get("chatgpt.enabled", True) is False:
                raise ConfigError("ChatGPT generation is selected but chatgpt.enabled is false.")
            try:
                chatgpt_max_references = int(self.get("chatgpt.max_reference_images", 6))
            except (TypeError, ValueError):
                raise ConfigError("chatgpt.max_reference_images must be an integer between 1 and 20") from None
            if not 1 <= chatgpt_max_references <= 20:
                raise ConfigError("chatgpt.max_reference_images must be between 1 and 20")
        if self.get("output.keep_base_images", True) is False:
            raise ConfigError("Product reference images must be retained for generation and verified resume. Set output.keep_base_images: true.")
        domain = str(self.get("amazon.domain"))
        if not re.fullmatch(r"amazon\.(?:in|com|co\.uk|de|ae|sa|ca|com\.au|fr|it|es|co\.jp|com\.br|com\.mx|nl|se|pl|sg|com\.be|co\.za|com\.tr|eg)", domain):
            raise ConfigError("amazon.domain must be a supported Amazon marketplace hostname")
        if provider == "gemini":
            url = urlsplit(str(self.get("gemini.url", "https://gemini.google.com/images")))
            if url.scheme != "https" or url.hostname != "gemini.google.com" or url.username or url.password:
                raise ConfigError("gemini.url must be an HTTPS URL on gemini.google.com")
            account_email = str(self.get("gemini.account_email", "") or "").strip()
            if account_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account_email):
                raise ConfigError("gemini.account_email must be a valid email address or empty")
        if self.get("gemini.browser_mode", "existing") not in ("existing", "isolated"):
            raise ConfigError("gemini.browser_mode must be existing or isolated")
        if self.get("gemini.use_own_chrome_profile", False) or self.get("gemini.recopy_chrome_profile", False):
            raise ConfigError("Copying or refreshing Chrome profiles is disabled. Use normal login and browser-start with one dedicated profile.")
        if self.get("studio.model_policy", "fresh") not in ("fresh", "preserve_reference"):
            raise ConfigError("studio.model_policy must be fresh or preserve_reference")
        if self.get("studio.background_policy", "consistent") not in ("consistent", "preserve_reference"):
            raise ConfigError("studio.background_policy must be consistent or preserve_reference")
        if not isinstance(self.get("studio.auto_generate_after_scrape", True), bool):
            raise ConfigError("studio.auto_generate_after_scrape must be true or false")
        check_provider = str(self.get("generation.provider", "gemini")).strip().lower()
        for key in ("enabled", "reject_reference_echo", "reject_duplicate_panel"):
            if self.get(f"{check_provider}.image_check.{key}", True) is False:
                raise ConfigError(f"{check_provider}.image_check.{key} cannot be disabled")
        try:
            width = int(self.get("studio.panel_width", 1536))
            height = int(self.get("studio.panel_height", 2048))
            aspect = parse_aspect(str(self.get("studio.panel_aspect", "3:4")))
            provider = str(self.get("generation.provider", "gemini")).strip().lower()
            aspect_key = "chatgpt.aspect_ratio" if provider == "chatgpt" else "gemini.aspect_ratio"
            ui_aspect = parse_aspect(str(self.get(aspect_key, "3:4")))
            if not (256 <= width <= height <= 8192 and max(width, height) >= 1000):
                raise ValueError("square or portrait dimensions must be between 256 and 8192 pixels, longest side at least 1000")
            if aspect is None or ui_aspect is None or abs(width / height - aspect) > 0.001 or abs(aspect - ui_aspect) > 0.001:
                raise ValueError("studio dimensions, studio.panel_aspect, and the selected provider's aspect ratio must match")
            if not 0 <= int(self.get("gemini.slot_retries", 2)) <= 5:
                raise ValueError("gemini.slot_retries must be between 0 and 5")
            if not 1 <= int(self.get("gemini.parallel_tabs", 8)) <= 8:
                raise ValueError("gemini.parallel_tabs must be between 1 and 8")
            if not 1 <= int(self.get("chatgpt.parallel_tabs", 7)) <= 8:
                raise ValueError("chatgpt.parallel_tabs must be between 1 and 8")
            if not 0 <= int(self.get("chatgpt.slot_retries", 2)) <= 5:
                raise ValueError("chatgpt.slot_retries must be between 0 and 5")
            stagger = self.get("gemini.parallel_stagger_sec", [1.2, 2.5])
            if not (isinstance(stagger, (list, tuple)) and len(stagger) == 2
                    and 0 <= float(stagger[0]) <= float(stagger[1]) <= 60):
                raise ValueError("gemini.parallel_stagger_sec must be [min, max] between 0 and 60 seconds")
            nav_stagger = self.get("gemini.parallel_nav_stagger_sec", [1.0, 2.0])
            if not (isinstance(nav_stagger, (list, tuple)) and len(nav_stagger) == 2
                    and 0 <= float(nav_stagger[0]) <= float(nav_stagger[1]) <= 60):
                raise ValueError("gemini.parallel_nav_stagger_sec must be [min, max] between 0 and 60 seconds")
            if not 1 <= int(self.get("gemini.max_reference_images", 6)) <= 20:
                raise ValueError("gemini.max_reference_images must be between 1 and 20")
            aspect_tolerance = float(self.get(f"{check_provider}.image_check.aspect_tolerance", 0.03))
            max_tolerance = 0.15 if check_provider == "chatgpt" else 0.05
            if not 0 <= aspect_tolerance <= max_tolerance:
                raise ValueError(f"{check_provider} image aspect tolerance must be between 0 and {max_tolerance}")
            if not 1000 <= int(self.get(f"{check_provider}.image_check.min_long_side_px", 1000)) <= 8192:
                raise ValueError("generated source images must have a minimum long side between 1000 and 8192 pixels")
            if provider == "chatgpt":
                for key, low, high in (("generation_timeout_sec", 30, 900),
                                       ("planning_timeout_sec", 30, 900),
                                       ("upload_timeout_sec", 10, 180)):
                    if not low <= int(self.get(f"chatgpt.{key}", high if key != "upload_timeout_sec" else 45)) <= high:
                        raise ValueError(f"chatgpt.{key} must be between {low} and {high} seconds")
        except (TypeError, ValueError, ZeroDivisionError) as exc:
            raise ConfigError(str(exc)) from exc

    def set_out_folder(self, folder: str | None) -> "Config":
        """Scope all ASIN directories to ``<output.root>/<folder>``."""
        self.out_folder = validate_out_folder(folder)
        return self

    def out_root(self) -> Path:
        p = Path(self.get("output.root", "output"))
        base = (p if p.is_absolute() else PROJECT_ROOT / p).resolve()
        return direct_child(base, self.out_folder) if self.out_folder else base

    def source_asin_dir(self, asin: str) -> Path:
        return direct_child(self.out_root(), validate_asin(asin))

    def asin_dir(self, asin: str) -> Path:
        root = self.source_asin_dir(asin)
        profile = self.get("studio.marketplace_profile")
        if not profile:
            return root
        if profile.get("sharedMaster"):
            return direct_child(root, "catalog-master")
        from .marketplaces import validate_marketplace
        return direct_child(direct_child(root, "marketplaces"), validate_marketplace(profile["marketplace"]))

    def resolve(self, value: str | Path) -> Path:
        p = Path(value)
        return p if p.is_absolute() else PROJECT_ROOT / p


def load_config(path: str | Path | None = None) -> Config:
    _load_dotenv(PROJECT_ROOT / ".env")
    candidates = [Path(path)] if path else [
        PROJECT_ROOT / "config.yaml",
        PROJECT_ROOT / "config.example.yaml",
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            # `python run.py ... --headed` sets HEADED=1 -> show the browser
            if os.environ.get("HEADED"):
                data.setdefault("browser", {})["headless"] = False
            cfg = Config(data, candidate)
            cfg.validate()
            log.debug("config loaded from %s", candidate)
            return cfg
    raise FileNotFoundError("No config.yaml found. Copy config.example.yaml -> config.yaml")
