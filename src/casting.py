"""Deterministic local casting. Gemini is the only generative service."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .config import Config
from .models import ProductData

CAST_VERSION = 5

# Panels that reliably show the model for apparel. The first generated panel
# from this list becomes the identity anchor for every later panel in the
# bundle. Slots 02 and 04 are conditional (they may show the product alone), so
# they are never used as the identity anchor.
MODEL_SLOT_IDS = (
    "01_hero_white", "03_side_view", "05_lifestyle", "06_styling_lookbook",
)

# A model identity is invented locally and deterministically from the ASIN, so
# every resume or retry describes the same new person for that listing while
# different products receive different faces, complexions and builds. No
# external model, reference photo, or network call is used to derive it.
_PRESENTATION = {
    "Women": ("a", "adult woman"),
    "Men": ("a", "adult man"),
    "Girls": ("a", "girl"),
    "Boys": ("a", "boy"),
    "Kids": ("a", "child"),
    "Infants": ("an", "infant"),
    "Toddlers": ("a", "toddler"),
    "Unisex": ("an", "adult model"),
}

_SKIN_TONES = (
    "fair", "light olive", "warm beige", "golden brown",
    "deep brown", "rich dark brown",
)

_HAIR = {
    "Women": (
        "shoulder-length straight black hair", "wavy dark-brown hair tied back",
        "a short black bob", "long black hair in a low ponytail",
        "chin-length curly black hair", "a neat bun of dark hair",
        "side-swept dark-brown hair",
    ),
    "Men": (
        "short black hair", "a neat fade haircut", "wavy dark hair",
        "a close-cropped beard and short black hair", "thick side-parted black hair",
        "short curly black hair",
    ),
    "Girls": (
        "two black braids", "a short black bob with a hairband",
        "waist-length dark hair in a ponytail", "curly black hair tied with a ribbon",
        "two small pigtails",
    ),
    "Boys": (
        "short black hair", "a neat side-parted haircut", "curly dark hair",
        "a short fade haircut", "thick black hair",
    ),
    "Kids": (
        "short black hair", "two black braids", "curly dark hair",
        "a neat bob haircut", "a side-parted haircut",
    ),
    "Infants": ("soft dark hair", "a few curls of black hair", "short wispy brown hair"),
    "Toddlers": ("soft dark curls", "a short black bob", "wispy brown hair"),
    "Unisex": (
        "short textured black hair", "a neat shoulder-length cut",
        "wavy dark hair swept back", "a close-cropped cut",
    ),
}

_BUILDS = {
    "Women": ("slim", "athletic", "curvy", "petite", "tall and slender", "medium build"),
    "Men": ("slim", "athletic", "broad-shouldered", "tall and lean", "medium build", "stocky"),
    "Unisex": ("slim", "athletic", "tall and slender", "medium build"),
}

_FACES = (
    "high cheekbones", "a soft oval face", "a strong jawline", "rounded cheeks",
    "arched eyebrows and full lips", "a straight nose and defined cheekbones",
    "a gentle smile and almond-shaped eyes", "a heart-shaped face",
)


def _model_identity(product: ProductData, audience: str, age: str) -> dict[str, str]:
    """Select one stable, entirely fictional identity for this listing."""
    key = audience if audience in _PRESENTATION else "Women"
    digest = hashlib.sha256(
        f"{product.asin}|model-identity|{audience}|{age}".encode("utf-8")).digest()

    def pick(values: tuple[str, ...], offset: int) -> str:
        return values[int.from_bytes(digest[offset:offset + 4], "big") % len(values)]

    article, noun = _PRESENTATION[key]
    builds = _BUILDS.get(key, ())
    build = pick(builds, 0) if builds else ""
    skin = pick(_SKIN_TONES, 4)
    hair = pick(_HAIR.get(key, _HAIR["Women"]), 8)
    face = pick(_FACES, 12)
    lead = " ".join(part for part in (build, noun) if part)
    if build:
        article = "an" if build[0].lower() in "aeiou" else "a"
    description = f"{article} {lead} with {skin} skin, {hair} and {face}"
    return {"presentation": noun, "build": build, "skin_tone": skin,
            "hair": hair, "face": face, "description": description}


def local_casting(product: ProductData, cfg: Config | None = None,
                  extra_notes: str = "") -> dict[str, Any]:
    text = " ".join([product.title, product.category,
                     *[f"{k} {v}" for k, v in product.attributes.items()]]).lower()
    apparel = bool(re.search(
        r"\b(kurt[ai]s?|sarees?|saris?|lehengas?|shirts?|t-?shirts?|tees?|jeans|jackets?|"
        r"hoodies?|dresses|dress|salwar|palazzo|blouses?|leggings?|joggers?|"
        r"sherwanis?|nightwear|innerwear|socks?|trousers?|pants?|skirts?|shorts|clothing|apparel)\b", text))
    # "top" is ambiguous (flip top, bottle top, table top). Require an
    # apparel-specific qualifier instead of treating every "top" as clothing.
    if not apparel:
        apparel = bool(re.search(
            r"\b(women'?s|men'?s|ladies|girls?|boys?|kids?|crop|tank|halter|puff|"
            r"peplum|tube)\s+tops?\b", text))
    child = bool(re.search(r"\b(bab(?:y|ies)|infants?|toddlers?|kids?|children|child|boys?|girls?)\b", text))
    infant = bool(re.search(r"\b(bab(?:y|ies)|infants?)\b", text))
    toddler = bool(re.search(r"\btoddlers?\b", text))
    female = bool(re.search(r"\b(women(?:'s)?|woman|female|girls?|sarees?|saris?|kurti|lehenga|blouses?)\b", text))
    male = bool(re.search(r"\b(men(?:'s)?|man|male|boys?|sherwani)\b", text))
    audience = ("Infants" if infant else "Toddlers" if toddler else
                "Girls" if child and female else "Boys" if child and male else
                "Kids" if child else "Women" if female else "Men" if male else "Unisex")
    age = "Infant" if infant else "Toddler" if toddler else "Child" if child else "Adult"
    age_match = re.search(r"\b(\d{1,2})\s*(?:-|to)\s*(\d{1,2})\s*(?:years?|yrs?)\b", text)
    if child and age_match and 0 <= int(age_match[1]) <= int(age_match[2]) <= 17:
        age += f" ({age_match[1]} to {age_match[2]} years)"
    ethnic = bool(re.search(r"\b(kurt[ai]|saree|sari|lehenga|salwar|sherwani|ethnic)\b", text))
    overrides = (cfg.get("casting.overrides", {}) if cfg else {}) or {}
    override = overrides.get(product.asin, {})
    if override:
        if override.get("audience") not in {None, "Women", "Men", "Girls", "Boys", "Kids", "Infants", "Toddlers", "Unisex"}:
            raise ValueError("Invalid casting audience override")
        audience = override.get("audience", audience)
        age = override.get("age_group", age)
        apparel = bool(override.get("model_required", apparel))
    policy = cfg.get("studio.model_policy", "fresh") if cfg else "fresh"
    identity: dict[str, str] = {}
    if not apparel:
        model_card = "No people or human body parts; product-only photography."
    elif policy == "preserve_reference":
        model_card = (f"Preserve the supplied model's identity, face, hair, skin tone and body. "
                      f"Audience: {audience}; age group: {age}. Do not substitute another person.")
    else:
        identity = _model_identity(product, audience, age)
        model_card = (
            f"One newly cast commercial catalogue model for {audience}, {age}: "
            f"{identity['description']}. This is a completely new, fictional identity "
            "invented for this listing. Do not copy, resemble, morph or reuse any person "
            "visible in the source photographs; use those photographs only for product "
            "detail. The first successful panel that shows the model fixes this identity; "
            "preserve the same face, hair, skin tone, build and body proportions in every "
            "later panel. Natural appearance and age-appropriate everyday clothing and poses.")
    background = ("one neutral stone architectural interior, soft daylight and consistent camera perspective"
                  if not ethnic else "one sandstone heritage courtyard, soft daylight and consistent perspective")
    return {"product_category": "apparel" if apparel else "other", "audience": audience,
            "age_group": age, "fashion_segment": "Ethnic" if ethnic else "General",
            "model_required": apparel, "model_identity": identity, "model_card": model_card,
            "background_family": override.get("background_family", background),
            "source": "local", "cast_version": CAST_VERSION}
