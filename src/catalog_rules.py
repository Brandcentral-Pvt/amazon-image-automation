"""Editable catalogue rules, with conservative bundled defaults for offline use."""
from __future__ import annotations

from copy import deepcopy
from math import gcd

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

TIERS = ("standard", "highQuality", "highRes")
MARKET_IDS = ("amazon", "myntra", "flipkart", "ajio")


class SizeRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    standard: tuple[int, int]
    highQuality: tuple[int, int]
    highRes: tuple[int, int]
    defaultTier: Literal["standard", "highQuality", "highRes"] = "highRes"
    whiteMain: bool = False
    maxImages: int | None = Field(default=None, ge=1, le=100)
    minBytes: int | None = Field(default=None, ge=0, le=20_000_000)
    maxBytes: int | None = Field(default=None, ge=0, le=20_000_000)

    @model_validator(mode="after")
    def validate_sizes(self):
        if self.maxBytes and self.minBytes is not None and self.minBytes > self.maxBytes:
            raise ValueError("Minimum JPEG bytes cannot exceed maximum JPEG bytes.")
        sizes = [getattr(self, tier) for tier in TIERS]
        w, h = sizes[0]
        for x, y in sizes:
            if not (256 <= x <= y <= 8192 and y >= 1000):
                raise ValueError("Sizes must be square or portrait, within 256–8192 px, longest side at least 1000 px.")
            if x * h != y * w:
                raise ValueError("All three sizes must have the same aspect ratio.")
        if sizes != sorted(sizes):
            raise ValueError("Quality sizes must be in ascending order.")
        return self


def _rule(s, q, h, white=False, limit=None, minimum=0, maximum=0):
    return SizeRule(standard=s, highQuality=q, highRes=h, whiteMain=white,
                    maxImages=limit, minBytes=minimum, maxBytes=maximum).model_dump(mode="json")


DEFAULT_SIZES = {
    "amazon": _rule((1600, 1920), (1800, 2160), (2000, 2400), True, 9),
    "myntra": _rule((1080, 1440), (1800, 2400), (2250, 3000), True, 8, 500_000, 1_000_000),
    "flipkart": _rule((1080, 1440), (1500, 2000), (1800, 2400), False, 8),
    "ajio": _rule((1080, 1350), (1200, 1500), (1600, 2000), minimum=200_000, maximum=1_000_000),
}


class ShotRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^shot_[a-z0-9_]{1,48}$")
    title: str = Field(min_length=1, max_length=100)
    instruction: str = Field(min_length=1, max_length=2000)
    model: bool = False
    categories: list[str] = Field(default_factory=list, max_length=100)


def _shot(key, title, instruction, model=False, categories=()):
    return dict(id="shot_" + key, title=title, instruction=instruction,
                model=model, categories=list(categories))


