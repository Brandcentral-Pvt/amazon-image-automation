"""Versioned, server-owned marketplace image presets derived from scraped facts.

Server-owned shot registry and size rules resolve each scraped product profile.
Legacy eight-panel generation remains independent. Employee requests submit only
validated shot IDs and the profile digest.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
from pathlib import Path

from .config import Config
from .catalog_rules import effective_rules, resolve_size, size_ratio, TIERS
from .models import ProductData
from .prompt_gallery import SLOT_IDS
from .utils import direct_child, read_json, validate_asin

MARKETPLACES = ("amazon", "myntra", "flipkart", "ajio")
VERSION = 2
SOURCES = {
    "amazon": "https://sellercentral.amazon.in/help/hub/reference/external/G9D4LHG7VDLCMHTY",
    "myntra": "https://documentation.fynd.com/commerce/docs/openapi/listings-management/myntra/image-guidelines-myntra",
    "flipkart": "https://documentation.fynd.com/commerce/docs/openapi/listings-management/flipkart/image-guidelines-flipkart",
    "ajio": "https://documentation.fynd.com/commerce/docs/openapi/listings-management/ajio/image-guidelines-ajio",
}
# Match specific articles before broad clothing breadcrumbs (which often also
# contain shoes and jewellery). Generic name/product type and title are useful
# when Amazon returns only a broad department.
RULES = [
    ("footwear", r"\b(shoes?|sneakers?|sandals?|slippers?|footwear|boots?|loafers?|heels?)\b"),
    ("jewellery", r"\b(jewellery|jewelry|earrings?|necklaces?|pendants?|bracelets?|bangles?|rings?|anklets?)\b"),
    ("bags", r"\b(handbags?|backpacks?|sling bags?|wallets?|luggage|tote bags?|purses?)\b"),
    ("accessories", r"\b(watches|watch|sunglasses|belts?|scarves|caps?|hats?|eyewear|ties)\b"),
    ("apparel", r"\b(clothing|apparel|kurt[ai]s?|sarees?|saris?|salwar|lehenga|shirts?|t-shirts?|tops?|trousers?|pants?|jeans|dresses|dress|skirts?|shorts|leggings?|joggers?|jackets?|hoodies?|blouses?|sherwani|nightwear|innerwear|socks?|palazzo)\b"),
    ("beauty", r"\b(beauty|cosmetics?|skincare|shampoo|perfume|lipstick|serum|hair care|cream)\b"),
    ("food", r"\b(grocery|food|tea|coffee|spices?|snacks?|beverages?|masala)\b"),
    ("electronics", r"\b(electronics|headphones?|earbuds?|chargers?|cables?|speakers?|mobile phones?|laptops?)\b"),
    ("home", r"\b(home|kitchen|furniture|cookware|bedding|towels?|curtains?|decor|appliances?)\b"),
]
LABELS = {"apparel": "Apparel", "kids_apparel": "Kids & baby apparel", "footwear": "Footwear",
          "jewellery": "Jewellery", "bags": "Bags & luggage", "accessories": "Accessories",
          "beauty": "Beauty & personal care", "food": "Food & grocery", "electronics": "Electronics",
          "home": "Home & kitchen", "general": "General product (unclassified)"}


def category_for(product: ProductData) -> str:
    attrs = " ".join(str(v) for k, v in product.attributes.items()
                     if str(k).lower().strip() in {"generic name", "product type", "item type", "department", "category"})
    # Prefer the most specific breadcrumb leaf, then actual product title/type.
    leaf = re.split(r"[>/|]", product.category or "")[-1]
    text = " ".join((product.title or "", product.category or "", attrs)).lower()
    broad = re.sub(r"[^a-z ]", " ", leaf.lower()).strip()
    parts = (" ".join((product.title or "", attrs)), leaf, product.category or "") if broad in {
        "clothing   accessories", "clothing and accessories", "clothing", "apparel", "fashion",
        "shoes   handbags", "shoes and handbags", "home   kitchen", "home and kitchen", "beauty"
    } else (leaf, " ".join((product.title or "", attrs)), product.category or "")
    for part in parts:
        for category, pattern in RULES:
            if re.search(pattern, part, re.I):
                if category == "apparel" and re.search(r"\b(kids?|baby|babies|infants?|children|boys?|girls?|toddlers?)\b", text):
                    return "kids_apparel"
                return category
    return "general"


def validate_marketplace(marketplace: str) -> str:
    if marketplace not in MARKETPLACES:
        raise ValueError("Select Amazon, Myntra, Flipkart or AJIO.")
    return marketplace


def profile_for(product: ProductData, marketplace: str, cfg: Config | None = None, tier: str | None = None) -> dict:
    market = validate_marketplace(marketplace)
    category = category_for(product)
    apparel = category in {"apparel", "kids_apparel"}
    model_required = (apparel or category in {"footwear", "jewellery", "accessories", "bags"}) and not (market == "amazon" and category == "kids_apparel")
    rules = effective_rules(cfg)
    size, size_source = resolve_size(rules, market, product.category, category)
    tier = tier or size["defaultTier"]
    if tier not in TIERS:
        raise ValueError("Invalid marketplace quality tier.")
    width, height = size[tier]
    if size.get("maxBytes") and (size.get("minBytes") or 0) > size["maxBytes"]:
        raise ValueError("Inherited JPEG minimum exceeds the selected marketplace maximum.")
    background = "plain light neutral studio background with natural soft shadow"
    slots = []
    main_id = "shot_white" if size["whiteMain"] else "shot_hero"
    for spec in rules["shots"]:
        sid = spec["id"]
        model = bool(spec["model"] and model_required)
        # Always retain the selectable catalogue, but do not recommend irrelevant shots.
        tags = {tag.strip().casefold() for tag in spec["categories"]}
        recommended = sid == main_id or category.casefold() in tags or (product.category or "").casefold().strip() in tags
        if sid in {"shot_white", "shot_hero"}:
            recommended = sid == main_id
        if not model_required and spec["model"] and sid not in {main_id, "shot_hero", "shot_side", "shot_back", "shot_lifestyle"}:
            recommended = False
        instruction = spec["instruction"]
        if sid == "shot_white":
            instruction += " Pure white (#FFFFFF) background."
        if model_required and not model:
            instruction += " Product-only composition; no person."
        if category == "kids_apparel" and market == "amazon":
            instruction += " Product-only photography without people."
        filename = (f"{product.asin}.MAIN.jpg" if market == "amazon" and sid == main_id else
                    f"{product.asin}.{sid.removeprefix('shot_').upper()}.jpg" if market == "amazon" else
                    f"{sid.removeprefix('shot_')}.jpg")
        slots.append({"id": sid, "title": spec["title"], "instruction": instruction,
                      "recommended": recommended, "model": model, "exportFile": filename,
                      "whiteBackground": sid == "shot_white"})
    # Main first; preserve registry ordering for all other shots.
    slots.sort(key=lambda s: s["id"] != main_id)
    for index, shot in enumerate(slots):
        if market == "amazon":
            shot["exportFile"] = f"{product.asin}.{'MAIN' if index == 0 else f'PT{index:02d}'}.jpg"
        elif market == "ajio":
            shot["exportFile"] = "MODEL.jpg" if index == 0 else f"MODEL{index + 1}.jpg"
    limit = size["maxImages"]
    recommended = [s for s in slots if s["recommended"]]
    if limit:
        for s in recommended[limit:]:
            s["recommended"] = False
    return {"version": VERSION, "marketplace": market, "category": category,
            "categoryLabel": LABELS[category], "style": category,
            "width": width, "height": height, "ratio": size_ratio((width, height)),
            "sizes": {key: size[key] for key in ("standard", "highQuality", "highRes")},
            "qualityTier": tier, "sizeSource": size_source, "maxImages": limit,
            "mainSlot": main_id, "whiteMain": size["whiteMain"],
            "background": background, "format": "JPEG",
            "minBytes": size["minBytes"] or 0,
            "maxBytes": size["maxBytes"] or None,
            "modelRequired": model_required, "source": SOURCES[market], "slots": slots,
            "warning": "Editable production preset; verify the current seller category template before upload."
                       + (" Category unclassified; review shot recommendations." if category == "general" else "")}


def profile_digest(profile: dict) -> str:
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def product_for(cfg: Config, asin: str) -> ProductData:
    asin = validate_asin(asin)
    path = direct_child(cfg.source_asin_dir(asin), "product.json")
    raw = read_json(path, {})
    if not isinstance(raw, dict) or raw.get("asin") != asin or raw.get("scrape_status") != "ok":
        raise ValueError(f"{asin}: scrape the product successfully before generating marketplace images.")
    return ProductData.from_dict(raw)


def scoped_market_config(base: Config, asin: str, marketplace: str, tier: str | None = None) -> Config:
    product = product_for(base, asin)
    profile = profile_for(product, marketplace, base, tier)
    cfg = Config(copy.deepcopy(base.data), base.path).set_out_folder(base.out_folder)
    cfg.seller_id = base.seller_id
    cfg._worker_bound = getattr(base, "_worker_bound", False)
    cfg.data.setdefault("studio", {}).update(panel_width=profile["width"], panel_height=profile["height"],
                                              panel_aspect=profile["ratio"], marketplace_profile=profile)
    for provider in ("gemini", "chatgpt"):
        cfg.data.setdefault(provider, {})["aspect_ratio"] = profile["ratio"]
    cfg.validate()
    return cfg


def master_profile(product: ProductData, cfg: Config) -> dict:
    """Stable creative contract; no export dimensions or channel policies in it."""
    profile = profile_for(product, "flipkart", cfg)
    rules = effective_rules(cfg)
    width, height = rules["masterSize"]
    # The registry order is independent of marketplace main-image ordering.
    by_id = {slot["id"]: slot for slot in profile["slots"]}
    slots = []
    for raw in rules["shots"]:
        shot = by_id[raw["id"]]
        # For children's white-main shots use product only; supporting shots
        # remain eligible for model-led fashion marketplaces.
        if profile["category"] == "kids_apparel" and shot["id"] == "shot_white":
            shot = {**shot, "model": False, "instruction": shot["instruction"] + " Product only; no person."}
        slots.append({key: shot[key] for key in ("id", "title", "instruction", "model", "whiteBackground")})
    return {"version": 3, "sharedMaster": True, "marketplace": "catalog",
            "category": profile["category"], "categoryLabel": profile["categoryLabel"],
            "style": profile["style"], "width": width, "height": height,
            "ratio": size_ratio((width, height)), "background": profile["background"],
            "format": "PNG", "modelRequired": profile["modelRequired"],
            "mainSlot": "shot_hero", "slots": slots}


def scoped_master_config(base: Config, asin: str) -> Config:
    profile = master_profile(product_for(base, asin), base)
    cfg = Config(copy.deepcopy(base.data), base.path).set_out_folder(base.out_folder)
    cfg.seller_id = base.seller_id
    cfg._worker_bound = getattr(base, "_worker_bound", False)
    cfg.data.setdefault("studio", {}).update(panel_width=profile["width"], panel_height=profile["height"],
                                              panel_aspect=profile["ratio"], marketplace_profile=profile)
    for provider in ("gemini", "chatgpt"):
        cfg.data.setdefault(provider, {})["aspect_ratio"] = profile["ratio"]
    cfg.validate()
    return cfg


def preview_digest(base: Config, product: ProductData, target: dict) -> str:
    from .shot_examples import digest
    master = master_profile(product, base)
    return profile_digest({"export": target, "master": master,
                           "examples": {s["id"]: digest(base, product.asin, s["id"]) for s in master["slots"]}})


def active_ids(cfg: Config) -> list[str]:
    profile = cfg.get("studio.marketplace_profile")
    return [slot["id"] for slot in profile["slots"]] if profile else list(SLOT_IDS)


def export_jpeg(path: Path, profile: dict, *, shared: bool = False, white: bool = False) -> bytes:
    """Create a new JPEG from the verified PNG master, never mutate that master."""
    from PIL import Image, ImageCms, ImageOps, ImageStat
    with Image.open(path) as image:
        target = (profile["width"], profile["height"])
        if image.size != target and not shared:
            raise ValueError("Marketplace export dimensions no longer match the verified preset.")
        image = image.convert("RGB")
        if image.size != target:
            # Fit the full product without stretching or cropping. Use a
            # sampled border colour for padding; white shots use pure white.
            w, h = image.size
            edges = [image.crop((0, 0, w, 1)), image.crop((0, h-1, w, h)),
                     image.crop((0, 0, 1, h)), image.crop((w-1, 0, w, h))]
            means = [ImageStat.Stat(edge).mean for edge in edges]
            color = (255, 255, 255) if white else tuple(round(sum(m[c] for m in means)/4) for c in range(3))
            image = ImageOps.pad(image, target, method=Image.Resampling.LANCZOS, color=color)

        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for quality in range(100, 49, -2):
            stream = io.BytesIO()
            image.save(stream, "JPEG", quality=quality, subsampling=0, dpi=(72, 72), icc_profile=icc)
            data = stream.getvalue()
            if profile["maxBytes"] and len(data) > profile["maxBytes"]:
                continue
            if len(data) < profile["minBytes"]:
                break
            return data
    raise ValueError("Cannot meet marketplace JPEG file-size range without changing the verified dimensions. Review the image before export.")


def model_ids(cfg: Config) -> list[str]:
    from .casting import MODEL_SLOT_IDS
    profile = cfg.get("studio.marketplace_profile")
    return [s["id"] for s in profile["slots"] if s.get("model")] if profile else list(MODEL_SLOT_IDS)
