"""Read-only source and generation proof shared by API, CLI, and cleanup.

No browser, tracker, server, or planning process is constructed by these checks.
The pure pipeline digest functions are imported lazily to avoid import cycles.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .config import Config
from .prompt_gallery import SLOT_IDS
from .utils import image_fingerprint, read_json, safe_child, validate_asin

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


@lru_cache(maxsize=2048)
def _reference_hash(path: str, size: int, modified: int, changed: int, min_pixels: int) -> str:
    from PIL import Image
    with Image.open(path) as image:
        image.load()
        if min(image.size) < min_pixels:
            raise ValueError("Source reference is too small")
    return image_fingerprint(path)


def _file_stamp(path: Path) -> tuple:
    info = path.stat() if path.is_file() else None
    return (str(path), info.st_size, info.st_mtime_ns, info.st_ctime_ns) if info else (str(path), None)


@lru_cache(maxsize=4096)
def _expected_digest(config_json: str, template_stamp: tuple, gallery_stamp: tuple,
                     prompt: str, refs: tuple[str, ...], include_watermark: bool) -> str:
    from .pipeline import compute_input_digest
    return compute_input_digest(Config(json.loads(config_json)), {"prompt": prompt}, list(refs),
                                include_watermark=include_watermark)


def current_proof(cfg: Config, asin: str, manifest: dict, *,
                  include_watermark: bool = True) -> tuple[bool, dict[str, str]]:
    """Check current product, reference, prompt, and settings lineage without writes.

    With include_watermark=False, expected digests bind generation independently
    of the later cleanup settings. Only a persisted matching generation_digest
    can authorize rebasing cleanup configuration after a successful clean.
    """
    from .pipeline import compute_source_digest
    try:
        asin = validate_asin(asin)
        directory = cfg.asin_dir(asin)
        if not isinstance(manifest, dict) or not manifest.get("source_digest"):
            return False, {}
        product_path = directory / "product.json"
        if product_path.is_symlink():
            return False, {}
        product = read_json(safe_child(directory, "product.json"), {})
        if (not isinstance(product, dict) or product.get("asin") != asin
                or product.get("scrape_status") != "ok"
                or manifest.get("stages", {}).get("scrape", {}).get("status") == "failed"):
            return False, {}
        references = safe_child(directory, "base_images")
        if not references.is_dir():
            return False, {}
        hashes = []
        for path in sorted(references.iterdir()):
            if path.name.startswith(".") or path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file():
                continue
            safe_child(references, path.name)
            info = path.stat()
            hashes.append(_reference_hash(str(path), info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                                          int(cfg.get("amazon.min_image_px", 500))))
        if not hashes or compute_source_digest(product, hashes) != manifest["source_digest"]:
            return False, {}
        original_prompt_path = directory / "prompts" / "prompts.json"
        if original_prompt_path.is_symlink():
            return False, {}
        saved = read_json(safe_child(directory, "prompts", "prompts.json"), {})
        if not isinstance(saved, dict) or saved.get("asin") != asin:
            return True, {}
        template = cfg.resolve(cfg.get("studio.templates", "prompts/aiie_studio.yaml"))
        gallery = cfg.resolve(cfg.get("gallery.path", "DOCUMENTATION/all_prompts_compilation.json"))
        contract = {"studio": cfg.get("studio", {}), "casting": cfg.get("casting", {}),
                    "watermark": cfg.get("watermark", {}), "gallery": cfg.get("gallery", {}),
                    "gemini": {"image_check": cfg.get("gemini.image_check", {})}}
        config_json = json.dumps(contract, sort_keys=True)
        template_stamp = _file_stamp(template)
        gallery_stamp = _file_stamp(gallery) if cfg.get("gallery.enabled", True) else ()
        expected = {item["slot_id"]: _expected_digest(config_json, template_stamp, gallery_stamp,
                                                     item["prompt"], tuple(hashes), include_watermark)
                    for item in saved.get("slots", []) if isinstance(item, dict)
                    and item.get("slot_id") in SLOT_IDS and isinstance(item.get("prompt"), str)}
        return True, expected
    except (OSError, ValueError, TypeError, AttributeError):
        return False, {}
