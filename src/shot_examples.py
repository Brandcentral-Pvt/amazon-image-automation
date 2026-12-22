"""Seller/ASIN/shot-scoped composition references, separate from product evidence."""
from __future__ import annotations

import base64
import hashlib
import io
import re
from pathlib import Path

from PIL import Image, ImageOps

from .utils import direct_child, atomic_write_bytes, sha256_file

MAX_EXAMPLES = 3
MAX_BYTES = 5 * 1024 * 1024
ID = re.compile(r"^[a-f0-9]{64}$")


def directory(cfg, asin: str, shot: str) -> Path:
    if not re.fullmatch(r"shot_[a-z0-9_]{1,48}", shot):
        raise ValueError("Invalid shot ID.")
    return direct_child(direct_child(cfg.source_asin_dir(asin), "shot_examples"), shot)


def paths(cfg, asin: str, shot: str) -> list[Path]:
    root = directory(cfg, asin, shot)
    if not root.is_dir():
        return []
    return [direct_child(root, path.name) for path in sorted(root.iterdir())
            if path.is_file() and ID.fullmatch(path.stem) and path.suffix == ".jpg"]


def digest(cfg, asin: str, shot: str) -> str:
    return hashlib.sha256("|".join(sha256_file(p) for p in paths(cfg, asin, shot)).encode()).hexdigest()


def describe(cfg, asin: str, shot: str) -> list[dict]:
    return [{"id": path.stem, "bytes": path.stat().st_size} for path in paths(cfg, asin, shot)]


def upload(cfg, asin: str, shot: str, encoded: str) -> list[dict]:
    try:
        raw = base64.b64decode(encoded, validate=True)
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError("Example must be at most 5 MB.")
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"} or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Upload a single JPEG, PNG or WebP image.")
            if min(image.size) < 128 or max(image.size) > 8192 or image.width * image.height > 24_000_000:
                raise ValueError("Example dimensions must be 128–8192 px, at most 24 megapixels.")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, "JPEG", quality=90)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid example image: " + str(exc)) from exc
    payload = output.getvalue()
    name = hashlib.sha256(payload).hexdigest() + ".jpg"
    root = directory(cfg, asin, shot)
    target = direct_child(root, name)
    if not target.exists():
        if len(paths(cfg, asin, shot)) >= MAX_EXAMPLES:
            raise ValueError("Maximum three reference examples per shot.")
        atomic_write_bytes(target, payload)
    return describe(cfg, asin, shot)


def remove(cfg, asin: str, shot: str, example_id: str) -> list[dict]:
    if not ID.fullmatch(example_id):
        raise ValueError("Invalid example ID.")
    direct_child(directory(cfg, asin, shot), example_id + ".jpg").unlink(missing_ok=True)
    return describe(cfg, asin, shot)
