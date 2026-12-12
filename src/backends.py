"""Generation-provider selection and shared output checks."""
from __future__ import annotations

from .config import Config


def provider_name(cfg: Config) -> str:
    """Return the configured website provider (Gemini or ChatGPT)."""
    return str(cfg.get("generation.provider", "gemini")).strip().lower()


def backend_name(cfg: Config) -> str:
    name = provider_name(cfg)
    return "chatgpt_web" if name == "chatgpt" else "gemini_web"


def backend_url(cfg: Config) -> str:
    name = provider_name(cfg)
    key = "chatgpt.url" if name == "chatgpt" else "gemini.url"
    default = "https://chatgpt.com/" if name == "chatgpt" else "https://gemini.google.com/images"
    return str(cfg.get(key) or default)


def get_driver(cfg: Config):
    name = provider_name(cfg)
    if name == "chatgpt":
        from .chatgpt_web import ChatGPTWeb
        return ChatGPTWeb
    from .gemini_web import GeminiWeb
    return GeminiWeb


def image_check_cfg(cfg: Config) -> dict:
    provider = str(cfg.get("generation.provider", "gemini")).strip().lower()
    primary = cfg.get(f"{provider}.image_check", {}) or {}
    # Keep the established safety thresholds as defaults for ChatGPT until
    # provider-specific thresholds are explicitly configured.
    fallback = cfg.get("gemini.image_check", {}) or {}
    return {**fallback, **primary}
