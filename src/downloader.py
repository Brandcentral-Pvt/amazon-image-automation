"""Download + validate base images from Amazon's CDN."""
from __future__ import annotations

import re
import os
import shutil
import tempfile
from urllib.parse import urlsplit, urljoin
from pathlib import Path

import requests

from .config import Config
from .scraper import hires_candidates
from .utils import ensure_dir, human_size, image_fingerprint, log

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _image_size(path: Path) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(path) as im:
            im.load()
            return im.size
    except Exception:  # noqa: BLE001
        return (0, 0)


def _check_image(path: Path, min_px: int) -> tuple[bool, int, int]:
    """(ok, w, h) - an image PIL cannot decode reports (0, 0) and must be REJECTED,
    not accepted (a falsy 0 width used to slip through the size check)."""
    w, h = _image_size(path)
    if not w or not h or w < min_px or h < min_px:
        return False, w, h
    return True, w, h


def _allowed_image_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and (host == "m.media-amazon.com" or host.endswith(".media-amazon.com")
                 or host.endswith(".ssl-images-amazon.com")))


def _fetch(session: requests.Session, url: str, dest: Path, timeout: int = 30) -> bool:
    """Bounded CDN download, including validation of redirect destinations."""
    limit = 30 * 1024 * 1024
    try:
        for _ in range(4):
            if not _allowed_image_url(url):
                log.warning("Rejected non-Amazon image URL")
                return False
            with session.get(url, timeout=timeout, stream=True, allow_redirects=False,
                             headers={"User-Agent": UA, "Referer": "https://www.amazon.in/"}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers.get("Location", ""))
                    continue
                if response.status_code != 200 or not response.headers.get("Content-Type", "").lower().startswith("image/"):
                    log.debug("Amazon CDN image rejected (HTTP %d, content-type %r)",
                              response.status_code, response.headers.get("Content-Type", "")[:50])
                    return False
                total = 0
                with dest.open("wb") as stream:
                    for chunk in response.iter_content(65536):
                        total += len(chunk)
                        if total > limit:
                            raise ValueError("Image exceeds the 30 MB download limit")
                        stream.write(chunk)
                return total > 0
        return False
    except (requests.RequestException, OSError, ValueError) as exc:
        log.debug("Image fetch failed: %s", exc)
        dest.unlink(missing_ok=True)
        return False


def download_base_images(product, asin_dir: Path, cfg: Config) -> list[Path]:
    """Publish a fully decoded gallery in one swap; retain old refs if refresh fails."""
    from PIL import Image, ImageOps

    asin_dir = ensure_dir(asin_dir)
    out_dir = asin_dir / "base_images"
    if not cfg.get("output.keep_base_images", True):
        return []
    minimum = int(cfg.get("amazon.min_image_px", 500))
    maximum = int(cfg.get("amazon.max_gallery_images", 12))
    if maximum <= 0:
        raise ValueError("amazon.max_gallery_images must be positive")
    hashes: set[str] = set()
    names: list[str] = []
    with tempfile.TemporaryDirectory(prefix=".base_images_", dir=asin_dir) as workspace:
        staging = Path(workspace) / "gallery"
        staging.mkdir()
        with requests.Session() as session:
            total_items = len(product.image_urls)
            for item_number, url in enumerate(product.image_urls, start=1):
                received = False
                fetch_failures = invalid_files = undersized = 0
                candidates = hires_candidates(url)
                for candidate in candidates:
                    temporary = Path(workspace) / "download.tmp"
                    temporary.unlink(missing_ok=True)
                    if not _fetch(session, candidate, temporary):
                        fetch_failures += 1
                        continue
                    valid, width, height = _check_image(temporary, minimum)
                    if not valid:
                        if not width or not height:
                            invalid_files += 1
                        else:
                            undersized += 1
                        temporary.unlink(missing_ok=True)
                        continue
                    digest = image_fingerprint(temporary)
                    if digest in hashes:
                        received = True
                        break
                    name = f"{len(names) + 1:02d}.jpg"
                    target = staging / name
                    with Image.open(temporary) as image:
                        ImageOps.exif_transpose(image).convert("RGB").save(target, "JPEG", quality=97)
                    hashes.add(digest)
                    names.append(name)
                    log.info("Base image %s (%dx%d, %s)", name, width, height,
                             human_size(target.stat().st_size))
                    received = True
                    break
                if not received:
                    log.warning(
                        "Gallery item %d/%d: no validated source after %d candidates "
                        "(download failures=%d, invalid images=%d, undersized=%d)",
                        item_number, total_items, len(candidates),
                        fetch_failures, invalid_files, undersized,
                    )
                if len(names) >= maximum:
                    break
        if not names:
            log.warning("%s: refresh produced no valid source images; previous gallery was preserved", product.asin)
            return []
        backup = Path(workspace) / "previous"
        previous = out_dir.exists()
        if previous:
            os.replace(out_dir, backup)
        try:
            os.replace(staging, out_dir)
        except BaseException:
            if previous:
                os.replace(backup, out_dir)
            raise
        if backup.exists():
            shutil.rmtree(backup)
    log.info("%s: %d validated source images published", product.asin, len(names))
    if len(names) < len(product.image_urls):
        log.warning(
            "%s: incomplete gallery (%d unique validated images from %d candidate gallery items). "
            "Inspect the Amazon listing and the per-item CDN/size warnings.",
            product.asin, len(names), len(product.image_urls),
        )
    return [out_dir / name for name in names]


def clean_filename(name: str, max_len: int = 80) -> str:
    name = re.sub(r"[^\w.\- ]", "", name).strip().replace(" ", "_")
    return name[:max_len]
