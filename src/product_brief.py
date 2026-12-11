"""Product-derived prompt planning.

Every statement in this module is parsed locally from the scraped listing
(title, category, attributes, bullets, and A+ text). Other sellable variants
are deliberately excluded because they are not the item in the current gallery.
No external model, prompt library, or network call is involved. Slot bodies are
composed from the derived brief so each panel describes the actual product
instead of a generic template.

The brief is deliberately conservative: it records only terms that can be tied
back to listing text and asks the generator to omit anything the listing does
not support. It is a prompt-planning aid, not a product-fidelity guarantee.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

BRIEF_VERSION = 1

# ---------------------------------------------------------------- lexicons
# Longest phrases must win, so "water bottle" is preferred over "bottle" and
# "stainless steel" over "steel". The matcher masks earlier matches.
_PRODUCT_TYPES = (
    # apparel
    "co-ord set", "co ord set", "t-shirt", "nightgown", "nightwear", "innerwear",
    "sweatshirt", "sharara", "churidar", "palazzo", "leggings", "joggers",
    "trousers", "sherwani", "waistcoat", "cardigan", "dungaree", "jumpsuit",
    "saree", "sari", "lehenga", "salwar", "kurti", "kurta", "blouse", "shirt",
    "dress", "gown", "hoodie", "jacket", "blazer", "coat", "jeans", "chinos",
    "shorts", "skirt", "tunic", "top", "tee", "dupatta", "stole", "scarf",
    "shawl", "romper", "onesie", "frock", "pyjama", "pajama", "briefs",
    "trunks", "socks", "clothing", "apparel", "vest", "sportswear",
    # drinkware / kitchen
    "water bottle", "bottle", "flask", "tumbler", "sipper", "coffee mug",
    "electric kettle", "pressure cooker", "frying pan", "cookware", "tawa",
    "mixer grinder", "air fryer", "water purifier", "air purifier",
    "vacuum cleaner", "washing machine", "refrigerator", "microwave",
    "kettle", "mug", "cup", "cooker", "pan", "knife", "chopper", "blender",
    "grinder", "juicer", "toaster", "oven", "iron", "steamer", "purifier",
    "fan", "cooler", "heater", "lamp", "table lamp", "bulb", "geyser",
    "water filter", "inverter", "battery", "solar panel",
    # home / furniture
    "storage box", "organizer", "bookshelf", "bedsheet", "blanket", "cushion",
    "curtain", "carpet", "mattress", "pillow", "towel", "chair", "table",
    "desk", "sofa", "bed", "rug", "mat", "hanger", "planter", "pot",
    # bags / accessories
    "backpack", "handbag", "luggage", "trolley", "wallet", "umbrella",
    "sunglasses", "smartwatch", "watch", "helmet", "sneakers", "sandals",
    "slippers", "boots", "shoes", "belt", "cap", "hat", "bag",
    # electronics
    "power bank", "headphones", "earphones", "earbuds", "soundbar", "speaker",
    "laptop stand", "printer", "router", "camera", "tripod", "drone", "mouse",
    "keyboard", "monitor", "charger", "cable", "adapter",
    # personal care / misc
    "hair dryer", "straightener", "shaver", "trimmer", "toothbrush", "perfume",
    "skincare", "cosmetics", "jewellery", "necklace", "earrings", "bracelet",
    "ring", "soap", "detergent", "cleaner", "mop", "brush", "tool", "drill",
    "screwdriver", "hammer", "wrench", "tape", "glue", "paint", "notebook",
    "stationery", "calculator", "puzzle", "board game", "doll", "toy",
    # generic fallbacks
    "cleaner",
)

_COLORS = (
    "grey melange", "gray melange", "off white", "off-white", "navy blue",
    "sky blue", "royal blue", "baby pink", "hot pink", "dark green",
    "olive green", "bottle green", "rose gold", "wine", "maroon", "burgundy",
    "matte charcoal", "matte black", "matte white", "matte blue",
    "charcoal", "beige", "cream", "ivory", "khaki", "mustard", "teal",
    "turquoise", "lavender", "lilac", "peach", "coral", "mint", "sage",
    "copper", "bronze", "golden", "silver", "transparent", "clear",
    "multicolour", "multicolor", "multi-colour", "multi-color", "black",
    "white", "blue", "red", "green", "yellow", "orange", "pink", "purple",
    "brown", "tan", "grey", "gray", "gold",
)

_MATERIALS = (
    "food-grade stainless steel", "food grade stainless steel",
    "borosilicate glass", "tempered glass", "stainless steel", "cotton blend",
    "merino wool", "faux leather", "genuine leather", "cast iron",
    "mango wood", "microfiber", "microfibre", "polyester", "elastane",
    "spandex", "viscose", "cashmere", "corduroy", "khadi", "mesh", "knit",
    "porcelain", "aluminium",
    "aluminum", "silicone", "cardboard", "cotton", "linen", "silk", "satin",
    "georgette", "chiffon", "crepe", "rayon", "modal", "wool", "denim",
    "nylon", "acrylic", "leather", "suede", "velvet", "terry", "bamboo",
    "jute", "canvas", "ceramic", "copper", "brass", "steel", "iron",
    "plastic", "rubber", "wood", "teak", "sheesham", "glass", "abs",
)

_PATTERNS = (
    "block print", "block-print", "tie-dye", "tie dye", "polka dot",
    "animal print", "floral print", "self-design", "self design", "mirror work",
    "thread work", "zardozi", "sequinned", "sequin", "embroidered",
    "embroidery", "bandhani", "paisley", "jacquard", "brocade", "crochet",
    "geometric", "abstract", "striped", "stripes", "checked", "plaid",
    "pleated", "quilted", "textured", "ribbed", "floral", "printed", "woven",
    "lace", "zari", "ikat", "motif", "graphic", "solid", "plain", "print",
    "check",
)

_DETAIL_PATTERNS: dict[str, tuple[str, ...]] = {
    "neckline": (
        "round neck", "v-neck", "v neck", "crew neck", "boat neck",
        "mandarin collar", "polo collar", "square neck", "halter neck",
        "keyhole neck", "sweetheart neck", "collared neck", "hooded",
        "collared",
    ),
    "sleeves": (
        "three-quarter sleeve", "3/4 sleeve", "drop shoulder", "cold shoulder",
        "half sleeve", "short sleeve", "full sleeve", "long sleeve",
        "puff sleeve", "bell sleeve", "cap sleeve", "raglan sleeve",
        "flared sleeve", "sleeveless",
    ),
    "length": (
        "floor length", "ankle length", "knee length", "full length",
        "short length", "long length", "cropped", "crop", "maxi", "midi",
    ),
    "fit": (
        "regular fit", "slim fit", "relaxed fit", "straight fit", "skinny fit",
        "wide leg", "high rise", "mid rise", "low rise", "plus size",
        "oversized", "bodycon", "a-line", "bootcut", "stretchable",
        "non-stretch", "relaxed", "loose",
    ),
    "closure": (
        "button-down", "button down", "elastic waist", "pull-on", "slip-on",
        "drawstring", "zipper", "button", "zip", "velcro", "buckle",
        "lace-up", "tie-up",
    ),
    "pockets": ("pockets", "pocket"),
    "lining": ("fully lined", "lined", "lining"),
}

_CARE_TERMS = (
    "machine wash", "hand wash", "do not bleach", "tumble dry", "dry clean",
    "iron on reverse", "do not iron", "do not wring", "wash cold",
    "gentle wash", "dishwasher safe",
)

_MEASURE_KEY = re.compile(
    r"(size|fit|measurement|dimension|length|width|height|weight|capacity|"
    r"volume|chest|waist|inseam|diameter|thickness|depth)",
    re.I,
)

# Amazon "Product/Item Dimensions" describe the shipping package for most
# categories and must not become a visual measurement claim.
_PACKAGE_DIM = re.compile(
    r"^(product|item|package|parcel|shipping)\s+(dimensions?|height|length|width)\b",
    re.I,
)

_BAD_VALUES = {"", "-", "--", "na", "n/a", "none", "null", "not applicable",
               "see description", "see product description", "as shown"}

# Listing metadata that is not useful as a visual feature label. Measurements
# are still available separately for the size/guide panel.
_NON_FEATURE_ATTR = re.compile(
    r"^(asin|item model|model number|part number|best sellers rank|date first|"
    r"manufacturer|packer|importer|item part|net quantity|generic name|"
    r"country of origin|department|product dimensions|item dimensions|"
    r"item height|item length|item width|item weight|included components|"
    r"number of items|customer reviews|ratings|reviews)\b",
    re.I,
)


def _clean(value: Any) -> str:
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]", "", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" \t\r\n-•")
    return re.sub(r":\s*:", ":", text).strip(" :")


def _listing_text(product: Any) -> str:
    # Variants are other sellable colours/options, not the item shown in the
    # current gallery. Keep them out of visible-product extraction.
    parts: list[str] = [product.title, product.category, product.brand, product.aplus_text]
    parts.extend(product.bullets or [])
    for key, value in (product.attributes or {}).items():
        parts.extend((str(key), str(value)))
    return " ".join(part for part in parts if part).lower()


def _terms(text: str, lexicon: Iterable[str], limit: int = 8) -> list[str]:
    """Return non-overlapping lexicon hits in order of first appearance."""
    remaining = text
    hits: list[tuple[int, str]] = []
    for term in sorted({item.lower() for item in lexicon}, key=len, reverse=True):
        pattern = re.compile(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", re.I)
        match = pattern.search(remaining)
        if not match:
            continue
        hits.append((match.start(), term))
        # Keep string length identical so later positions stay valid.
        remaining = pattern.sub(lambda m: " " * (m.end() - m.start()), remaining)
    hits.sort(key=lambda item: item[0])
    return [term for _, term in hits[:limit]]


def _dedupe_nested(terms: list[str]) -> list[str]:
    """Drop shorter terms already covered by a longer one (blue -> navy blue)."""
    ordered = sorted(terms, key=len, reverse=True)
    kept: list[str] = []
    for term in ordered:
        if any(term in existing for existing in kept):
            continue
        kept.append(term)
    # Restore first-appearance order for the terms that survived.
    return [term for term in terms if term in kept]


def _product_type(product: Any, text: str) -> str:
    # Prefer the product title over breadcrumbs or incidental bullet wording.
    title_found = _terms(_clean(product.title).lower(), _PRODUCT_TYPES, limit=8)
    if title_found:
        return max(title_found, key=len)
    found = _terms(text, _PRODUCT_TYPES, limit=8)
    if found:
        return max(found, key=len)
    category = _clean(product.category)
    if category:
        tail = re.split(r"[>|/]", category)[-1].strip()
        if tail:
            return tail.lower().rstrip("s")
    return "product"


def _facts(product: Any) -> list[dict[str, str]]:
    facts: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in (product.bullets or [])[:8]:
        text = _clean(raw)
        key = text.lower()
        if len(text) < 12 or key in seen:
            continue
        seen.add(key)
        facts.append({"text": text, "source": "bullet"})
    for key, value in (product.attributes or {}).items():
        label, val = _clean(key), _clean(value)
        if (not label or val.lower() in _BAD_VALUES or len(val) > 120
                or _NON_FEATURE_ATTR.match(label)):
            continue
        text = f"{label}: {val}"
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        facts.append({"text": text, "source": "attribute"})
    return facts


_FEATURE_HINTS = (
    "material", "fabric", "cotton", "silk", "linen", "steel", "glass",
    "plastic", "leather", "capacity", "litre", "liter", "ml", "insulat",
    "leak", "lid", "cap", "zip", "button", "closure", "pocket", "sleeve",
    "neck", "fit", "size", "weight", "dimension", "wash", "care", "bpa",
    "dishwasher", "wireless", "battery", "rechargeable", "waterproof",
    "adjustable", "foldable", "portable", "warranty", "includes", "pack",
    "finish", "texture", "print", "embroider",
)


def _similar(first: str, second: str) -> bool:
    a, b = first.lower(), second.lower()
    return a in b or b in a


def _feature_facts(facts: list[dict[str, str]], limit: int = 4) -> list[str]:
    scored: list[tuple[int, int, dict[str, str]]] = []
    for index, fact in enumerate(facts):
        text = fact["text"].lower()
        score = sum(1 for hint in _FEATURE_HINTS if hint in text)
        if fact["source"] == "bullet":
            score += 1
        scored.append((score, -index, fact))
    scored.sort(reverse=True)
    chosen: list[str] = []
    for _, _, fact in scored:
        if any(_similar(fact["text"], existing) for existing in chosen):
            continue
        chosen.append(fact["text"])
        if len(chosen) >= limit:
            break
    return chosen


def _measurements(product: Any, kind: str) -> list[dict[str, str]]:
    # Amazon "Product Dimensions" on apparel listings are usually package
    # dimensions, so they must not become a size guide. Hard-goods dimensions
    # are useful because the listing has no garment size chart.
    apparel_keys = re.compile(r"(size|fit|measurement|length|chest|waist|inseam|"
                              r"shoulder|bust|hip|sleeve)", re.I)
    matcher = apparel_keys if kind == "apparel" else _MEASURE_KEY
    result: list[dict[str, str]] = []
    for key, value in (product.attributes or {}).items():
        label, val = _clean(key), _clean(value)
        if not matcher.search(label) or val.lower() in _BAD_VALUES:
            continue
        if _PACKAGE_DIM.match(label):
            continue
        result.append({"label": label, "value": val})
        if len(result) >= 6:
            break
    return result


def _care(product: Any, text: str) -> list[str]:
    care = _terms(text, _CARE_TERMS, limit=6)
    for key, value in (product.attributes or {}).items():
        label, val = _clean(key), _clean(value)
        if re.search(r"(care|wash|clean)", label, re.I) and val:
            item = f"{label}: {val}"
            if not any(item.lower() in existing.lower() or existing.lower() in item.lower()
                       for existing in care):
                care.append(item)
    return care[:6]


def _details(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, patterns in _DETAIL_PATTERNS.items():
        found = _terms(text, patterns, limit=1)
        if found:
            result[name] = found[0]
    return result


def _contexts(kind: str, product_type: str, text: str) -> list[str]:
    if kind == "apparel":
        if re.search(r"\b(ethnic|kurti|kurta|saree|sari|lehenga|salwar|sherwani)\b", text):
            return ["a festive family occasion", "a daytime celebration", "an elegant evening setting"]
        if re.search(r"\b(kids?|child|children|boys?|girls?|baby|infant|toddler)\b", text):
            return ["a bright playroom", "a sunny garden", "a family outing"]
        if re.search(r"\b(shirt|trousers|blazer|waistcoat|formal)\b", product_type):
            return ["a modern office", "a city commute", "a smart-casual weekend setting"]
        if re.search(r"\b(dress|gown|romper|jumpsuit)\b", product_type):
            return ["a garden party", "a daytime celebration", "an evening event"]
        if re.search(r"\b(leggings?|joggers?|shorts|sportswear|activewear)\b", product_type):
            return ["an outdoor park", "a bright gym studio", "a casual weekend setting"]
        return ["a relaxed everyday indoor setting", "a bright outdoor setting", "a casual city setting"]

    rules = (
        (r"bottle|flask|tumbler|sipper",
         ["a bright gym setting with a bag nearby", "a tidy office desk", "a travel-ready interior"]),
        (r"kettle|mug|cup|coffee", ["a clean kitchen counter", "a breakfast table"]),
        (r"cookware|pan|cooker|tawa|knife|chopper|blender|grinder|juicer|toaster|oven|air fryer",
         ["a clean modern kitchen counter"]),
        (r"backpack|bag|luggage|trolley", ["a commuter setting", "a travel-ready interior"]),
        (r"headphone|earbud|speaker|soundbar|power bank|charger|mouse|keyboard|camera|tripod",
         ["a tidy desk", "a travel-ready workspace"]),
        (r"lamp|bulb|fan|cooler|heater|purifier", ["a calm modern living room", "a tidy bedroom"]),
        (r"towel|bedsheet|blanket|pillow|cushion|curtain|rug|carpet",
         ["a bright bedroom", "a calm living room"]),
        (r"cleaner|detergent|mop|brush|soap", ["a clean utility area", "a bright home interior"]),
        (r"toy|puzzle|game|doll", ["a bright playroom"]),
        (r"shoes|sneaker|sandal|slipper|boot|helmet", ["an entryway", "an outdoor urban setting"]),
        (r"watch|jewellery|necklace|earring|ring|bracelet|sunglasses|belt|wallet",
         ["a clean dressing table", "a neutral studio surface"]),
        (r"tool|drill|screwdriver|hammer|wrench", ["a tidy workshop bench"]),
        (r"garden|planter|pot|seeds|fertilizer", ["a sunny balcony", "a garden corner"]),
        (r"pet|leash|collar|bowl|aquarium", ["a clean home interior"]),
    )
    for pattern, contexts in rules:
        if re.search(pattern, product_type):
            return contexts
    return ["a clean neutral interior", "a bright everyday setting"]


def _subject(product_type: str, colors: list[str], materials: list[str],
             patterns: list[str], measurements: list[dict[str, str]]) -> str:
    bits: list[str] = []
    if colors:
        bits.append(colors[0])
    for item in measurements:
        if re.search(r"(capacity|volume)", item["label"], re.I):
            bits.append(item["value"])
            break
    if materials:
        bits.append(materials[0])
    elif patterns:
        bits.append(patterns[0])
    bits.append(product_type)
    return " ".join(dict.fromkeys(bit for bit in bits if bit))


def _detail_line(brief: dict[str, Any]) -> str:
    """Visual descriptors only; numeric package data stays out of the image."""
    bits: list[str] = []
    if brief["colors"]:
        bits.append("colour " + ", ".join(brief["colors"][:3]))
    if brief["materials"]:
        bits.append("material " + ", ".join(brief["materials"][:3]))
    if brief["patterns"]:
        bits.append("pattern/finish " + ", ".join(brief["patterns"][:2]))
    for name, value in brief["details"].items():
        bits.append(f"{name} visible" if name == value else f"{name} {value}")
    return "; ".join(bits)


def _avoid(brief: dict[str, Any]) -> list[str]:
    avoid: list[str] = []
    if brief["colors"]:
        avoid.append("unlisted colours beyond " + ", ".join(brief["colors"][:3]))
    if brief["materials"]:
        avoid.append("unsupported materials beyond " + ", ".join(brief["materials"][:3]))
    if not brief["measurements"]:
        avoid.append("invented numeric measurements")
    if not brief["care"]:
        avoid.append("invented care or washing instructions")
    if brief["kind"] == "apparel":
        avoid.append("an unseen back, seam, closure or lining")
    else:
        avoid.append("hidden features, openings or mechanisms not visible in the references")
    avoid.append("added logos, badges, borders, watermarks or graphics beyond the slot contract")
    return avoid


def product_brief(product: Any, casting: dict[str, Any], cfg: Any = None) -> dict[str, Any]:
    """Build a deterministic, listing-backed brief for all eight panels."""
    text = _listing_text(product)
    kind = "apparel" if casting.get("model_required") else "hard_goods"
    product_type = _product_type(product, text)
    colors = _dedupe_nested(_terms(text, _COLORS, limit=5))
    materials = _dedupe_nested(_terms(text, _MATERIALS, limit=5))
    patterns = _dedupe_nested(_terms(text, _PATTERNS, limit=5))
    # Neckline/sleeve/pocket language is meaningful for garments, not for a
    # bottle whose listing happens to mention a "flip top" or "bottle pocket".
    details = _details(text) if kind == "apparel" else {}
    measurements = _measurements(product, kind)
    care = _care(product, text)
    contexts = _contexts(kind, product_type, text)
    facts = _facts(product)
    subject = _subject(product_type, colors, materials, patterns, measurements)
    brief: dict[str, Any] = {
        "version": BRIEF_VERSION,
        "kind": kind,
        "product_type": product_type,
        "subject": subject,
        "colors": colors,
        "materials": materials,
        "patterns": patterns,
        "details": details,
        "measurements": measurements,
        "care": care,
        "contexts": contexts,
        "verified_facts": [fact["text"] for fact in facts[:10]],
        "usp_facts": _feature_facts(facts, limit=4),
        "detail_line": _detail_line({"colors": colors, "materials": materials,
                                     "patterns": patterns, "details": details}),
    }
    brief["avoid"] = _avoid(brief)
    return brief


def prompt_brief(brief: dict[str, Any]) -> dict[str, Any]:
    """Compact brief embedded in each prompt for traceability."""
    keys = ("kind", "subject", "product_type", "colors", "materials", "patterns",
            "details", "measurements", "care", "contexts", "verified_facts", "avoid")
    return {key: brief.get(key) for key in keys}


def _guard(brief: dict[str, Any]) -> str:
    return "Never invent: " + "; ".join(brief["avoid"]) + "."


def slot_requirements(slot_id: str, brief: dict[str, Any], casting: dict[str, Any]) -> str:
    """Compose one slot body from the product brief instead of a static library."""
    subject = brief["subject"]
    detail = brief["detail_line"] or "the exact shape, colour, texture, proportions and visible construction in the supplied photographs"
    contexts = brief["contexts"]
    guard = _guard(brief)

    if brief["kind"] == "apparel":
        audience = (f"{casting.get('age_group', 'adult')} model "
                    f"({casting.get('audience', 'unisex')})").lower()
        if slot_id == "01_hero_white":
            return (
                f"Render {subject} as the main catalogue image on a pure white background "
                f"(#FFFFFF, RGB 255,255,255). Show the entire garment on the established "
                f"{audience}, front-facing in a natural commercial pose. Keep every edge and "
                f"visible limb inside the frame. Preserve listing-confirmed details: {detail}. "
                f"No props, no added text or graphics and no decorative border. {guard}"
            )
        if slot_id == "02_back_view":
            return (
                f"Show the rear of {subject} only when the supplied photographs document it. "
                f"If the back is undocumented, use the nearest supported angle instead. "
                f"When visible, preserve the real back neckline, yoke, seams, closure and hem. "
                f"{guard}"
            )
        if slot_id == "03_side_view":
            return (
                f"Show one supported side or three-quarter view of {subject}. Keep the whole "
                f"garment visible and preserve its real silhouette, drape, proportions, sleeve "
                f"shape and length. Use the established model and background direction. {guard}"
            )
        if slot_id == "04_craft_story":
            return (
                f"Show the complete {subject} in a clean commercial setting that reveals the "
                f"visible materials and finish ({detail}). Keep the same model if one is shown. "
                f"No macro crop, collage, workshop, loom or manufacturing process. {guard}"
            )
        if slot_id == "05_lifestyle":
            return (
                f"Place the same model wearing the unchanged {subject} in {contexts[0]}. "
                f"Use an age-appropriate, natural pose and keep the entire garment clear. "
                f"Preserve the established face, hair, body proportions, styling and lighting. "
                f"Background objects must not obscure the product or imply included items. {guard}"
            )
        if slot_id == "06_styling_lookbook":
            complementary = ("restrained age-appropriate footwear and one simple accessory that "
                             "are clearly separate from the sold garment")
            if "ethnic" in " ".join(brief["patterns"]).lower() or brief["product_type"] in {
                    "kurti", "kurta", "saree", "sari", "lehenga", "salwar", "sherwani"}:
                complementary = ("restrained ethnic accessories such as a simple dupatta drape, "
                                 "flats and minimal jewellery that are clearly separate from the sold garment")
            return (
                f"Create one editorial styling scenario for {subject} in {contexts[-1]}. Use the "
                f"same model and exact garment with a distinct natural pose. Add only "
                f"{complementary}; they must not cover product details or appear included. {guard}"
            )
    else:
        label = f"the product ({subject})"
        if slot_id == "01_hero_white":
            return (
                f"Render {label} as the main catalogue image on a pure white background "
                f"(#FFFFFF, RGB 255,255,255). Show the complete product from its documented "
                f"front or primary angle, centred with a small even margin. Preserve "
                f"listing-confirmed details: {detail}. Product only, no people, props, text "
                f"or graphics; retain genuine labels. {guard}"
            )
        if slot_id == "02_back_view":
            return (
                f"Show the rear or opposite side of {label} only when the supplied photographs "
                f"document it. If it is undocumented, use the closest supported angle instead. "
                f"When visible, preserve the real rear contour, base, seams, openings and any "
                f"visible fixings. {guard}"
            )
        if slot_id == "03_side_view":
            return (
                f"Show one supported side or three-quarter view of {label}. Keep the full "
                f"product visible and preserve its real depth, profile, proportions, silhouette "
                f"and visible construction. Do not infer an unseen side. {guard}"
            )
        if slot_id == "04_craft_story":
            return (
                f"Show the complete product ({subject}) in a clean commercial setting that highlights its "
                f"visible materials, texture and finish ({detail}). No people, macro crops, "
                f"manufacturing claims or invented workshop processes. {guard}"
            )
        if slot_id == "05_lifestyle":
            return (
                f"Place the unchanged product ({subject}) in {contexts[0]}. Show its real scale and use "
                f"without people, hands or body parts. Keep the whole product clearly visible. "
                f"Props must not obscure it or imply included accessories. {guard}"
            )
        if slot_id == "06_styling_lookbook":
            return (
                f"Create one restrained editorial arrangement for {label} in {contexts[-1]}. "
                f"Use a distinct supported camera angle and simple complementary props that "
                f"communicate scale and use but are clearly not included. The exact product "
                f"remains the clear focus. {guard}"
            )

    if slot_id == "07_usp_infographic":
        facts = brief["usp_facts"]
        if facts:
            fact_block = "\n".join(f"- {fact}" for fact in facts)
            return (
                f"On a clean white layout, show the unchanged product ({subject}) with concise, "
                f"readable feature labels taken only from these listing facts:\n{fact_block}\n"
                f"Use only facts that are clearly supported, and use at most four labels. Add no "
                f"other claim about material, performance, safety, certification or quality. {guard}"
            )
        return (
            f"On a clean white layout, show the unchanged product ({subject}) from a clear "
            f"supported angle. The listing provides no verified feature statements, so use at "
            f"most one factual label naming the product and add no other claim about material, "
            f"performance, safety, certification or quality. {guard}"
        )

    # 08_product_guide: only product-relevant guide data, never package
    # dimensions or a raw weight alone.
    guide_key = re.compile(r"(capacity|volume|size|chest|waist|length|diameter|"
                           r"thickness|fit)", re.I)
    options: list[str] = []
    seen_values: list[str] = []
    for item in brief["measurements"][:4]:
        if not guide_key.search(item["label"]):
            continue
        value = item["value"].lower()
        if any(value in seen or seen in value for seen in seen_values):
            continue
        seen_values.append(value)
        options.append(f"{item['label']}: {item['value']}")
    if brief["details"].get("fit"):
        fit = brief["details"]["fit"]
        if not any(fit.lower() in seen or seen in fit.lower() for seen in seen_values):
            options.append("fit: " + fit)
    if brief["care"]:
        options.append("care: " + "; ".join(brief["care"][:3]))
    if options:
        return (
            f"Choose exactly one guide for {subject} from this listing data: "
            f"{'; '.join(options)}. If none is usable, show one clear close-up of a visible "
            f"product detail with a short factual label. Use a clean white layout with "
            f"readable typography. Do not invent numeric measurements, placeholder measurement "
            f"tables, fit claims or washing symbols. {guard}"
        )
    return (
        f"The listing provides no size, fit, measurement or care data for {subject}. Show "
        f"one clear close-up of a visible product detail with a short factual label. Use a "
        f"clean white layout with readable typography. Do not invent numeric measurements, "
        f"placeholder measurement tables, fit claims or washing symbols. {guard}"
    )
