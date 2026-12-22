"""Conservative pixel-based near-duplicate guard for shared catalog masters.

This is not a semantic pose classifier. It detects similar visual composition
after resizing, including re-encoding and minor changes; human review still
verifies product truth and shot direction.
"""
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps
from .utils import sha256_file


@lru_cache(maxsize=512)
def _thumbnail(path: str, digest: str) -> tuple:
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB").resize((48, 64), Image.Resampling.LANCZOS)
        pixels = tuple(image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata())
    if sha256_file(Path(path)) != digest:
        raise ValueError("Image changed during diversity validation")
    border = [pixels[y * 48 + x] for y in range(64) for x in range(48)
              if x < 2 or x >= 46 or y < 2 or y >= 62]
    background = tuple(sorted(p[c] for p in border)[len(border)//2] for c in range(3))
    foreground = tuple(max(abs(p[c] - background[c]) for c in range(3)) > 24 for p in pixels)
    return pixels, foreground


def similarity(first: Path, second: Path) -> tuple[float, float, float]:
    a, ma = _thumbnail(str(first), sha256_file(first))
    b, mb = _thumbnail(str(second), sha256_file(second))
    diffs = [sum(abs(x-y) for x, y in zip(p, q))/3 for p, q in zip(a, b)]
    union = [d for d, m, n in zip(diffs, ma, mb) if m or n]
    intersection = sum(m and n for m, n in zip(ma, mb))
    return sum(diffs)/len(diffs), sum(union)/len(union) if union else 255.0, intersection/max(1, len(union))


def near_duplicate(first: Path, second: Path) -> bool:
    overall, subject, overlap = similarity(first, second)
    # Do not infer semantic sameness from background alone; require matching
    # foreground occupancy and colours, or almost identical complete pixels.
    return overall <= 3.0 or (overall <= 16 and subject <= 36 and overlap >= .84)
