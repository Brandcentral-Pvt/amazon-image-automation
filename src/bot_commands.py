"""JSON-friendly local command handlers. No messages are sent to other services."""
from __future__ import annotations

from typing import Any

from .backends import image_check_cfg
from .config import Config
from .pipeline import Pipeline
from .prompt_gallery import SLOT_IDS
from .provenance import current_proof
from .utils import (aspect_targets, operation_lock, read_json, safe_child,
                    validate_asin, verify_generated_image)
from .wm_clean import clean_bundle


def cmd_status(asin: str, cfg: Config) -> dict[str, Any]:
    """Inspect eight expected slots and distinguish generated from manually approved."""
    asin = validate_asin(asin)
    adir = cfg.asin_dir(asin)
    manifest = read_json(adir / "manifest.json", {}) or {}
    if not manifest:
        return {"asin": asin, "status": "not_found", "error": "No manifest for this ASIN",
                "slots_done": "0/8", "slots_total": 8}
    recorded = manifest.get("slots", {})
    source_current, expected_inputs = current_proof(cfg, asin, manifest)
    checks = image_check_cfg(cfg)
    slots: dict[str, dict] = {}
    fingerprints: set[str] = set()
    ok = failed = stale = approved = 0
    for sid in SLOT_IDS:
        slot = recorded.get(sid, {})
        state = slot.get("status", "pending")
        review_status = "pending"
        error = slot.get("error", "")
        if state == "ok" and (not source_current or not expected_inputs.get(sid)
                              or slot.get("input_digest") != expected_inputs[sid]):
            state = "stale"
            error = "Source, prompt, template, or configuration changed; regenerate this slot"
        if state == "ok":
            try:
                path = safe_child(adir, str(slot.get("file", "")))
                if path.parent != (adir / "generated").resolve():
                    raise ValueError("Slot image must be in the generated directory")
                validation = verify_generated_image(
                    path, targets=aspect_targets(cfg),
                    min_long_side=int(checks.get("min_long_side_px", 1000)),
                    aspect_tol=float(checks.get("aspect_tolerance", 0.03)),
                    expected_size=(int(cfg.get("studio.panel_width", 1536)),
                                   int(cfg.get("studio.panel_height", 2048))),
                    expected_format="PNG", seen_hashes=fingerprints)
                if not validation["ok"]:
                    raise ValueError(validation["reason"])
                if slot.get("file_sha256") != validation["sha256"]:
                    raise ValueError("Image hash is missing or no longer matches its manifest")
                if slot.get("image_fingerprint") != validation["fingerprint"]:
                    raise ValueError("Image pixel fingerprint is missing or no longer matches its manifest")
                fingerprints.add(validation["fingerprint"])
                ok += 1
                review = slot.get("review", {})
                if (review.get("status") == "approved"
                        and review.get("file_sha256") == validation["sha256"]):
                    approved += 1
                    review_status = "approved"
                elif review.get("status") == "rejected":
                    review_status = "rejected"
            except (OSError, ValueError) as exc:
                state, error = "failed", str(exc)
        failed += state == "failed"
        stale += state == "stale"
        slots[sid] = {"status": state, "attempts": slot.get("attempts", 0),
                      "review_status": review_status}
        if error:
            slots[sid]["error"] = error
    status = ("approved" if approved == 8 else "needs_review" if ok == 8 else
              "partial" if ok else "stale" if stale else "failed" if failed else "not_started")
    product = manifest.get("product", {})
    return {"asin": asin, "status": status,
            "bundle_status": manifest.get("stages", {}).get("generate", {}).get("status", "unknown"),
            "slots_done": f"{ok}/8", "slots_total": 8, "slots_ok": ok,
            "slots_failed": failed, "slots_stale": stale, "slots_missing": 8 - ok - failed - stale,
            "review_approved": approved, "review_pending": ok - approved,
            "title": product.get("title", ""), "brand": product.get("brand", ""),
            "bundle_path": str(adir), "slots": slots}


def cmd_generate(asins: list[str], cfg: Config, force: bool = False,
                 notes: str = "") -> dict[str, Any]:
    requested = list(dict.fromkeys(validate_asin(asin) for asin in asins))
    if not requested:
        raise ValueError("Provide at least one ASIN")
    return Pipeline(cfg, dry_run=False, force=force).generate(requested, extra_notes=notes)


def cmd_clean(asin: str, cfg: Config) -> dict[str, Any]:
    with operation_lock(cfg):
        return clean_bundle(cfg.asin_dir(validate_asin(asin)), cfg)
