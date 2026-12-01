"""Compatibility helpers for the single supported image generator: Gemini."""
from .config import Config


def backend_name(cfg: Config) -> str:
    cfg.validate()
    return "gemini_web"


def backend_url(cfg: Config) -> str:
    cfg.validate()
    return str(cfg.get("gemini.url", "https://gemini.google.com/images"))


def get_driver(cfg: Config):
    cfg.validate()
    from .gemini_web import GeminiWeb
    return GeminiWeb


def image_check_cfg(cfg: Config) -> dict:
    return cfg.get("gemini.image_check", {}) or {}
