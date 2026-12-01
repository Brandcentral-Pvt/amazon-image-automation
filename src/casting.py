"""Deterministic local casting. Gemini is the only generative service."""
from __future__ import annotations

import re
from typing import Any

from .config import Config
from .models import ProductData

CAST_VERSION = 4


def local_casting(product: ProductData, cfg: Config | None = None,
                  extra_notes: str = "") -> dict[str, Any]:
    text = " ".join([product.title, product.category,
                     *[f"{k} {v}" for k, v in product.attributes.items()]]).lower()
    apparel = bool(re.search(
        r"\b(kurt[ai]s?|sarees?|saris?|lehengas?|shirts?|t-?shirts?|jeans|jackets?|"
        r"hoodies?|dresses|dress|salwar|palazzo|tops?|blouses?|leggings?|joggers?|"
        r"sherwanis?|nightwear|innerwear|socks?|trousers?|pants?|skirts?|shorts|clothing|apparel)\b", text))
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
    if not apparel:
        model_card = "No people or human body parts; product-only photography."
    elif policy == "preserve_reference":
        model_card = (f"Preserve the supplied model's identity, face, hair, skin tone and body. "
                      f"Audience: {audience}; age group: {age}. Do not substitute another person.")
    else:
        model_card = (f"One newly cast commercial catalogue model for {audience}, {age}. "
                      "Natural appearance and age-appropriate everyday clothing and poses. "
                      "The first successful panel establishes the model; preserve that identity in all later panels. "
                      "Use the source photographs for product details, without copying their person's identity.")
    background = ("one neutral stone architectural interior, soft daylight and consistent camera perspective"
                  if not ethnic else "one sandstone heritage courtyard, soft daylight and consistent perspective")
    return {"product_category": "apparel" if apparel else "other", "audience": audience,
            "age_group": age, "fashion_segment": "Ethnic" if ethnic else "General",
            "model_required": apparel, "model_card": model_card,
            "background_family": override.get("background_family", background),
            "source": "local", "cast_version": CAST_VERSION}
