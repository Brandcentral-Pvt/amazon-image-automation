"""Config loader: config.yaml + ${ENV} expansion + .env support."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .utils import PROJECT_ROOT, log, parse_aspect, safe_child, validate_asin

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
            or text.casefold() in _WINDOWS_RESERVED):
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
    ("gemini.enabled", "gemini.url"),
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
        if str(self.get("generation.provider", "gemini")).lower() != "gemini":
            raise ConfigError("Only Gemini generation is supported. Set generation.provider: gemini.")
        if str(self.get("image.backend", "gemini_web")).lower() not in ("gemini", "gemini_web"):
            raise ConfigError("Only Gemini is supported. Remove image.backend or set it to gemini_web.")
        if self.get("gemini.enabled", True) is False:
            raise ConfigError("Gemini is the only image generator and must be enabled.")
        if self.get("output.keep_base_images", True) is False:
            raise ConfigError("Product reference images must be retained for generation and verified resume. Set output.keep_base_images: true.")
        domain = str(self.get("amazon.domain"))
        if not re.fullmatch(r"amazon\.(?:in|com|co\.uk|de|ae|sa|ca|com\.au|fr|it|es|co\.jp|com\.br|com\.mx|nl|se|pl|sg|com\.be|co\.za|com\.tr|eg)", domain):
            raise ConfigError("amazon.domain must be a supported Amazon marketplace hostname")
        url = urlsplit(str(self.get("gemini.url", "https://gemini.google.com/images")))
        if url.scheme != "https" or url.hostname != "gemini.google.com" or url.username or url.password:
            raise ConfigError("gemini.url must be an HTTPS URL on gemini.google.com")
        account_email = str(self.get("gemini.account_email", "") or "").strip()
        if account_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account_email):
            raise ConfigError("gemini.account_email must be a valid email address or empty")
        if self.get("gemini.browser_mode", "existing") not in ("existing", "isolated"):
            raise ConfigError("gemini.browser_mode must be existing or isolated")
        if self.get("gemini.use_own_chrome_profile", False) or self.get("gemini.recopy_chrome_profile", False):
            raise ConfigError("Copying or refreshing Chrome profiles is disabled for Gemini. Use normal Chrome login and browser-start with one dedicated profile.")
        if self.get("studio.model_policy", "fresh") not in ("fresh", "preserve_reference"):
            raise ConfigError("studio.model_policy must be fresh or preserve_reference")
        if self.get("studio.background_policy", "consistent") not in ("consistent", "preserve_reference"):
            raise ConfigError("studio.background_policy must be consistent or preserve_reference")
        for key in ("enabled", "reject_reference_echo", "reject_duplicate_panel"):
            if self.get(f"gemini.image_check.{key}", True) is False:
                raise ConfigError(f"gemini.image_check.{key} cannot be disabled")
        try:
            width = int(self.get("studio.panel_width", 1536))
            height = int(self.get("studio.panel_height", 2048))
            aspect = parse_aspect(str(self.get("studio.panel_aspect", "3:4")))
            ui_aspect = parse_aspect(str(self.get("gemini.aspect_ratio", "3:4")))
            if not (256 <= width < height <= 8192 and max(width, height) >= 1000):
                raise ValueError("portrait dimensions must be between 256 and 8192 pixels, longest side at least 1000")
            if aspect is None or ui_aspect is None or abs(width / height - aspect) > 0.001 or abs(aspect - ui_aspect) > 0.001:
                raise ValueError("studio dimensions, studio.panel_aspect and gemini.aspect_ratio must match")
            if not 0 <= int(self.get("gemini.slot_retries", 2)) <= 5:
                raise ValueError("gemini.slot_retries must be between 0 and 5")
            if not 1 <= int(self.get("gemini.parallel_tabs", 8)) <= 8:
                raise ValueError("gemini.parallel_tabs must be between 1 and 8")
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
            if not 0 <= float(self.get("gemini.image_check.aspect_tolerance", 0.03)) <= 0.05:
                raise ValueError("image aspect tolerance must be between 0 and 0.05")
            if not 1000 <= int(self.get("gemini.image_check.min_long_side_px", 1000)) <= 8192:
                raise ValueError("generated source images must have a minimum long side between 1000 and 8192 pixels")
        except (TypeError, ValueError, ZeroDivisionError) as exc:
            raise ConfigError(str(exc)) from exc

    def set_out_folder(self, folder: str | None) -> "Config":
        """Scope all ASIN directories to ``<output.root>/<folder>``."""
        self.out_folder = validate_out_folder(folder)
        return self

    def out_root(self) -> Path:
        p = Path(self.get("output.root", "output"))
        base = (p if p.is_absolute() else PROJECT_ROOT / p).resolve()
        return safe_child(base, self.out_folder) if self.out_folder else base

    def asin_dir(self, asin: str) -> Path:
        return safe_child(self.out_root(), validate_asin(asin))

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
