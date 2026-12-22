"""Versioned, server-owned marketplace image presets derived from scraped facts.

Canonical slot IDs remain stable internal storage keys; the profile defines
which keys are exposed and what each means. No client-provided dimensions,
category, prompts or filesystem paths are accepted.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
from pathlib import Path

from .config import Config
from .models import ProductData
from .prompt_gallery import SLOT_IDS
from .utils import direct_child, read_json, validate_asin

MARKETPLACES = ("amazon", "myntra", "flipkart", "ajio")
VERSION = 1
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


def profile_for(product: ProductData, marketplace: str) -> dict:
    market = validate_marketplace(marketplace)
    category = category_for(product)
    apparel = category in {"apparel", "kids_apparel"}
    text = " ".join((product.title or "", product.category or "", " ".join(str(v) for k, v in product.attributes.items() if str(k).lower() in {"generic name", "product type"}))).lower()
    style = ("saree" if re.search(r"\b(sarees?|saris?)\b", text) else
             "ethnic set" if re.search(r"\b(salwar|lehenga|kurta set|suit set|sharara)\b", text) else
             "bottomwear" if re.search(r"\b(trousers?|jeans|pants?|joggers?|leggings?|shorts|skirts?|palazzo)\b", text) else
             "topwear" if re.search(r"\b(shirts?|tops?|blouses?|kurt[ai]s?|hoodies?|jackets?)\b", text) else "apparel") if apparel else category
    fashion = apparel or category in {"footwear", "jewellery", "bags", "accessories"}
    if market == "amazon":
        width, height = (1536, 2048) if apparel else (2000, 2000)
    elif market == "myntra":
        width, height = 1200, 1600
    elif market == "flipkart":
        width, height = (1500, 2000) if apparel else (1600, 1600)
    else:
        width, height = 1600, 2000
    ratio = "1:1" if width == height else "4:5" if market == "ajio" else "3:4"
    background = ("pure white (#FFFFFF)" if market == "amazon" else
                  "light grey studio background with a natural soft shadow" if apparel else
                  "suitable background that complements the product" if market == "flipkart" else
                  "plain light neutral studio background with natural soft shadow")
    # Internal recommendations are not claims about the marketplace's complete
    # category-specific mandatory angle list.
    slots = {}
    def add(index, title, instruction):
        slots[SLOT_IDS[index - 1]] = {"id": SLOT_IDS[index - 1], "title": title,
                                      "instruction": instruction}
    add(1, "Main / front", "Show the exact complete product from the front, centered, filling approximately 85% of the frame. Show all units included in the sale; no unrelated props.")
    add(2, "Back view", "Show the documented rear view. Never invent the unseen back; if not documented, flag for human review and use the closest supported distinct view.")
    add(3, "Side / three-quarter", "Show the documented side or three-quarter view, with true construction and fit.")
    add(8, "Detail close-up", "Show one documented close-up of the actual material, finish, texture or construction. No overlays.")
    if apparel:
        details = {"saree": ("Border & pallu", "Show the documented pallu and border pattern in a distinct detailed view; retain drape, border continuity and weave."),
                   "ethnic set": ("Set & embroidery detail", "Show the documented embroidery, neckline or dupatta and exact components included in the set."),
                   "bottomwear": ("Waistband & pocket detail", "Show the documented waist, fastening, pocket or seam; never invent pockets."),
                   "topwear": ("Neckline & sleeve detail", "Show documented neckline, placket, sleeve and stitching; retain exact button count.")}
        title, instruction = details.get(style, ("Fabric & construction", "Show a distinct verified fabric, seam, embroidery or fastening detail without inventing construction."))
        add(4, title, instruction)
        if market == "myntra":
            slots[SLOT_IDS[7]]["instruction"] = "Compose a separate original detail photograph showing the actual garment pattern or embroidery; do not enlarge or crop an earlier image."
        if market == "ajio" and style in {"topwear", "bottomwear"}:
            slots[SLOT_IDS[0]]["instruction"] += " Compose a garment-focused on-model frame with the sold item fully visible; crop the model outside the garment as appropriate."
        if market == "ajio":
            add(7, "Colour swatch", "Show a close, flat, colour-accurate fabric swatch based only on the source material; no text or graphics.")
        if market == "amazon":
            add(5, "Lifestyle", "Show authentic use in a relevant restrained setting, exact garment clearly visible.")
            add(6, "Styling view", "Show the garment in a distinct supported pose and angle; no misleading included accessories.")
    elif category == "footwear":
        add(4, "Top view", "Show the actual top, toe and fastening as documented.")
        if market == "myntra":
            add(5, "Angled view", "Show the right shoe at a distinct supported angle.")
            for slot in slots.values():
                slot["instruction"] += " Show only the right shoe; never mirror the left shoe."
            slots[SLOT_IDS[0]]["instruction"] = "Show the documented right shoe from the front with crisp true proportions; do not mirror."
        else:
            add(6, "Sole view", "Show the actual outsole only if documented; do not invent tread.")
            add(5, "Heel view", "Show the supported heel construction in a distinct view.")
    elif category in {"bags", "accessories", "jewellery"}:
        add(4, "Closure / construction", "Show a documented clasp, closure, strap, setting or construction detail; do not invent hidden parts.")
        if category == "bags":
            add(6, "Interior / compartments", "Show only documented interior and compartments; no invented pockets.")
        elif category == "accessories":
            add(6, "Included case", "Show the actual case or packaging only if included and documented; otherwise use a distinct supported product angle.")
    elif category in {"beauty", "food"}:
        add(4, "Label / packaging", "Show the actual readable packaging and genuine ingredients or information label. Never generate invented label text.")
        add(6, "Pack contents", "Show exact included units or packaging as documented. No invented contents.")
    elif category == "electronics":
        add(4, "Controls / connections", "Show documented ports, switches or controls; do not invent functions.")
        add(6, "Included accessories", "Show only included, documented accessories; otherwise use a distinct supported angle.")
    elif category == "home" and market == "amazon":
        add(5, "Product in use", "Show the exact product in a realistic relevant setting without implying extra included items.")
    if category == "general":
        slots.pop(SLOT_IDS[1], None)
    if apparel and market != "amazon":
        for slot in slots.values():
            slot["instruction"] += " Soft even lighting, neat garment, no mannequin, avoid covering important details."
    if category == "kids_apparel" and market == "amazon":
        for slot in slots.values():
            slot["instruction"] += " Product laid flat; no child or adult model."
        slots.pop(SLOT_IDS[4], None)
        slots.pop(SLOT_IDS[5], None)
    ordered = [slots[sid] for sid in SLOT_IDS if sid in slots]
    extra = 0
    for position, slot in enumerate(ordered, 1):
        if market == "amazon":
            codes = {SLOT_IDS[0]: "MAIN", SLOT_IDS[1]: "BACK", SLOT_IDS[2]: "SIDE"}
            code = codes.get(slot["id"])
            if code is None:
                extra += 1
                code = f"PT{extra:02d}"
            filename = f"{product.asin}.{code}.jpg"
        elif market == "ajio":
            if slot["title"] == "Colour swatch":
                filename = "SWATCH.jpg"
            else:
                extra += 1
                filename = ("MODEL" if extra == 1 else f"MODEL{extra}") + ".jpg"
        else:
            slug = re.sub(r"[^a-z0-9]+", "-", slot["title"].lower()).strip("-")
            filename = f"{position:02d}-{slug}.jpg"
        slot["exportFile"] = filename
    return {"version": VERSION, "marketplace": market, "category": category,
            "categoryLabel": LABELS[category] + (f" / {style}" if apparel and style != "apparel" else ""), "style": style, "width": width, "height": height, "ratio": ratio,
            "background": background, "format": "JPEG", "minBytes": 500_000 if market == "myntra" else 200_000 if market == "ajio" else 0,
            "maxBytes": 1_000_000 if market in {"myntra", "ajio"} else None,
            "modelRequired": apparel and not (market == "amazon" and category == "kids_apparel"),
            "source": SOURCES[market], "slots": ordered,
            "warning": ("Category not recognized; conservative generic slots. Confirm vertical requirements."
                        if category == "general" else
                        "This category may not be supported by this channel; verify seller eligibility."
                        if market in {"myntra", "ajio"} and not fashion else
                        "Recommended production preset; verify the current seller category template before upload.")}


def profile_digest(profile: dict) -> str:
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def product_for(cfg: Config, asin: str) -> ProductData:
    asin = validate_asin(asin)
    path = direct_child(cfg.source_asin_dir(asin), "product.json")
    raw = read_json(path, {})
    if not isinstance(raw, dict) or raw.get("asin") != asin or raw.get("scrape_status") != "ok":
        raise ValueError(f"{asin}: scrape the product successfully before generating marketplace images.")
    return ProductData.from_dict(raw)


def scoped_market_config(base: Config, asin: str, marketplace: str) -> Config:
    product = product_for(base, asin)
    profile = profile_for(product, marketplace)
    cfg = Config(copy.deepcopy(base.data), base.path).set_out_folder(base.out_folder)
    cfg.seller_id = base.seller_id
    cfg._worker_bound = getattr(base, "_worker_bound", False)
    cfg.data.setdefault("studio", {}).update(panel_width=profile["width"], panel_height=profile["height"],
                                              panel_aspect=profile["ratio"], marketplace_profile=profile)
    for provider in ("gemini", "chatgpt"):
        cfg.data.setdefault(provider, {})["aspect_ratio"] = profile["ratio"]
    cfg.validate()
    return cfg


def active_ids(cfg: Config) -> list[str]:
    profile = cfg.get("studio.marketplace_profile")
    return [slot["id"] for slot in profile["slots"]] if profile else list(SLOT_IDS)


def export_jpeg(path: Path, profile: dict) -> bytes:
    """Create a new JPEG from the verified PNG master, never mutate that master."""
    from PIL import Image, ImageCms
    with Image.open(path) as image:
        if image.size != (profile["width"], profile["height"]):
            raise ValueError("Marketplace export dimensions no longer match the verified preset.")
        image = image.convert("RGB")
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
