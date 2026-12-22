"""Product-aware shot contracts. The saved shot registry stays authoritative;
these role defaults are safeguards when AI planning is unavailable or vague."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# Role-specific composition, not fixed product templates. Custom shot IDs
# still receive their configured intention and a product-specific subject.
ROLES = {
    "lifestyle": ("environmental wide", "natural activity in a credible use setting; show environmental context, not a plain studio hero"),
    "mid": ("medium crop", "frame the relevant wearing/use area, excluding the full-length silhouette"),
    "back": ("true rear view", "camera directly behind, 180 degrees from front; shoulders and back face camera, no frontal or side pose"),
    "craft": ("extreme macro", "isolate one evidenced material, seam or craft detail; no full product or face"),
    "styling": ("editorial asymmetrical", "a deliberately asymmetric composition and expressive pose/arrangement; not a centered standing hero"),
    "alternate": ("alternate arrangement", "change body orientation and action or physical arrangement, not just hands or expression; keep the sold item unchanged"),
    "full": ("full silhouette", "entire silhouette from its top to lowest edge; use a relaxed three-quarter stance or arrangement, not the centered front hero"),
    "model_close": ("tight worn crop", "show a distinct worn feature in close framing with the relevant body area; no full-length pose"),
    "white": ("white studio main", "centered complete item against pure white; clean neutral pose/arrangement with no decoration"),
    "hero": ("straight front", "straight-on camera, symmetrical full product composition on the supporting backdrop; no editorial or side pose"),
    "side": ("45 degree three-quarter", "camera and subject genuinely rotated 45 degrees or documented side; show depth"),
    "alternate_hero": ("offset full product", "full item in an offset composition from an alternate documented camera angle; distinctly different stance and silhouette from hero/full"),
    "movement": ("dynamic action", "capture authentic movement or drape, not an unchanged static pose"),
    "close": ("detail crop", "isolate a documented functional feature distinct from material texture"),
    "worn": ("wearing context", "frame the item on the relevant body area, not a generic full-body portrait"),
    "flat": ("overhead flat lay", "camera perpendicular to a flat surface, complete product laid flat"),
    "top": ("true top view", "camera vertically overhead; show the actual documented top"),
    "sole": ("underside", "camera facing documented bottom/outsole directly"),
    "left": ("true left profile", "camera on documented left side, no mirror or front"),
    "right": ("true right profile", "camera on documented right side, no mirror or front"),
    "inside": ("interior close", "show the documented opening or interior compartments"),
    "in_use": ("functional context", "show the evidenced normal-use configuration, no invented performance"),
    "scale": ("scale context", "show verified relative scale without fabricated measurements"),
    "swatch": ("texture macro", "frame a colour-accurate material area, distinct from the construction detail"),
    "ports": ("connector detail", "close framing of documented ports and connectors"),
    "screen": ("active display", "frame a documented screen state, no invented interface"),
    "controls": ("control detail", "frame actual controls, no invented labels"),
    "contents": ("organized overhead", "arrange only documented included units separately"),
    "label": ("label close", "frame actual readable label from evidence, no fabricated text"),
    "installed": ("installed context", "show documented installed position and surrounding context"),
}

def direction(spec: dict, brief: dict) -> dict:
    role = spec["id"].removeprefix("shot_")
    framing, action = ROLES.get(role, ("shot-specific composition", spec["instruction"]))
    subject = brief.get("subject") or brief.get("product_type") or "the exact sold item"
    kind = str(brief.get("product_type") or "").casefold()
    if spec["model"]:
        if any(x in kind for x in ("saree", "sari", "lehenga", "dress", "gown")):
            anatomy = "Preserve hem, drape and complete silhouette in wide views; show neckline, border or pallu only when evidenced in tighter views."
        elif any(x in kind for x in ("trouser", "jean", "pant", "short", "legging")):
            anatomy = "Prioritize waist through feet and garment fit; do not make the face the subject."
        elif any(x in kind for x in ("shoe", "sandal", "boot", "footwear")):
            anatomy = "Prioritize the footwear and relevant ankle/foot area; avoid unrelated body framing."
        else:
            anatomy = "Frame the body area relevant to the actual sold item, not an unrelated full-body portrait."
    else:
        anatomy = "No person, hands or model; frame the actual product at its natural scale."
    if role in {"back", "left", "right", "sole", "inside", "top", "ports", "screen", "controls", "label", "installed"}:
        action += " If the required view/feature is not evidenced, report it unsupported; never substitute another view or fabricate it."
    setting = ("Pure white with no unrelated objects." if spec["whiteBackground"] else
               "Use a credible contextual setting derived from the actual product's supported use: " + "; ".join(brief.get("contexts") or ["ordinary appropriate use"]) if role in {"lifestyle", "in_use", "installed"} else
               "Use the established visual palette and compatible lighting; frame differently for this shot.")
    return {"framing": framing, "action": action, "setting": setting, "subject": subject, "product_guidance": anatomy}

def render(contract: dict) -> str:
    return "\n".join(f"{key.replace('_', ' ').upper()}: {value}" for key, value in contract.items())

def distinct_text(first: str, second: str) -> bool:
    norm = lambda text: re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    a, b = norm(first), norm(second)
    return bool(a and b and SequenceMatcher(None, a, b, autojunk=False).ratio() < .90)
