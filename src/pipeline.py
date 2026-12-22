"""Website-provider orchestration with verified resume and durable per-slot state."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .backends import get_driver, image_check_cfg, provider_name
from .casting import CAST_VERSION, local_casting
from .downloader import download_base_images
from .models import ProductData
from .marketplaces import active_ids, profile_for, model_ids, master_profile
from .product_brief import BRIEF_VERSION, product_brief
from .prompt_gallery import GALLERY_VERSION, SLOT_IDS
from .prompts import PROMPT_VERSION, prompt_version, build_bundle, save_prompt_bundle
from .tracker import build_tracker, NullTracker
from .utils import (aspect_targets, atomic_write_bytes, ensure_dir, human_delay,
                    image_fingerprint, iter_real_files, log, operation_lock,
                    read_json, safe_child, sha256_file, utc_now, validate_asin,
                    verify_generated_image, write_json)
from .wm_clean import clean_generated_image
from .api_fetcher import fetch_products_via_api


class ShotQualityError(ValueError):
    """A confirmed downloaded image failed local QA; not an uncertain submission."""


class PipelineCancelled(RuntimeError):
    """A caller requested cancellation at an operation checkpoint."""


def compute_source_digest(product: ProductData | dict, ref_hashes: list[str]) -> str:
    """Bind current product facts and ordered source pixels, excluding scrape timestamps."""
    raw = product.to_dict() if isinstance(product, ProductData) else ProductData.from_dict(product).to_dict()
    data = {key: raw.get(key) for key in ("asin", "title", "brand", "category", "bullets", "attributes")}
    data["references"] = ref_hashes
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def compute_input_digest(cfg: Config, item: dict, ref_hashes: list[str], *, include_watermark: bool = True) -> str:
    """Pure contract check used by resume and API review without planning or network IO."""
    template = cfg.resolve(cfg.get("studio.templates", "prompts/aiie_studio.yaml"))
    gallery = cfg.resolve(cfg.get("gallery.path", "DOCUMENTATION/all_prompts_compilation.json"))
    studio = {key: cfg.get(f"studio.{key}", default) for key, default in {
        "panel_width": 1536, "panel_height": 2048, "panel_aspect": "3:4",
        "model_policy": "fresh", "background_policy": "consistent"}.items()}
    checks = image_check_cfg(cfg)
    image_check = {key: checks.get(key, default) for key, default in {
        "enabled": True, "min_long_side_px": 1000, "aspect_tolerance": 0.03,
        "reject_reference_echo": True, "reject_duplicate_panel": True}.items()}
    dynamic = bool(cfg.get("studio.dynamic_prompts", True))
    provider = provider_name(cfg)
    provider_contract = ({"url": cfg.get("chatgpt.url", "https://chatgpt.com/"),
                          "max_reference_images": cfg.get("chatgpt.max_reference_images", 6)}
                         if provider == "chatgpt" else
                         {"url": cfg.get("gemini.url", "https://gemini.google.com/images"),
                          "max_reference_images": cfg.get("gemini.max_reference_images", 6)})
    data = {"version": prompt_version(cfg), "cast_version": CAST_VERSION, "gallery_version": GALLERY_VERSION,
            "brief_version": BRIEF_VERSION,
            "provider": provider, "provider_contract": provider_contract, "prompt": item["prompt"],
            "references": ref_hashes, "studio": studio,
            "dynamic_prompts": dynamic,
            "ai_planning": bool(cfg.get("studio.ai_planning",
                                         cfg.get("studio.gemini_planning", True))),
            "casting": cfg.get("casting.overrides", {}),
            "gallery": {"enabled": cfg.get("gallery.enabled", True),
                        "exclude_categories": sorted({"SYSTEM TASK CODE", *cfg.get("gallery.exclude_categories", [])})},
            "template_sha256": sha256_file(template) if template.is_file() else None,
            "gallery_sha256": sha256_file(gallery) if cfg.get("gallery.enabled", True) and gallery.is_file() else None,
            "dimensions": [cfg.get("studio.panel_width", 1536), cfg.get("studio.panel_height", 2048)],
            "format": "PNG",
            "image_check": image_check}
    if cfg.get("studio.marketplace_profile"):
        data["marketplace_profile"] = cfg.get("studio.marketplace_profile")
    if item.get("exampleDigest") is not None:
        data["exampleDigest"] = item["exampleDigest"]
    if include_watermark:
        enabled = bool(cfg.get("watermark.enabled", False))
        data["watermark"] = {"enabled": enabled}
        if enabled:
            data["watermark"].update({key: cfg.get(f"watermark.{key}", default) for key, default in {
                "engine_dir": "", "python": "", "model": "", "device": "cpu",
                "threads": 0, "timeout_sec": 180}.items()})
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_bundle_index(cfg: Config, asin: str, manifest: dict[str, Any]) -> None:
    """Refresh the local operator checklist without initializing external tracking."""
    lines = [f"# {asin}: image bundle", "", str(manifest.get("product", {}).get("title", "")), "",
             "Technical success does not certify product fidelity or marketplace compliance. Review every image before use.", "",
             "| Slot | File | Technical status | Human review |", "|---|---|---|---|"]
    for sid in active_ids(cfg):
        slot = manifest.get("slots", {}).get(sid, {})
        review = slot.get("review_status", "pending")
        record = slot.get("review", {})
        if review in {"approved", "rejected"} and record.get("file_sha256") != slot.get("file_sha256"):
            review = "pending"
        lines.append(f"| {sid} | {slot.get('file', '')} | {slot.get('status', 'pending')} | {review} |")
    atomic_write_bytes(safe_child(cfg.asin_dir(asin), "README.md"), ("\n".join(lines) + "\n").encode())


class Pipeline:
    def __init__(self, cfg: Config, dry_run: bool = False, force: bool = False,
                 on_event: Callable[[dict], None] | None = None,
                 check_control: Callable[[], None] | None = None,
                 user_id: str | None = None):
        cfg.validate()
        self.cfg, self.dry_run, self.force = cfg, dry_run, force
        self.on_event, self.check_control = on_event, check_control
        self.tracker = NullTracker() if cfg.get("studio.marketplace_profile") else build_tracker(cfg)
        self.user_id = user_id

    def _checkpoint(self) -> None:
        if self.check_control:
            self.check_control()

    def _event(self, kind: str, **fields) -> None:
        if self.on_event:
            self.on_event({"type": kind, "at": utc_now(), **fields})

    def asin_dir(self, asin: str) -> Path:
        return ensure_dir(self.cfg.asin_dir(asin))

    def manifest_path(self, asin: str) -> Path:
        return safe_child(self.asin_dir(asin), "manifest.json")

    def load_manifest(self, asin: str) -> dict[str, Any]:
        manifest = read_json(self.manifest_path(asin), {}) or {}
        manifest.update(asin=asin, provider=provider_name(self.cfg), expected_slots=active_ids(self.cfg))
        manifest.setdefault("created_at", utc_now())
        manifest.setdefault("stages", {})
        manifest.setdefault("slots", {})
        return manifest

    def save_manifest(self, asin: str, manifest: dict[str, Any]) -> None:
        manifest["updated_at"] = utc_now()
        write_json(self.manifest_path(asin), manifest)

    def report(self, asin: str, product: ProductData | None, manifest: dict[str, Any],
               status: str, error: str = "") -> None:
        manifest["status"] = status
        slots_done = sum(manifest.get("slots", {}).get(s, {}).get("status") == "ok" for s in active_ids(self.cfg))
        job = {"asin": asin, "status": status,
               "product_title": (product.title if product else manifest.get("product", {}).get("title", ""))[:250],
               "brand": product.brand if product else manifest.get("product", {}).get("brand", ""),
               "base_images_found": len(self._reference_files(asin, validate=False)),
               "slots_done": f"{slots_done}/{len(active_ids(self.cfg))}", "bundle_path": str(self.asin_dir(asin)),
               "error": error[:400], "updated_at": utc_now()}
        self.save_manifest(asin, manifest)
        try:
            self.tracker.upsert(job)
        except Exception as exc:
            log.warning("Tracker update failed for %s: %s", asin, exc)

    def _reference_files(self, asin: str, validate: bool = True) -> list[Path]:
        from PIL import Image
        directory = safe_child(self.cfg.source_asin_dir(asin), "base_images")
        paths = [p for p in iter_real_files(directory)
                 if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
        checked = []
        for path in paths:
            safe_child(directory, path.name)
            if validate:
                with Image.open(path) as image:
                    image.load()
                    if min(image.size) < int(self.cfg.get("amazon.min_image_px", 500)):
                        raise ValueError(f"Reference image is too small: {path.name}")
            checked.append(path)
        if validate and not checked:
            raise ValueError("No valid product reference images; scrape this ASIN successfully first")
        return checked

    def _failure(self, asin: str, product: ProductData | None, stage: str, error: Exception) -> None:
        manifest = self.load_manifest(asin)
        manifest["stages"][stage] = {"status": "failed", "error": str(error)[:600], "at": utc_now()}
        self.report(asin, product, manifest, "failed", str(error))
        self._event("asin_failed", asin=asin, status="failed", error=str(error)[:600])
        log.error("%s: %s failed: %s", asin, stage, error)

    @staticmethod
    def _asins(asins: list[str]) -> list[str]:
        values = list(dict.fromkeys(validate_asin(a) for a in asins))
        if not values:
            raise ValueError("At least one ASIN is required")
        return values

    def scrape(self, asins: list[str]) -> dict[str, ProductData]:
        """Fetch product data using API first, then scrape as fallback."""
        from .scraper import scrape_many

        asins = self._asins(asins)
        products = {}
        # Regardless of the data source, a scrape is successful only after the
        # current reference gallery and product provenance have been committed.
        with operation_lock(self.cfg):
            self._checkpoint()
            try:
                api_products = fetch_products_via_api(asins, self.cfg)
            except Exception:
                log.warning("Amazon API fetch failed; falling back to the browser scraper")
                api_products = {}
            for asin in asins:
                self._checkpoint()
                self._event("asin_start", asin=asin, stage="scrape")
                product = api_products.get(asin)
                try:
                    references = []
                    if product and product.asin == asin and product.scrape_status == "ok" and product.image_urls:
                        try:
                            references = download_base_images(product, self.asin_dir(asin), self.cfg)
                        except PipelineCancelled:
                            raise
                        except Exception:
                            log.warning("%s: API reference download failed; using browser scraper", asin)
                    if not references:
                        product = scrape_many([asin], self.cfg).get(asin)
                        if product is None:
                            raise ValueError("Scraper returned no product for the requested ASIN")
                        if product.scrape_status != "ok":
                            raise ValueError(product.scrape_error or "Product scrape failed")
                        references = download_base_images(product, self.asin_dir(asin), self.cfg)
                    if not references:
                        raise ValueError("Current source-image refresh failed; previous references were not reused")
                    manifest = self.load_manifest(asin)
                    source_digest = compute_source_digest(product, [image_fingerprint(p) for p in references])
                    changed = manifest.get("source_digest") != source_digest
                    manifest["source_digest"] = source_digest
                    manifest["product"] = product.to_dict()
                    manifest["stages"]["scrape"] = {"status": "ok", "at": utc_now()}
                    manifest["stages"]["base_images"] = {
                        "status": "ok" if len(references) >= len(product.image_urls) else "partial",
                        "count": len(references), "gallery_items": len(product.image_urls),
                        "files": [p.relative_to(self.asin_dir(asin)).as_posix() for p in references]}
                    if changed:
                        for previous in manifest["slots"].values():
                            previous["status"] = "stale"
                            previous["review_status"] = "pending"
                            previous.pop("review", None)
                    write_json(safe_child(self.asin_dir(asin), "product.json"), product.to_dict())
                    self.report(asin, product, manifest, "scraped")
                    self._event("asin_complete", asin=asin, stage="scrape", status="scraped")
                except PipelineCancelled:
                    raise
                except Exception as exc:
                    product = product or ProductData(asin=asin, domain=self.cfg.get("amazon.domain"))
                    product.scrape_status, product.scrape_error = "failed", str(exc)[:600]
                    write_json(safe_child(self.asin_dir(asin), "product.json"), product.to_dict())
                    self._failure(asin, product, "scrape", exc)
                products[asin] = product
        return products

    def _gate(self, path: Path, refs: set[str], seen: set[str]) -> dict:
        checks = image_check_cfg(self.cfg)
        return verify_generated_image(
            path, targets=aspect_targets(self.cfg),
            min_long_side=max(1000, int(checks.get("min_long_side_px", 1000))),
            aspect_tol=float(checks.get("aspect_tolerance", 0.03)),
            ref_hashes=refs, seen_hashes=seen,
            expected_size=(int(self.cfg.get("studio.panel_width", 1536)),
                           int(self.cfg.get("studio.panel_height", 2048))),
            expected_format="PNG")

    def _input_digest(self, item: dict, ref_hashes: list[str]) -> str:
        return compute_input_digest(self.cfg, item, ref_hashes)

    def _identity_anchor(self, manifest: dict[str, Any], asin: str,
                         product: ProductData) -> dict[str, Any] | None:
        """Return the first completed model panel that is still valid on disk."""
        if not local_casting(product, self.cfg)["model_required"]:
            return None
        record = manifest.get("model_anchor") or {}
        preferred = record.get("slot_id")
        order = ([preferred] if preferred in model_ids(self.cfg) else []) + [
            sid for sid in model_ids(self.cfg) if sid != preferred]
        for sid in order:
            slot = manifest.get("slots", {}).get(sid, {})
            if slot.get("status") != "ok":
                continue
            try:
                path = safe_child(self.asin_dir(asin), slot.get("file", ""))
            except (TypeError, ValueError):
                continue
            if (path.is_file() and slot.get("file_sha256")
                    and sha256_file(path) == slot["file_sha256"]):
                return {"slot_id": sid, "path": path, "file": slot.get("file", ""),
                        "sha256": slot.get("file_sha256")}
        return None

    def _ensure_plan(self, asin: str, product: ProductData, refs: list[Path],
                     extra_notes: str, *, refresh: bool = False, selected_ids: list[str] | None = None,
                     established_identity: dict | None = None, existing_directions: list[dict] | None = None) -> dict[str, Any] | None:
        """Return a current selected-provider plan, creating one only when inputs changed."""
        planning_enabled = self.cfg.get("studio.ai_planning",
                                        self.cfg.get("studio.gemini_planning", True))
        if self.dry_run or not refs or not planning_enabled:
            return None
        from . import planning
        provider = provider_name(self.cfg)
        fingerprints = [image_fingerprint(p) for p in refs]
        digest = planning.plan_input_digest(self.cfg, product, fingerprints,
                                            extra_notes, provider=provider)
        ids = selected_ids if selected_ids is not None else active_ids(self.cfg)
        if selected_ids is not None:
            from .shot_examples import digest as example_digest
            digest = hashlib.sha256(json.dumps([digest, ids, established_identity, existing_directions,
                                     [example_digest(self.cfg, asin, sid) for sid in ids]], sort_keys=True).encode()).hexdigest()
        path = planning.plan_path(self.asin_dir(asin), provider=provider)
        cached = planning.load_plan(path, asin, digest, provider=provider, ids=ids)
        if cached and not refresh:
            log.info("%s: reusing %s prompt plan", asin, provider.capitalize())
            return cached
        driver_class = get_driver(self.cfg)
        if not getattr(driver_class, "supports_planning", False):
            return None
        casting = local_casting(product, self.cfg, extra_notes)
        brief = product_brief(product, casting, self.cfg)
        request = planning.build_plan_request(product, casting, brief, self.cfg,
                                              extra_notes, selected_ids, established_identity, existing_directions)
        # The driver rejects more attachments than the provider limit, which
        # used to turn every larger gallery into a silent local fallback.
        limit = int(self.cfg.get(f"{provider}.max_reference_images", 6))
        plan_refs = refs[:limit]
        if selected_ids is not None:
            from .shot_examples import paths
            # Planning receives a bounded sample, labelled by exact attachment
            # index. Generation separately receives its own shot's examples.
            labelled = [(sid, path) for sid in selected_ids for path in paths(self.cfg, asin, sid)]
            sample = labelled[:max(0, limit-min(2, len(refs)))]
            if sample:
                plan_refs = refs[:limit-len(sample)]
                request += "\n\nCOMPOSITION EXAMPLES (not product evidence): " + "; ".join(
                    f"attachment {len(plan_refs)+i}: {sid}" for i, (sid, _) in enumerate(sample, 1))
                request += ". Use these only for pose, camera framing or lighting; never copy example products or identities."
                plan_refs += [path for _, path in sample]
        if len(plan_refs) < len(refs):
            log.info("%s: planning with the first %d of %d references (%s.max_reference_images)",
                     asin, len(plan_refs), len(refs), provider)
        self._event("planning_start", asin=asin, provider=provider)
        try:
            with driver_class(self.cfg, headless=self.cfg.get("browser.headless", False)) as planner:
                text = planner.plan_prompts(request, plan_refs)
            plan = planning.create_plan(text, asin=asin, input_digest=digest,
                                        model_required=casting["model_required"],
                                        provider=provider, ids=ids)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            planning.log_plan_fallback(asin, exc, provider=provider)
            self._event("planning_fallback", asin=asin, provider=provider,
                        error=str(exc)[:600])
            return None
        if established_identity and established_identity.get("description"):
            plan["model_identity"] = established_identity
        planning.save_plan(path, plan)
        log.info("%s: %s prompt plan saved", asin, provider.capitalize())
        self._event("planning_complete", asin=asin, provider=provider)
        return plan

    def _planned_bundle(self, asin: str, product: ProductData, refs: list[Path],
                        selected: list[str], extra_notes: str) -> list[dict]:
        """Keep exact saved prompts for a continuation, even if notes differ.

        Changed source facts, references or generation settings are not a
        continuation. Replacing the full set explicitly starts a fresh plan.
        """
        adir = self.asin_dir(asin)
        manifest = self.load_manifest(asin)
        hashes = [image_fingerprint(p) for p in refs]
        source = compute_source_digest(product, hashes)
        contract = compute_input_digest(self.cfg, {"prompt": ""}, hashes, include_watermark=False)
        doc = read_json(safe_child(adir, "prompts", "prompts.json"), {}) or {}
        items = doc.get("slots", []) if isinstance(doc, dict) else []
        ids = active_ids(self.cfg)
        if self.cfg.get("studio.marketplace_profile.sharedMaster"):
            from .shot_examples import digest as example_digest
            current = (doc.get("asin") == asin and doc.get("provider") == provider_name(self.cfg)
                       and doc.get("version") == prompt_version(self.cfg) and doc.get("source_digest") == source
                       and doc.get("contract_digest") == contract)
            previous = [item for item in items if current and item.get("slot_id") in ids
                        and item.get("exampleDigest") == example_digest(self.cfg, asin, item["slot_id"])
                        and not (self.force and item["slot_id"] in selected)]
            retained_ids = {item["slot_id"] for item in previous}
            # Invalid plans cannot silently keep an old model anchor or approval.
            for sid, record in manifest["slots"].items():
                if sid not in retained_ids:
                    record.update(status="stale", review_status="pending", needs_regeneration=True)
                    record.pop("review", None)
            self.save_manifest(asin, manifest)
            missing = [sid for sid in ids if sid in selected and sid not in retained_ids]
            if not missing:
                self._event("planning_reused", asin=asin)
                return previous
            casting = doc.get("casting") if current else None
            identity = (casting or {}).get("model_identity")
            plan = self._ensure_plan(asin, product, refs, extra_notes, selected_ids=missing,
                                     established_identity=identity, refresh=self.force,
                                     existing_directions=[{"slot_id": item["slot_id"], **item.get("direction", {})} for item in previous] +
                                     [{"slot_id": item["slot_id"], "replace_previous": True, **item.get("direction", {})}
                                      for item in items if current and self.force and item["slot_id"] in selected])
            bundle, _ = build_bundle(product, adir, self.cfg, extra_notes=extra_notes, plan=plan,
                                     source_digest=source, contract_digest=contract, selected_ids=missing,
                                     existing_items=previous, existing_casting=casting)
            return bundle
        valid = (isinstance(items, list) and len(items) == len(ids)
                 and all(isinstance(item, dict) and item.get("slot_id") == sid
                         and item.get("order") == i and item.get("target_file") == f"{sid}.png"
                         and isinstance(item.get("prompt"), str) and item["prompt"].strip()
                         for i, (sid, item) in enumerate(zip(ids, items), 1))
                 and doc.get("asin") == asin and doc.get("provider") == provider_name(self.cfg)
                 and doc.get("version") == PROMPT_VERSION)
        if valid and doc.get("source_digest") is None:
            # Phase 2 bundles predate source/contract metadata. Prove the
            # migration against at least one previously generated slot digest.
            valid = manifest.get("source_digest") == source and any(
                (manifest["slots"].get(item["slot_id"], {}).get("generation_digest")
                 == compute_input_digest(self.cfg, item, hashes, include_watermark=False)
                 or manifest["slots"].get(item["slot_id"], {}).get("input_digest")
                 == compute_input_digest(self.cfg, item, hashes))
                for item in items)
        elif valid:
            valid = doc.get("source_digest") == source and doc.get("contract_digest") == contract
        refresh = self.force and set(selected) == set(ids) and not self.dry_run
        if valid and not refresh:
            # Corrections are explicit only for selected replacements. Preserve
            # the base casting, background and every unselected prompt digest.
            if self.force and not self.dry_run and extra_notes.strip():
                marker = "\n\nSELECTED PANEL CORRECTION: "
                for item in items:
                    if item["slot_id"] in selected:
                        base = item.get("base_prompt", item["prompt"])
                        item.update(base_prompt=base, prompt=base + marker + extra_notes.strip()
                                    + "\nPreserve the established model identity and product fidelity.")
                doc.update(source_digest=source, contract_digest=contract, slots=items)
                save_prompt_bundle(safe_child(adir, "prompts"), doc)
            log.info("%s: reusing saved creative plan and prompts", asin)
            self._event("planning_reused", asin=asin, provider=provider_name(self.cfg))
            return items
        plan = self._ensure_plan(asin, product, refs, extra_notes, refresh=refresh)
        bundle, _ = build_bundle(product, adir, self.cfg, extra_notes=extra_notes, plan=plan,
                                 source_digest=source, contract_digest=contract)
        return bundle

    def generate(self, asins: list[str], only_slots: list[str] | None = None,
                 extra_notes: str = "", user_id: str | None = None) -> dict[str, Any]:
        asins = self._asins(asins)
        selected = active_ids(self.cfg) if only_slots is None else list(dict.fromkeys(only_slots))
        if not selected or any(s not in active_ids(self.cfg) for s in selected):
            raise ValueError("only_slots must contain one or more canonical slot IDs")
        if user_id:
            self.user_id = user_id
        stats = {"ok": 0, "failed": 0, "slots_ok": 0, "slots_failed": 0}
        self._event("plan", asins=asins, slots_total=len(selected) * len(asins),
                    user_id=self.user_id)
        with operation_lock(self.cfg):
            for asin in asins:
                self._checkpoint()
                self._event("asin_start", asin=asin, stage="generate")
                product = None
                prepared = False
                try:
                    data = read_json(safe_child(self.cfg.source_asin_dir(asin), "product.json"))
                    if not data:
                        raise ValueError("Missing or corrupt product.json; scrape this ASIN first")
                    product = ProductData.from_dict(data)
                    if validate_asin(product.asin) != asin:
                        raise ValueError("Stored product ASIN does not match its directory")
                    if product.scrape_status != "ok":
                        raise ValueError(product.scrape_error or "The current product scrape was unsuccessful")
                    profile = self.cfg.get("studio.marketplace_profile")
                    expected = (master_profile(product, self.cfg) if profile and profile.get("sharedMaster")
                                else profile_for(product, profile["marketplace"], self.cfg, profile["qualityTier"]) if profile else None)
                    if profile and expected != profile:
                        raise ValueError("Product category or marketplace profile changed; preview the product again.")
                    refs = self._reference_files(asin)
                    bundle = self._planned_bundle(asin, product, refs, selected, extra_notes)
                    prepared = True
                    if self.dry_run:
                        manifest = self.load_manifest(asin)
                        manifest["product"] = product.to_dict()
                        manifest["stages"]["prompts"] = {"status": "prepared", "at": utc_now()}
                        self.save_manifest(asin, manifest)
                        result = {"ok": 1}
                        self._event("asin_complete", asin=asin, status="prepared")
                    else:
                        result = self._generate_one(None, asin, product, bundle, refs,
                                                    only_slots=selected, user_id=self.user_id)
                except PipelineCancelled:
                    raise
                except Exception as exc:
                    manifest = self.load_manifest(asin)
                    if not prepared:
                        for slot in manifest["slots"].values():
                            slot.update(status="stale", review_status="pending")
                            slot.pop("review", None)
                    completed = sum(manifest["slots"].get(sid, {}).get("status") == "ok" for sid in selected)
                    for sid in selected:
                        slot = manifest["slots"].setdefault(sid, {})
                        if slot.get("status") != "ok":
                            slot.update(status="failed", error=str(exc)[:600], review_status="pending")
                            slot.pop("review", None)
                    self.save_manifest(asin, manifest)
                    self._failure(asin, product, "generate", exc)
                    result = {"failed": 1, "slots_ok": completed, "slots_failed": len(selected) - completed}
                for key in stats:
                    stats[key] += result.get(key, 0)
        if self.dry_run:
            stats["dry_run"] = True
        return stats

    def _generate_one(self, client, asin: str, product: ProductData, bundle: list[dict],
                      refs: list[Path], master: str = "", only_slots: list[str] | None = None,
                      user_id: str | None = None) -> dict[str, int]:
        """Prepare cache state before opening a browser; fake clients support offline tests."""
        if not refs:
            raise ValueError("Product reference images are mandatory")
        adir = self.asin_dir(asin)
        gen_dir = ensure_dir(safe_child(adir, "generated"))
        selected = set(active_ids(self.cfg) if only_slots is None else only_slots)
        manifest = self.load_manifest(asin)
        manifest["product"] = product.to_dict()
        profile = self.cfg.get("studio.marketplace_profile")
        if profile:
            if not profile.get("sharedMaster"):
                manifest["qualityTier"] = profile["qualityTier"]
            manifest["selected_slots"] = list(dict.fromkeys(only_slots or active_ids(self.cfg)))
        fingerprints = [image_fingerprint(p) for p in refs]
        manifest["source_digest"] = compute_source_digest(product, fingerprints)
        reference_hashes, seen = set(fingerprints), set()
        if profile and profile.get("sharedMaster"):
            from .shot_examples import paths
            reference_hashes.update(image_fingerprint(p) for sid in selected for p in paths(self.cfg, asin, sid))
        accepted, pending = [], []
        cached = 0
        unsupported = 0
        for item in bundle:
            sid = item["slot_id"]
            item = {**item, "input_digest": self._input_digest(item, fingerprints),
                    "generation_digest": compute_input_digest(self.cfg, item, fingerprints, include_watermark=False)}
            destination = safe_child(gen_dir, item["target_file"])
            previous = manifest["slots"].get(sid, {})
            if item.get("unsupported"):
                manifest["slots"][sid] = {"status": "failed", "review_status": "pending",
                    "needs_regeneration": True, "error": item["unsupported"], "attempts": 0}
                if sid in selected:
                    unsupported += 1
                    self._event("slot_complete", asin=asin, slot_id=sid, status="failed", error=item["unsupported"])
                continue
            force_this = self.force and sid in selected
            check = None
            valid = False
            if destination.is_file() and not force_this and not previous.get("needs_regeneration"):
                check = self._gate(destination, reference_hashes, seen)
                if check["ok"]:
                    recorded_sha = previous.get("file_sha256")
                    digest_ok = previous.get("input_digest") in (None, item["input_digest"])
                    file_ok = previous.get("file") in (None, f"generated/{item['target_file']}")
                    status_ok = previous.get("status") in (None, "ok", "pending")
                    sha_ok = recorded_sha is None or recorded_sha == check["sha256"]
                    valid = digest_ok and file_ok and status_ok and sha_ok
                    if valid and profile and profile.get("sharedMaster"):
                        valid = not self._similar_to(destination, accepted)
            if valid:
                record = manifest["slots"].setdefault(sid, {})
                reused_without_proof = previous.get("status") != "ok" or not previous.get("file_sha256")
                record.update(status="ok", file=f"generated/{item['target_file']}",
                              file_sha256=check["sha256"], image_fingerprint=check["fingerprint"],
                              input_digest=item["input_digest"],
                              generation_digest=item["generation_digest"])
                if reused_without_proof:
                    record["review_status"] = "pending"
                    record.pop("review", None)
                accepted.append(destination)
                seen.add(check["fingerprint"])
                if sid in selected:
                    cached += 1
                    self._event("slot_complete", asin=asin, slot_id=sid, status="ok", cached=True)
                continue
            # Failed/corrupt/changed inputs must never retain an old human approval.
            manifest["slots"][sid] = {"status": "pending" if sid in selected or (profile and not destination.exists()) else "stale",
                                     "review_status": "pending", "input_digest": item["input_digest"],
                                     "generation_digest": item["generation_digest"],
                                     "file": f"generated/{item['target_file']}"}
            # Keep a durable marker for an invalidated on-disk output. If
            # replacement is cancelled before download, a retry must not
            # accidentally accept the old pixels under the new prompt digest.
            if force_this or previous.get("needs_regeneration") or destination.is_file():
                manifest["slots"][sid]["needs_regeneration"] = True
            if sid in selected:
                pending.append(item)
        state = {"anchor": self._identity_anchor(manifest, asin, product),
                 "model_required": bool(local_casting(product, self.cfg)["model_required"])}
        if state["anchor"]:
            manifest["model_anchor"] = {key: state["anchor"][key]
                                        for key in ("slot_id", "file", "sha256")}
        else:
            manifest.pop("model_anchor", None)
        self.save_manifest(asin, manifest)
        if user_id:
            manifest["user_id"] = user_id
        self.save_manifest(asin, manifest)
        if not pending:
            return self._finish(asin, product, manifest, cached, unsupported)
        if client is None:
            driver_class = get_driver(self.cfg)
            with driver_class(self.cfg, headless=self.cfg.get("browser.headless", False)) as generator:
                return self._run_pending(generator, asin, product, pending, refs, manifest,
                                         accepted, reference_hashes, seen, cached, state, unsupported)
        return self._run_pending(client, asin, product, pending, refs, manifest,
                                 accepted, reference_hashes, seen, cached, state, unsupported)

    def _batch_refs(self, refs: list[Path], accepted: list[Path], product: ProductData,
                    anchor: dict[str, Any] | None = None) -> list[Path]:
        provider = provider_name(self.cfg)
        limit = int(self.cfg.get(f"{provider}.max_reference_images", 6))
        model_required = bool(local_casting(product, self.cfg)["model_required"])
        # The established model panel is the identity anchor. For hard goods the
        # earliest accepted panel still anchors product appearance across restarts.
        continuation = anchor.get("path") if anchor else None
        if continuation is None and not model_required and accepted and not self.cfg.get("studio.marketplace_profile.sharedMaster"):
            continuation = accepted[0]
        # At least one original photograph is always retained as product ground truth.
        if continuation is not None and limit >= 2:
            return [*refs[:limit - 1], continuation]
        if continuation is not None and model_required:
            raise ValueError("At least two reference attachments are required to preserve the established model across a fresh chat")
        return refs[:limit]

    def _shot_refs(self, asin, sid, refs, accepted, product, anchor):
        shared = self.cfg.get("studio.marketplace_profile.sharedMaster")
        # Product-only shots must not be anchored to a full model photograph.
        if shared and sid not in model_ids(self.cfg):
            anchor = None
        base = self._batch_refs(refs, accepted, product, anchor)
        if not shared:
            return base
        from .shot_examples import paths
        examples = paths(self.cfg, asin, sid)
        if not examples:
            return base
        limit = int(self.cfg.get(f"{provider_name(self.cfg)}.max_reference_images", 6))
        # Keep at least one original and the established continuity anchor.
        continuity = [p for p in base if p not in refs]
        count = min(len(examples), limit - 1 - len(continuity))
        if count < 1:
            raise ValueError("Increase the provider reference limit to include product, identity and shot examples.")
        return [*refs[:limit-count-len(continuity)], *continuity, *examples[:count]]

    @staticmethod
    def _similar_to(path: Path, accepted: list[Path]) -> Path | None:
        from .visual_diversity import near_duplicate
        return next((peer for peer in accepted if peer != path and near_duplicate(path, peer)), None)

    def _shot_prompt(self, item, refs, originals, anchor, correction=""):
        if not self.cfg.get("studio.marketplace_profile.sharedMaster"):
            return item["prompt"]
        labels = []
        for index, path in enumerate(refs, 1):
            role = ("original product evidence" if path in originals else
                    "identity only (face/body, never pose or composition)" if anchor and path == anchor["path"] else
                    "shot composition example only")
            labels.append(f"attachment {index}: {role}")
        return item["prompt"] + "\n\nATTACHMENT ROLES: " + "; ".join(labels) + (
            "\n\nRETRY CORRECTION: Previous output was rejected: " + correction +
            ". Render a genuinely new shot with the specified camera, framing and action; not a small pose variation." if correction else "")

    def _accept_slot_result(self, asin: str, item: dict, destination: Path, result: dict[str, Any],
                            manifest: dict[str, Any], reference_hashes: set[str], seen: set[str],
                            accepted: list[Path], client: Any, attempt: int,
                            state: dict[str, Any] | None = None) -> None:
        sid = item["slot_id"]
        saved = Path(result["path"]).resolve()
        if saved != destination or not result.get("ok", True):
            raise ValueError("Gemini did not return the canonical output file")
        watermark = clean_generated_image(saved, self.cfg)
        if self.cfg.get("watermark.enabled", False) and (
                watermark.get("status") not in {"removed", "no-mark"} or watermark.get("ghost")):
            raise RuntimeError(f"Watermark cleaning/check failed: {watermark.get('detail') or watermark.get('status')}")
        check = self._gate(saved, reference_hashes, seen)
        if not check["ok"]:
            raise ShotQualityError(f"Final image check failed: {check['reason']}")
        if self.cfg.get("studio.marketplace_profile.sharedMaster"):
            peer = self._similar_to(saved, accepted)
            if peer:
                raise ShotQualityError(f"Near-duplicate of {peer.stem}; change camera, framing and pose or arrangement")
        record = manifest["slots"][sid]
        record.update(status="ok", file=f"generated/{item['target_file']}",
                      file_sha256=check["sha256"], image_fingerprint=check["fingerprint"],
                      watermark=watermark, attempts=attempt, at=utc_now(), review_status="pending")
        record.pop("error", None)
        record.pop("review", None)
        record.pop("needs_regeneration", None)
        if self.cfg.get("studio.marketplace_profile.sharedMaster"):
            record["visual_qa"] = {"status": "manual", "reason": "Awaiting visual review; not a human approval."}
        seen.add(check["fingerprint"])
        accepted.append(saved)
        if (state is not None and state.get("model_required") and state.get("anchor") is None
                and sid in model_ids(self.cfg)):
            state["anchor"] = {"slot_id": sid, "path": saved,
                               "file": f"generated/{item['target_file']}", "sha256": check["sha256"]}
            manifest["model_anchor"] = {key: state["anchor"][key]
                                        for key in ("slot_id", "file", "sha256")}
        self.save_manifest(asin, manifest)
        client.set_completed_images(accepted)

    def _visual_review(self, client, asin, product, pending, refs, manifest) -> int:
        """Use the website's vision planner after all image tabs finish.
        A missing/uncertain verdict never becomes a pass or human approval.
        """
        if not self.cfg.get("studio.marketplace_profile.sharedMaster"):
            return 0
        candidates = [item for item in pending if manifest["slots"].get(item["slot_id"], {}).get("status") == "ok"]
        if not candidates:
            return 0
        enabled = self.cfg.get("studio.ai_shot_validation", True) and self.cfg.get("studio.ai_planning", True)
        limit = int(self.cfg.get(f"{provider_name(self.cfg)}.max_reference_images", 6))
        rejected = 0
        provider_available = enabled
        originals = refs[:1] if limit < 4 or len(refs) == 1 else [refs[0], refs[-1]]
        group_size = max(1, limit-len(originals))
        for start in range(0, len(candidates), group_size):
            self._checkpoint()
            group = candidates[start:start+group_size]
            records = [manifest["slots"][item["slot_id"]] for item in group]
            for record in records:
                record["visual_qa"] = {"status": "manual", "reason": "AI visual review unavailable or disabled; inspect the shot."}
            if provider_available and limit >= 2 and getattr(client, "supports_planning", False):
                from .planning import _json_objects
                paths = [safe_child(self.asin_dir(asin), record["file"]) for record in records]
                # One original is always first; remaining attachments are explicitly labelled.
                request = ("Act as a strict catalogue photo inspector. Return JSON only: "
                           '{"results":[{"slot_id":"exact id","verdict":"pass|reject|uncertain","reason":"specific visible evidence"}]}. '
                           f"The first {len(originals)} attachments are original product evidence. Each later attachment is a generated candidate. "
                           "Inspect actual pixels, not just the expected instruction. Reject confidently wrong viewpoint (back means true rear), "
                           "framing, lifestyle context, product changes, or substantially repeated compositions among candidates. "
                           "Do not reject merely because the same exact item and model appear. If evidence is insufficient, use uncertain. "
                           "Never infer hidden product construction. Do not generate images. PRODUCT: " + product.title +
                           "\nCANDIDATE SHOTS: " + json.dumps([{"attachment": i+len(originals)+1, "slot_id": item["slot_id"],
                               "instruction": item["intent"], "direction": item.get("direction", {})} for i, item in enumerate(group)], ensure_ascii=False))
                try:
                    output = client.plan_prompts(request, [*originals, *paths])
                    expected = {item["slot_id"] for item in group}
                    verdicts = {}
                    for obj in _json_objects(output):
                        rows = obj.get("results")
                        if not isinstance(rows, list) or len(rows) != len(expected):
                            continue
                        if not all(isinstance(row, dict) and row.get("slot_id") in expected and
                                   row.get("verdict") in {"pass", "reject", "uncertain"} and isinstance(row.get("reason"), str)
                                   and row["reason"].strip() for row in rows):
                            continue
                        verdicts = {row["slot_id"]: row for row in rows}
                        if set(verdicts) == expected:
                            break
                        verdicts = {}
                    for item, record in zip(group, records):
                        sid = item["slot_id"]
                        verdict = verdicts.get(sid)
                        if not verdict:
                            continue
                        reason = verdict["reason"][:600]
                        record["visual_qa"] = {"status": verdict["verdict"], "reason": reason}
                        if verdict["verdict"] == "reject":
                            record.update(status="failed", review_status="pending", needs_regeneration=True,
                                          error="AI visual review: " + reason)
                            record.pop("review", None)
                            if manifest.get("model_anchor", {}).get("slot_id") == sid:
                                manifest.pop("model_anchor", None)
                            rejected += 1
                            self._event("slot_complete", asin=asin, slot_id=sid, status="failed", error=record["error"])
                except PipelineCancelled:
                    raise
                except Exception as exc:
                    provider_available = False
                    log.warning("%s: visual review unavailable: %s", asin, exc)
            self.save_manifest(asin, manifest)
        return rejected

    def _run_pending_parallel(self, client, asin, product, pending, refs, manifest,
                              accepted, reference_hashes, seen, cached, state,
                              parallel_tabs: int, initial_failed: int = 0) -> dict[str, int]:
        items_by_id = {item["slot_id"]: item for item in pending}
        destinations = {
            item["slot_id"]: safe_child(self.asin_dir(asin), "generated", item["target_file"])
            for item in pending
        }
        ok, failed, stop_reason = cached, initial_failed, ""
        client.set_completed_images(accepted)

        def make_task(item: dict) -> dict[str, Any]:
            shot_refs = self._shot_refs(asin, item["slot_id"], refs, accepted, product, state["anchor"])
            return {
                "slot_id": item["slot_id"],
                "prompt": self._shot_prompt(item, shot_refs, refs, state["anchor"]),
                "reference_images": shot_refs,
                "dest": destinations[item["slot_id"]],
            }

        def on_start(sid: str) -> None:
            manifest["slots"][sid].update(status="generating", at=utc_now())
            self.save_manifest(asin, manifest)
            self._event("slot_start", asin=asin, slot_id=sid)

        def on_success(sid: str, result: dict[str, Any]) -> None:
            nonlocal ok
            attempt = int(result.get("attempts") or 1)
            self._accept_slot_result(asin, items_by_id[sid], destinations[sid], result,
                                     manifest, reference_hashes, seen, accepted, client, attempt, state)
            ok += 1
            self._event("slot_complete", asin=asin, slot_id=sid, status="ok", error="")

        def on_error(sid: str, exc: Exception, attempt: int) -> None:
            nonlocal failed, stop_reason
            if getattr(exc, "unsafe_to_retry", False) or getattr(exc, "stops_batch", False):
                stop_reason = f"Batch stopped: {exc}"
            manifest["slots"][sid].update(status="failed", error=str(exc)[:600],
                                          attempts=attempt, at=utc_now())
            self.save_manifest(asin, manifest)
            failed += 1
            self._event("slot_complete", asin=asin, slot_id=sid, status="failed",
                        error=manifest["slots"][sid]["error"])

        def run(tasks: list[dict[str, Any]], tabs: int) -> None:
            client.generate_parallel(
                tasks,
                parallel_tabs=tabs,
                on_slot_start=on_start,
                on_slot_success=on_success,
                on_slot_error=on_error,
                check_control=self._checkpoint,
                get_refs=None if self.cfg.get("studio.marketplace_profile.sharedMaster") else lambda: self._batch_refs(refs, accepted, product, state["anchor"]),
            )

        try:
            # The hero establishes product appearance and, for apparel, model identity.
            # On selective regeneration use an existing valid anchor, or establish the
            # first requested model panel alone if the hero was not requested.
            provider = provider_name(self.cfg)
            anchor_first = bool(self.cfg.get("studio.marketplace_profile.sharedMaster") or self.cfg.get(f"{provider}.parallel_anchor_first", True))
            anchor_index = None
            if anchor_first and len(pending) > 1 and state["anchor"] is None:
                anchor_index = next((i for i, item in enumerate(pending)
                                     if item["slot_id"] == (self.cfg.get("studio.marketplace_profile") or {}).get("mainSlot", SLOT_IDS[0])), None)
                if (anchor_index is None or (state["model_required"] and pending[anchor_index]["slot_id"] not in model_ids(self.cfg))) and state["model_required"] and state["anchor"] is None:
                    anchor_index = next((i for i, item in enumerate(pending)
                                         if item["slot_id"] in model_ids(self.cfg)), None)
            if anchor_index is not None:
                run([make_task(pending[anchor_index])], 1)
                remaining = [item for i, item in enumerate(pending) if i != anchor_index]
                if stop_reason:
                    for item in remaining:
                        on_error(item["slot_id"], RuntimeError(stop_reason), 0)
                    remaining = []
                if state["model_required"] and state["anchor"] is None:
                    # Never launch the other model panels without an anchor:
                    # they would each invent a different person. Leave them
                    # failed so a retry establishes one consistent model.
                    message = ("Skipped: the first model panel did not complete; retry so "
                               "every panel uses one consistent model")
                    blocked = [item for item in remaining if item["slot_id"] in model_ids(self.cfg)]
                    remaining = [item for item in remaining if item["slot_id"] not in model_ids(self.cfg)]
                    for item in blocked:
                        sid = item["slot_id"]
                        manifest["slots"][sid].update(status="failed", error=message,
                                                      attempts=0, at=utc_now())
                        failed += 1
                        self._event("slot_complete", asin=asin, slot_id=sid,
                                    status="failed", error=message)
                    if blocked:
                        self.save_manifest(asin, manifest)
                if remaining:
                    run([make_task(item) for item in remaining], parallel_tabs)
            else:
                run([make_task(item) for item in pending], parallel_tabs)
        except PipelineCancelled:
            for sid in items_by_id:
                slot = manifest["slots"].get(sid, {})
                if slot.get("status") == "generating":
                    slot.update(status="pending", error="Cancelled at a checkpoint", at=utc_now())
            self.save_manifest(asin, manifest)
            raise
        rejected = self._visual_review(client, asin, product, pending, refs, manifest) if not stop_reason else 0
        return self._finish(asin, product, manifest, ok-rejected, failed+rejected)

    def _run_pending(self, client, asin, product, pending, refs, manifest,
                     accepted, reference_hashes, seen, cached, state, initial_failed=0) -> dict[str, int]:
        self._checkpoint()
        provider = provider_name(self.cfg)
        parallel_tabs = int(self.cfg.get(f"{provider}.parallel_tabs", 7 if provider == "chatgpt" else 8))
        pending = sorted(pending, key=lambda item: item["order"])
        if parallel_tabs > 1 and hasattr(client, "generate_parallel"):
            return self._run_pending_parallel(client, asin, product, pending, refs, manifest,
                                              accepted, reference_hashes, seen, cached, state, parallel_tabs, initial_failed)

        retries = int(self.cfg.get(f"{provider}.slot_retries", 2))
        ok, failed, stop_reason = cached, initial_failed, ""
        anchor_blocked = False
        for index, item in enumerate(pending):
            self._checkpoint()
            sid = item["slot_id"]
            record = manifest["slots"][sid]
            message = stop_reason
            if not message and anchor_blocked and state["anchor"] is None and sid in model_ids(self.cfg):
                message = ("Skipped: the first model panel did not complete; retry so "
                           "every panel uses one consistent model")
            if message:
                record.update(status="failed", error=message, attempts=0, at=utc_now())
                failed += 1
                self.save_manifest(asin, manifest)
                self._event("slot_complete", asin=asin, slot_id=sid, status="failed", error=message)
                continue

            destination = safe_child(self.asin_dir(asin), "generated", item["target_file"])
            record.update(status="generating", at=utc_now())
            self.save_manifest(asin, manifest)
            self._event("slot_start", asin=asin, slot_id=sid)
            last_error, attempt = None, 0
            for attempt in range(1, retries + 2):
                try:
                    if attempt > 1:
                        human_delay(self.cfg.get(f"{provider}.slot_retry_delay_sec", [10, 20]), "slot retry")
                    self._checkpoint()
                    batch_refs = self._shot_refs(asin, sid, refs, accepted, product, state["anchor"])
                    if attempt > 1 or (index > 0 and self.cfg.get("gemini.new_chat_per_slot", False)):
                        client.restart_batch(reference_images=batch_refs)
                    else:
                        client.begin_batch(reference_images=batch_refs)
                    client.set_completed_images(accepted)
                    result = client.generate_image(prompt=self._shot_prompt(item, batch_refs, refs, state["anchor"], str(last_error) if isinstance(last_error, ShotQualityError) or getattr(last_error, "quality_rejection", False) else ""), reference_images=batch_refs,
                                                   dest=destination, dry_run=False)
                    self._accept_slot_result(asin, item, destination, result, manifest,
                                             reference_hashes, seen, accepted, client, attempt, state)
                    ok += 1
                    last_error = None
                    break
                except PipelineCancelled:
                    record.update(status="pending", error="Cancelled at a checkpoint", at=utc_now())
                    self.save_manifest(asin, manifest)
                    raise
                except Exception as exc:
                    last_error = exc
                    log.error("%s %s attempt %s: %s", asin, sid, attempt, exc)
                    if getattr(exc, "unsafe_to_retry", False):
                        stop_reason = ("Batch stopped after ambiguous provider submission; "
                                       "inspect the live chat before retrying")
                        break
                    if getattr(exc, "stops_batch", False):
                        stop_reason = f"Batch stopped: {exc}"
                        break
            if last_error is not None:
                record.update(status="failed", error=str(last_error)[:600], attempts=attempt, at=utc_now())
                failed += 1
                if state["model_required"] and state["anchor"] is None and sid in model_ids(self.cfg):
                    anchor_blocked = True
            self.save_manifest(asin, manifest)
            self._event("slot_complete", asin=asin, slot_id=sid, status=record["status"],
                        error=record.get("error", ""))

        rejected = self._visual_review(client, asin, product, pending, refs, manifest) if not stop_reason else 0
        return self._finish(asin, product, manifest, ok-rejected, failed+rejected)

    def _finish(self, asin, product, manifest, ok, failed) -> dict[str, int]:
        complete = sum(manifest["slots"].get(s, {}).get("status") == "ok" for s in active_ids(self.cfg))
        if self.cfg.get("studio.marketplace_profile"):
            status = "generated" if ok and not failed else "partial" if ok else "failed"
        else:
            status = "generated" if complete == len(active_ids(self.cfg)) else "partial" if complete else "failed"
        manifest["stages"]["generate"] = {"status": status, "ok": complete, "failed": failed, "at": utc_now()}
        self.report(asin, product, manifest, status, f"{failed} requested slot(s) failed" if failed else "")
        self._write_index(asin, manifest)
        self._event("asin_failed" if failed else "asin_complete", asin=asin, status=status,
                    slots_ok=ok, slots_failed=failed)
        return {"ok": int(failed == 0 and ok > 0), "failed": int(failed > 0),
                "slots_ok": ok, "slots_failed": failed}

    def _write_index(self, asin: str, manifest: dict[str, Any]) -> None:
        write_bundle_index(self.cfg, asin, manifest)

    def run(self, asins: list[str], extra_notes: str = "") -> dict[str, Any]:
        self.scrape(asins)
        # Include every requested ASIN so failed scrapes cannot disappear from totals.
        return self.generate(asins, extra_notes=extra_notes)