FASHION = ("apparel", "kids_apparel")
DEFAULT_SHOTS = [
    _shot("lifestyle", "Lifestyle", "Show the exact product in its authentic everyday context.", True, FASHION + ("home",)),
    _shot("mid", "Mid shot", "Frame the sold garment from head to hips or as appropriate, without clipping its defining features.", True, FASHION),
    _shot("back", "Back view", "Show only the documented rear construction; otherwise use the closest supported angle.", True, FASHION + ("footwear", "bags")),
    _shot("craft", "Fabric & craft detail", "Show documented fabric, seams, embroidery or finish in a focused detail photograph.", False, FASHION),
    _shot("styling", "Styling / lookbook", "Create editorial styling with a distinct pose; do not imply accessories are included.", True, FASHION),
    _shot("alternate", "Alternative look", "Use a distinct supported arrangement or styling of the same unchanged product.", True),
    _shot("full", "Full length", "Show the entire sold garment or product, including hem and silhouette.", True, FASHION),
    _shot("model_close", "Close-up on model", "Show the documented garment detail on the established model.", True),
    _shot("white", "White background", "Show the complete exact product on pure white (#FFFFFF); no unrelated props or graphics.", True),
    _shot("hero", "Hero / front view", "Show the complete exact product front-facing, centered, with all included units.", True),
    _shot("side", "45° / side view", "Show a supported three-quarter angle with accurate proportions.", True, ("footwear", "bags", "electronics")),
    _shot("alternate_hero", "Alternate hero / full length", "Show a distinct full-product hero composition.", True),
    _shot("movement", "Movement / drape / fit", "Show authentic natural movement and documented garment drape.", True),
    _shot("close", "Close-up", "Show one documented detail without inventing features.", False, ("general", "electronics", "beauty", "food", "home", "accessories", "jewellery", "footwear", "bags")),
    _shot("worn", "On model / worn", "Show the exact item worn naturally and accurately.", True),
    _shot("flat", "Flat lay", "Arrange the complete exact product flat; no unrelated props."),
    _shot("top", "Top view", "Show documented construction from above.", False, ("footwear",)),
    _shot("sole", "Bottom / sole view", "Show documented underside or outsole; never invent tread.", False, ("footwear",)),
    _shot("left", "Left side view", "Show the actual documented left side; never mirror."),
    _shot("right", "Right side view", "Show the actual documented right side; never mirror."),
    _shot("inside", "Open / inside view", "Show documented interior, compartments or lining only.", False, ("bags",)),
    _shot("in_use", "In use", "Demonstrate documented normal use without inventing performance.", False, ("home",)),
    _shot("scale", "Size / scale reference", "Show relative scale using verified dimensions only; no invented measurements."),
    _shot("swatch", "Texture / swatch", "Show a colour-accurate documented material texture."),
    _shot("ports", "Ports & buttons", "Show documented connectors and buttons only.", False, ("electronics",)),
    _shot("screen", "Screen on", "Show only a documented active screen or interface."),
    _shot("controls", "Controls / control panel", "Show actual documented control layout."),
    _shot("contents", "In the box / contents", "Show exact documented included units and accessories.", False, ("electronics", "beauty", "food")),
    _shot("label", "Label / back of pack", "Show genuine documented packaging label without generating invented text.", False, ("beauty", "food")),
    _shot("installed", "Installed / fitted", "Show documented installed configuration without inventing compatibility."),
]


class CatalogRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    masterSize: tuple[int, int] = (2250, 3000)
    sizes: dict[str, SizeRule] = Field(default_factory=dict)
    categorySizes: dict[str, dict[str, SizeRule]] = Field(default_factory=dict)
    shots: list[ShotRule] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_rules(self):
        w, h = self.masterSize
        if not 1000 <= w <= h <= 8192:
            raise ValueError("Master dimensions must be square or portrait, 1000–8192 px.")
        for entries in [self.sizes, *self.categorySizes.values()]:
            if set(entries) - set(MARKET_IDS):
                raise ValueError("Unknown marketplace in catalogue rules.")
        if self.shots is not None:
            ids = [s.id for s in self.shots]
            if len(ids) != len(set(ids)):
                raise ValueError("Shot IDs must be unique.")
            if not {"shot_white", "shot_hero"} <= set(ids):
                raise ValueError("Shot library must include white background and hero shots.")
        return self


def effective_rules(cfg=None):
    raw = cfg.get("catalog.rules", {}) if cfg else {}
    saved = CatalogRules.model_validate(raw or {}).model_dump(mode="json")
    return {"masterSize": saved["masterSize"], "sizes": {market: {**DEFAULT_SIZES[market], **{k: v for k, v in saved["sizes"].get(market, {}).items() if k not in {"minBytes", "maxBytes"} or v is not None}} for market in MARKET_IDS},
            "categorySizes": saved["categorySizes"],
            "shots": saved["shots"] if saved["shots"] is not None else deepcopy(DEFAULT_SHOTS)}


def resolve_size(rules, marketplace, scraped_category, category):
    override = rules["categorySizes"]
    # Exact scraped category wins over a broader derived family.
    matches = {k.casefold().strip(): v for k, v in override.items()}
    for key in (scraped_category, category):
        row = matches.get((key or "").casefold().strip(), {})
        if marketplace in row:
            return {**rules["sizes"][marketplace], **{k: v for k, v in row[marketplace].items() if k not in {"minBytes", "maxBytes"} or v is not None}}, "category override"
    return rules["sizes"][marketplace], "marketplace default"


def size_ratio(size):
    w, h = size
    divisor = gcd(w, h)
    return f"{w // divisor}:{h // divisor}"
