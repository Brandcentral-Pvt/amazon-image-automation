"""Local, constrained scene suggestions. Slot requirements always remain authoritative.

Raw gallery text is never inserted into a generation prompt: the historic library
contains identities, unrelated products and conflicting instructions. We extract
only bounded pose suggestions for optional adult-apparel lifestyle slots.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config
from .models import ProductData
from .utils import read_json, write_json

GALLERY_VERSION = 5
DEFAULT_EXCLUDED = {"SYSTEM TASK CODE"}
SLOT_IDS = ["01_hero_white", "02_back_view", "03_side_view", "04_craft_story",
            "05_lifestyle", "06_styling_lookbook", "07_feature_highlight", "08_detail_closeup"]


@dataclass(frozen=True)
class GalleryPrompt:
    category: str
    index: int
    title: str
    body: str

    @property
    def key(self) -> str:
        return f"{self.category}#{self.index}"


def load(path: Path | str, excluded: set[str] | None = None) -> list[GalleryPrompt]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    excluded = DEFAULT_EXCLUDED | (excluded or set())
    return [GalleryPrompt(category, index, str(p.get("title", "")), str(p.get("prompt", "")))
            for category, group in data.get("categories", {}).items()
            if category.upper() not in excluded
            for index, p in enumerate(group.get("prompts", []), 1) if p.get("prompt")]


def gallery_bodies(product: ProductData, casting: dict[str, Any], cfg: Config) -> dict[str, dict[str, str]]:
    if (not cfg.get("gallery.enabled", True) or not casting.get("model_required")
            or casting.get("audience") not in ("Women", "Men")):
        return {}
    path = cfg.resolve(cfg.get("gallery.path", "DOCUMENTATION/all_prompts_compilation.json"))
    if not path.is_file():
        return {}
    excluded = DEFAULT_EXCLUDED | set(cfg.get("gallery.exclude_categories", []))
    key_data = {"version": GALLERY_VERSION, "source": hashlib.sha256(path.read_bytes()).hexdigest(),
                "product": product.to_dict(), "casting": casting, "studio": cfg.get("studio", {}),
                "excluded": sorted(excluded)}
    key = hashlib.sha256(json.dumps(key_data, sort_keys=True).encode()).hexdigest()
    cache_path = cfg.asin_dir(product.asin) / "prompts" / "gallery-plan.json"
    cached = read_json(cache_path, {}) or {}
    if cached.get("key") == key:
        return cached.get("bodies", {})
    category = "WOMEN" if casting["audience"] == "Women" else "MEN"
    candidates = [p for p in load(path, excluded) if p.category == category]
    suggestions = [
        (r"\b(walk|walking|mid-step)\b", "A natural walking pose with the entire product visible."),
        (r"\b(stand|standing|upright)\b", "A relaxed standing pose with the entire product visible."),
        (r"\b(side|profile|three-quarter)\b", "A gentle three-quarter pose with the entire product visible."),
    ]
    bodies: dict[str, dict[str, str]] = {}
    used: set[str] = set()
    for slot in ("05_lifestyle", "06_styling_lookbook"):
        for item in candidates:
            if item.key in used:
                continue
            body = next((safe for pattern, safe in suggestions if re.search(pattern, item.body, re.I)), None)
            if body:
                bodies[slot] = {"body": body, "title": "Local pose suggestion", "category": category, "ref": item.key}
                used.add(item.key)
                break
    write_json(cache_path, {"key": key, "bodies": bodies})
    return bodies
