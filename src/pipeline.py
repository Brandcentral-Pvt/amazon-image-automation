"""Website-provider orchestration with verified resume and durable per-slot state."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .backends import get_driver, image_check_cfg, provider_name
from .casting import CAST_VERSION, MODEL_SLOT_IDS, local_casting
from .downloader import download_base_images
from .models import ProductData
from .product_brief import BRIEF_VERSION, product_brief
from .prompt_gallery import GALLERY_VERSION, SLOT_IDS
from .prompts import PROMPT_VERSION, build_bundle
from .tracker import build_tracker
from .utils import (aspect_targets, atomic_write_bytes, ensure_dir, human_delay,
                    image_fingerprint, iter_real_files, log, operation_lock,
                    read_json, safe_child, sha256_file, utc_now, validate_asin,
                    verify_generated_image, write_json)
from .wm_clean import clean_generated_image
from .api_fetcher import fetch_products_via_api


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
    data = {"version": PROMPT_VERSION, "cast_version": CAST_VERSION, "gallery_version": GALLERY_VERSION,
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
    for sid in SLOT_IDS:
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
        self.tracker = build_tracker(cfg)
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
        manifest.update(asin=asin, provider=provider_name(self.cfg), expected_slots=list(SLOT_IDS))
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
        slots_done = sum(manifest.get("slots", {}).get(s, {}).get("status") == "ok" for s in SLOT_IDS)
        job = {"asin": asin, "status": status,
               "product_title": (product.title if product else manifest.get("product", {}).get("title", ""))[:250],
               "brand": product.brand if product else manifest.get("product", {}).get("brand", ""),
               "base_images_found": len(self._reference_files(asin, validate=False)),
               "slots_done": f"{slots_done}/8", "bundle_path": str(self.asin_dir(asin)),
               "error": error[:400], "updated_at": utc_now()}
        self.save_manifest(asin, manifest)
        try:
            self.tracker.upsert(job)
        except Exception as exc:
            log.warning("Tracker update failed for %s: %s", asin, exc)

    def _reference_files(self, asin: str, validate: bool = True) -> list[Path]:
        from PIL import Image
        directory = safe_child(self.asin_dir(asin), "base_images")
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

        # Try API-based fetching first
        try:
            log.info("Fetching %d ASINs via API (PA-API/SP-API)", len(asins))
            api_products = fetch_products_via_api(asins, self.cfg)
            for asin, product in api_products.items():
                products[asin] = product
                log.info("%s: fetched via API (%s)", asin, "ok" if product.scrape_status == "ok" else product.scrape_status)
        except Exception as exc:
            log.warning("API fetch failed: %s", exc)

        # Identify ASINs that need scraping fallback
        api_fetched = set(products.keys())
        remaining_asins = [asin for asin in asins if asin not in api_fetched]

        # Scrape remaining ASINs
        if remaining_asins:
            log.info("Falling back to scraping for %d ASINs", len(remaining_asins))
            with operation_lock(self.cfg):
                for asin in remaining_asins:
                    self._checkpoint()
                    self._event("asin_start", asin=asin, stage="scrape")
                    product = None
                    try:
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
                        # Until prompts and all reference digests are revalidated, a new scrape
                        # must not leave previous assets marked current or approved.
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
        order = ([preferred] if preferred in MODEL_SLOT_IDS else []) + [
            sid for sid in MODEL_SLOT_IDS if sid != preferred]
        for sid in order:
            slot = manifest.get("slots", {}).get(sid, {})
            if slot.get("status") != "ok":
                continue
            try:
                path = safe_child(self.asin_dir(asin), slot.get("file", ""))
            except (TypeError, ValueError):
                continue
            if path.is_file():
                return {"slot_id": sid, "path": path, "file": slot.get("file", ""),
                        "sha256": slot.get("file_sha256")}
        return None

    def _ensure_plan(self, asin: str, product: ProductData, refs: list[Path],
                     extra_notes: str) -> dict[str, Any] | None:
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
        path = planning.plan_path(self.asin_dir(asin), provider=provider)
        cached = planning.load_plan(path, asin, digest, provider=provider)
        if cached:
            log.info("%s: reusing %s prompt plan", asin, provider.capitalize())
            return cached
        driver_class = get_driver(self.cfg)
        if not getattr(driver_class, "supports_planning", False):
            return None
        casting = local_casting(product, self.cfg, extra_notes)
        brief = product_brief(product, casting, self.cfg)
        request = planning.build_plan_request(product, casting, brief, self.cfg,
                                              extra_notes)
        # The driver rejects more attachments than the provider limit, which
        # used to turn every larger gallery into a silent local fallback.
        limit = int(self.cfg.get(f"{provider}.max_reference_images", 6))
        plan_refs = refs[:limit]
        if len(plan_refs) < len(refs):
            log.info("%s: planning with the first %d of %d references (%s.max_reference_images)",
                     asin, len(plan_refs), len(refs), provider)
        self._event("planning_start", asin=asin, provider=provider)
        try:
            with driver_class(self.cfg, headless=self.cfg.get("browser.headless", False)) as planner:
                text = planner.plan_prompts(request, plan_refs)
            plan = planning.create_plan(text, asin=asin, input_digest=digest,
                                        model_required=casting["model_required"],
                                        provider=provider)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            planning.log_plan_fallback(asin, exc, provider=provider)
            self._event("planning_fallback", asin=asin, provider=provider,
                        error=str(exc)[:600])
            return None
        planning.save_plan(path, plan)
        log.info("%s: %s prompt plan saved", asin, provider.capitalize())
        self._event("planning_complete", asin=asin, provider=provider)
        return plan

    def generate(self, asins: list[str], only_slots: list[str] | None = None,
                 extra_notes: str = "", user_id: str | None = None) -> dict[str, Any]:
        asins = self._asins(asins)
        selected = list(SLOT_IDS) if only_slots is None else list(dict.fromkeys(only_slots))
        if not selected or any(s not in SLOT_IDS for s in selected):
            raise ValueError("only_slots must contain one or more canonical slot IDs")
        if user_id:
            self.user_id = user_id
        stats = {"ok": 0, "failed": 0, "slots_ok": 0, "slots_failed": 0}
        self._event("plan", asins=asins, slots_total=len(selected) * len(asins),
                    user_id=self.user_id)
        with operation_lock(self.cfg, user_id=self.user_id):
            for asin in asins:
                self._checkpoint()
                self._event("asin_start", asin=asin, stage="generate")
                product = None
                prepared = False
                try:
                    data = read_json(safe_child(self.asin_dir(asin), "product.json"))
                    if not data:
                        raise ValueError("Missing or corrupt product.json; scrape this ASIN first")
                    product = ProductData.from_dict(data)
                    if validate_asin(product.asin) != asin:
                        raise ValueError("Stored product ASIN does not match its directory")
                    if product.scrape_status != "ok":
                        raise ValueError(product.scrape_error or "The current product scrape was unsuccessful")
                    refs = self._reference_files(asin)
                    plan = self._ensure_plan(asin, product, refs, extra_notes)
                    bundle, _ = build_bundle(product, self.asin_dir(asin), self.cfg,
                                             extra_notes=extra_notes, plan=plan)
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
        selected = set(SLOT_IDS if only_slots is None else only_slots)
        manifest = self.load_manifest(asin)
        manifest["product"] = product.to_dict()
        fingerprints = [image_fingerprint(p) for p in refs]
        manifest["source_digest"] = compute_source_digest(product, fingerprints)
        reference_hashes, seen = set(fingerprints), set()
        accepted, pending = [], []
        cached = 0
        for item in bundle:
            sid = item["slot_id"]
            item = {**item, "input_digest": self._input_digest(item, fingerprints),
                    "generation_digest": compute_input_digest(self.cfg, item, fingerprints, include_watermark=False)}
            destination = safe_child(gen_dir, item["target_file"])
            previous = manifest["slots"].get(sid, {})
            force_this = self.force and sid in selected
            check = None
            valid = False
            if destination.is_file() and not force_this:
                check = self._gate(destination, reference_hashes, seen)
                if check["ok"]:
                    recorded_sha = previous.get("file_sha256")
                    digest_ok = previous.get("input_digest") in (None, item["input_digest"])
                    file_ok = previous.get("file") in (None, f"generated/{item['target_file']}")
                    status_ok = previous.get("status") in (None, "ok", "pending")
                    sha_ok = recorded_sha is None or recorded_sha == check["sha256"]
                    valid = digest_ok and file_ok and status_ok and sha_ok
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
            manifest["slots"][sid] = {"status": "pending" if sid in selected else "stale",
                                     "review_status": "pending", "input_digest": item["input_digest"],
                                     "generation_digest": item["generation_digest"],
                                     "file": f"generated/{item['target_file']}"}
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
            return self._finish(asin, product, manifest, cached, 0)
        if client is None:
            driver_class = get_driver(self.cfg)
            with driver_class(self.cfg, headless=self.cfg.get("browser.headless", False),
                              user_id=user_id) as generator:
                return self._run_pending(generator, asin, product, pending, refs, manifest,
                                         accepted, reference_hashes, seen, cached, state)
        return self._run_pending(client, asin, product, pending, refs, manifest,
                                 accepted, reference_hashes, seen, cached, state)

    def _batch_refs(self, refs: list[Path], accepted: list[Path], product: ProductData,
                    anchor: dict[str, Any] | None = None) -> list[Path]:
        provider = provider_name(self.cfg)
        limit = int(self.cfg.get(f"{provider}.max_reference_images", 6))
        model_required = bool(local_casting(product, self.cfg)["model_required"])
        # The established model panel is the identity anchor. For hard goods the
        # earliest accepted panel still anchors product appearance across restarts.
        continuation = anchor.get("path") if anchor else None
        if continuation is None and not model_required and accepted:
            continuation = accepted[0]
        # At least one original photograph is always retained as product ground truth.
        if continuation is not None and limit >= 2:
            return [*refs[:limit - 1], continuation]
        if continuation is not None and model_required:
            raise ValueError("At least two reference attachments are required to preserve the established model across a fresh chat")
        return refs[:limit]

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
            raise ValueError(f"Final image check failed: {check['reason']}")
        record = manifest["slots"][sid]
        record.update(status="ok", file=f"generated/{item['target_file']}",
                      file_sha256=check["sha256"], image_fingerprint=check["fingerprint"],
                      watermark=watermark, attempts=attempt, at=utc_now(), review_status="pending")
        record.pop("error", None)
        record.pop("review", None)
        seen.add(check["fingerprint"])
        accepted.append(saved)
        if (state is not None and state.get("model_required") and state.get("anchor") is None
                and sid in MODEL_SLOT_IDS):
            state["anchor"] = {"slot_id": sid, "path": saved,
                               "file": f"generated/{item['target_file']}", "sha256": check["sha256"]}
            manifest["model_anchor"] = {key: state["anchor"][key]
                                        for key in ("slot_id", "file", "sha256")}
        self.save_manifest(asin, manifest)
        client.set_completed_images(accepted)

    def _run_pending_parallel(self, client, asin, product, pending, refs, manifest,
                              accepted, reference_hashes, seen, cached, state,
                              parallel_tabs: int) -> dict[str, int]:
        items_by_id = {item["slot_id"]: item for item in pending}
        destinations = {
            item["slot_id"]: safe_child(self.asin_dir(asin), "generated", item["target_file"])
            for item in pending
        }
        ok, failed = cached, 0
        client.set_completed_images(accepted)

        def make_task(item: dict) -> dict[str, Any]:
            return {
                "slot_id": item["slot_id"],
                "prompt": item["prompt"],
                "reference_images": self._batch_refs(refs, accepted, product, state["anchor"]),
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
            nonlocal failed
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
                get_refs=lambda: self._batch_refs(refs, accepted, product, state["anchor"]),
            )

        try:
            # A model cannot be consistent across tabs that started before the
            # first model panel existed. Generate one model panel alone, then
            # launch the rest with that accepted image as the identity anchor.
            anchor_first = (bool(self.cfg.get("gemini.parallel_anchor_first", True))
                            and state["model_required"] and state["anchor"] is None
                            and len(pending) > 1)
            anchor_index = (next((i for i, item in enumerate(pending)
                                  if item["slot_id"] in MODEL_SLOT_IDS), None)
                            if anchor_first else None)
            if anchor_index is not None:
                run([make_task(pending[anchor_index])], 1)
                remaining = [item for i, item in enumerate(pending) if i != anchor_index]
                if state["anchor"] is None:
                    # Never launch the other model panels without an anchor:
                    # they would each invent a different person. Leave them
                    # failed so a retry establishes one consistent model.
                    message = ("Skipped: the first model panel did not complete; retry so "
                               "every panel uses one consistent model")
                    blocked = [item for item in remaining if item["slot_id"] in MODEL_SLOT_IDS]
                    remaining = [item for item in remaining if item["slot_id"] not in MODEL_SLOT_IDS]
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
        return self._finish(asin, product, manifest, ok, failed)

    def _run_pending(self, client, asin, product, pending, refs, manifest,
                     accepted, reference_hashes, seen, cached, state) -> dict[str, int]:
        self._checkpoint()
        parallel_tabs = int(self.cfg.get("gemini.parallel_tabs", 8))

        # Group pending items by batch_group, sort groups by min order
        batch_groups = {}
        for item in pending:
            group = item.get("batch_group", "default")
            batch_groups.setdefault(group, []).append(item)

        # Sort groups by the minimum order of slots in each group
        group_order = sorted(batch_groups.items(),
                             key=lambda g: min(item["order"] for item in g[1]))

        # If parallel tabs > 1 and there are multiple items, we can still use parallel
        # but we need to process batch groups sequentially for consistency
        use_parallel = parallel_tabs > 1 and hasattr(client, "generate_parallel")

        retries = int(self.cfg.get("gemini.slot_retries", 2))
        ok, failed, stop_reason = cached, 0, ""
        anchor_blocked = False

        for group_name, group_items in group_order:
            if stop_reason:
                # Stop all remaining groups
                for item in group_items:
                    record = manifest["slots"][item["slot_id"]]
                    record.update(status="failed", error=stop_reason, attempts=0, at=utc_now())
                    failed += 1
                    self._event("slot_complete", asin=asin, slot_id=item["slot_id"],
                                status="failed", error=stop_reason)
                self.save_manifest(asin, manifest)
                break

            # Sort items within group by order
            group_items.sort(key=lambda x: x["order"])

            # If parallel and group has multiple items, use parallel generation
            if use_parallel and len(group_items) > 1:
                group_ok, group_failed, group_stop = self._run_pending_batch_parallel(
                    client, asin, product, group_items, refs, manifest,
                    accepted, reference_hashes, seen, ok, failed, stop_reason,
                    state, parallel_tabs, group_name)
                ok, failed, stop_reason = group_ok, group_failed, group_stop
                if state["anchor"] is not None:
                    anchor_blocked = False  # anchor established, no longer blocked
            else:
                # Sequential processing within the batch group
                for index, item in enumerate(group_items):
                    self._checkpoint()
                    sid = item["slot_id"]
                    if anchor_blocked and sid in MODEL_SLOT_IDS:
                        message = ("Skipped: the first model panel did not complete; retry so "
                                   "every panel uses one consistent model")
                        manifest["slots"][sid].update(status="failed", error=message,
                                                      attempts=0, at=utc_now())
                        failed += 1
                        self.save_manifest(asin, manifest)
                        self._event("slot_complete", asin=asin, slot_id=sid,
                                    status="failed", error=message)
                        continue
                    destination = safe_child(self.asin_dir(asin), "generated", item["target_file"])
                    record = manifest["slots"][sid]
                    record.update(status="generating", at=utc_now())
                    self.save_manifest(asin, manifest)
                    self._event("slot_start", asin=asin, slot_id=sid)
                    last_error, attempt = None, 0
                    restarted = False
                    batch_refs = self._batch_refs(refs, accepted, product, state["anchor"])
                    client.begin_batch(reference_images=batch_refs)
                    client.set_completed_images(accepted)
                    if stop_reason:
                        last_error = RuntimeError(stop_reason)
                    else:
                        for attempt in range(1, retries + 2):
                            try:
                                self._checkpoint()
                                if (attempt == 1 and index > 0 and not restarted
                                        and self.cfg.get("gemini.new_chat_per_slot", False)):
                                    batch_refs = self._batch_refs(refs, accepted, product, state["anchor"])
                                    client.restart_batch(reference_images=batch_refs)
                                    client.set_completed_images(accepted)
                                    restarted = True
                                if attempt > 1:
                                    human_delay(self.cfg.get("gemini.slot_retry_delay_sec", [10, 20]), "slot retry")
                                    self._checkpoint()
                                    batch_refs = self._batch_refs(refs, accepted, product, state["anchor"])
                                    client.restart_batch(reference_images=batch_refs)
                                    client.set_completed_images(accepted)
                                    restarted = True
                                result = client.generate_image(prompt=item["prompt"], reference_images=batch_refs,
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
                                    stop_reason = ("Batch stopped after ambiguous Gemini submission; "
                                                   "inspect the live chat before retrying")
                                    break
                                if getattr(exc, "stops_batch", False):
                                    stop_reason = f"Batch stopped: {exc}"
                                    break
                    if last_error is not None:
                        record.update(status="failed", error=str(last_error)[:600], attempts=attempt, at=utc_now())
                        failed += 1
                    if state["model_required"] and state["anchor"] is None and sid in MODEL_SLOT_IDS:
                        anchor_blocked = True
                    else:
                        anchor_blocked = False
                    self.save_manifest(asin, manifest)
                    self._event("slot_complete", asin=asin, slot_id=sid, status=record["status"],
                                error=record.get("error", ""))

        return self._finish(asin, product, manifest, ok, failed)

    def _run_pending_batch_parallel(self, client, asin, product, group_items, refs, manifest,
                                    accepted, reference_hashes, seen, ok, failed, stop_reason,
                                    state, parallel_tabs: int, group_name: str) -> tuple[int, int, str]:
        """Run a batch group in parallel, handling anchor-first logic."""
        items_by_id = {item["slot_id"]: item for item in group_items}
        destinations = {
            item["slot_id"]: safe_child(self.asin_dir(asin), "generated", item["target_file"])
            for item in group_items
        }
        client.set_completed_images(accepted)

        def make_task(item: dict) -> dict[str, Any]:
            return {
                "slot_id": item["slot_id"],
                "prompt": item["prompt"],
                "reference_images": self._batch_refs(refs, accepted, product, state["anchor"]),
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
            manifest["slots"][sid].update(status="failed", error=str(exc)[:600],
                                          attempts=attempt, at=utc_now())
            self.save_manifest(asin, manifest)
            failed += 1
            self._event("slot_complete", asin=asin, slot_id=sid, status="failed",
                        error=manifest["slots"][sid]["error"])
            if getattr(exc, "stops_batch", False):
                stop_reason = f"Batch stopped: {exc}"

        def run(tasks: list[dict[str, Any]], tabs: int) -> None:
            client.generate_parallel(
                tasks,
                parallel_tabs=tabs,
                on_slot_start=on_start,
                on_slot_success=on_success,
                on_slot_error=on_error,
                check_control=self._checkpoint,
                get_refs=lambda: self._batch_refs(refs, accepted, product, state["anchor"]),
            )

        try:
            # Anchor-first logic for model panels in this batch group
            anchor_first = (bool(self.cfg.get("gemini.parallel_anchor_first", True))
                            and state["model_required"] and state["anchor"] is None
                            and len(group_items) > 1)
            anchor_index = (next((i for i, item in enumerate(group_items)
                                  if item["slot_id"] in MODEL_SLOT_IDS), None)
                            if anchor_first else None)
            if anchor_index is not None:
                run([make_task(group_items[anchor_index])], 1)
                remaining = [item for i, item in enumerate(group_items) if i != anchor_index]
                if state["anchor"] is None:
                    # Never launch other model panels without anchor
                    message = ("Skipped: the first model panel did not complete; retry so "
                               "every panel uses one consistent model")
                    blocked = [item for item in remaining if item["slot_id"] in MODEL_SLOT_IDS]
                    remaining = [item for item in remaining if item["slot_id"] not in MODEL_SLOT_IDS]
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
                run([make_task(item) for item in group_items], parallel_tabs)
        except PipelineCancelled:
            for sid in items_by_id:
                slot = manifest["slots"].get(sid, {})
                if slot.get("status") == "generating":
                    slot.update(status="pending", error="Cancelled at a checkpoint", at=utc_now())
            self.save_manifest(asin, manifest)
            raise

        return ok, failed, stop_reason

    def _finish(self, asin, product, manifest, ok, failed) -> dict[str, int]:
        complete = sum(manifest["slots"].get(s, {}).get("status") == "ok" for s in SLOT_IDS)
        status = "generated" if complete == 8 else "partial" if complete else "failed"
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
