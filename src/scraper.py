"""Amazon product scraper (Playwright).

Pulls product data + the full hi-res image gallery for one ASIN.
Everything is defensive: one missing selector must not fail the whole job.
"""
from __future__ import annotations

import ast
import datetime as dt
import json
import re
import time
from typing import Any

from .config import Config
from .models import ProductData
from .utils import human_delay, log
from .browser import launch_context

HIRES_SIZE = 2000          # try _SL2000_ first, then standard ladder
HIRES_LADDER = [2000, 1500, 1200, 1000]


class BlockedError(RuntimeError):
    """Amazon served a captcha / robot page."""


# --------------------------------------------------------------------- urls
_IMG_RE = re.compile(
    r"^(https://(?:(?:[A-Za-z0-9-]+\.)?media-amazon\.com|"
    r"(?:[A-Za-z0-9-]+\.)?ssl-images-amazon\.com)/images/I/"
    r"[A-Za-z0-9+\-_]+)(?:\._?[A-Za-z0-9_,\-]+_)?\.(jpg|jpeg|png|webp)$",
    re.I,
)

_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


def validate_asin(asin: str) -> str:
    """Normalise and validate a 10-character ASIN. Raises ValueError if invalid."""
    if not asin or not asin.strip():
        raise ValueError("ASIN must not be empty")
    cleaned = asin.strip().upper()
    if not _ASIN_RE.match(cleaned):
        raise ValueError(
            f"invalid ASIN: {asin!r} (must be 10 alphanumeric characters, e.g. B0DEMO1234)"
        )
    return cleaned


def canonical_image_url(url: str) -> str:
    """Strip Amazon's varying resize modifier from an image URL.

    Every gallery item uses a different modifier (._SY741_, ._SL1500_,
    ._AC_UY218_, ...), so the suffix must be removed structurally rather than
    replacing one known value.
    """
    cleaned = url.strip().split(" ", 1)[0]
    match = _IMG_RE.fullmatch(cleaned)
    if not match:
        return cleaned
    return f"{match.group(1)}.{match.group(2).lower()}"


def hires_candidates(url: str) -> list[str]:
    """Prefer canonical full-size Amazon images; fall back to safe CDN variants.

    Older image galleries use ssl-images-amazon.com and thumbnail modifiers,
    which must be stripped before requesting their full-size originals.
    """
    if not url:
        return []
    url = url.strip().split(" ", 1)[0]
    match = _IMG_RE.fullmatch(url)
    if not match:
        return [url]
    base, ext = match.group(1), match.group(2).lower()
    options = [
        canonical_image_url(url),
        f"{base}._SL2000_.{ext}",
        f"{base}._AC_SL2000_.{ext}",
        f"{base}._SL1500_.{ext}",
        f"{base}._AC_SL1500_.{ext}",
        f"{base}._SX1500_.{ext}",
        url,
    ]
    return list(dict.fromkeys(options))


_GALLERY_INITIAL_RE = re.compile(
    r"(?:['\"]colorImages['\"]|colorImages)\s*:\s*\{\s*"
    r"(?:['\"]initial['\"]|initial)\s*:\s*"
)
_PARSE_JSON_RE = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*parseJSON\s*\(\s*")


def _js_string_end(script: str, start: int) -> int:
    """Find a JS string's closing quote without evaluating any page code."""
    quote = script[start]
    index = start + 1
    while index < len(script):
        if script[index] == "\\":
            index += 2
            continue
        if script[index] == quote:
            return index
        index += 1
    return -1


def _amazon_gallery_url(value: Any) -> str | None:
    if not isinstance(value, str) or "/images/I/" not in value:
        return None
    if "media-amazon.com/" in value or "ssl-images-amazon.com/" in value:
        return value
    return None


def _gallery_entry_url(entry: dict[str, Any]) -> str | None:
    """Select one real gallery asset, not its independently generated thumbnail."""
    if str(entry.get("variant") or "").upper().startswith("VIDEO"):
        return None
    main = entry.get("main")
    best_main = None
    if isinstance(main, dict) and main:
        def main_area(url: str) -> int:
            try:
                width, height = main[url][:2]
                return int(width) * int(height)
            except (TypeError, ValueError, IndexError):
                return 0
        best_main = max(main, key=main_area)
    for value in (entry.get("hiRes"), best_main, entry.get("large"),
                  entry.get("thumb"), entry.get("lowRes")):
        url = _amazon_gallery_url(value)
        if url:
            return url
    return None


def embedded_gallery_images(scripts: list[str]) -> list[str]:
    """Read ImageBlockATF's current-colour gallery, including parseJSON wrappers.

    Amazon often uses different image IDs for 38x50 thumbnails and their original
    photos, so removing thumbnail modifiers cannot recover the full-size gallery.
    """
    images: list[str] = []
    seen: set[str] = set()
    decoder = json.JSONDecoder()
    for script in scripts:
        if not isinstance(script, str) or "colorImages" not in script:
            continue
        for match in _GALLERY_INITIAL_RE.finditer(script):
            start = match.end()
            wrapper = _PARSE_JSON_RE.match(script, start)
            if wrapper:
                start = wrapper.end()
            try:
                if start < len(script) and script[start] in "'\"":
                    end = _js_string_end(script, start)
                    if end < 0:
                        continue
                    entries = json.loads(ast.literal_eval(script[start:end + 1]))
                else:
                    entries, _ = decoder.raw_decode(script, start)
            except (ValueError, TypeError, SyntaxError):
                continue
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                url = _gallery_entry_url(entry)
                if url and url not in seen:
                    seen.add(url)
                    images.append(url)
    return images


# --------------------------------------------------------------------- js extractors
_JS_EXTRACT = r"""
() => {
  const txt = (sel) => {
    const el = document.querySelector(sel);
    return el ? (el.innerText || el.textContent || '').trim() : '';
  };
  const all = (sel) => Array.from(document.querySelectorAll(sel));

  // ---- title / brand / misc
  const out = {
    title: txt('#productTitle'),
    brand: txt('#bylineInfo') || txt('#brand'),
    price: txt('.a-price .a-offscreen') || txt('#priceblock_ourprice') || txt('#corePrice_feature_div .a-offscreen'),
    rating: txt('#acrPopover') ? (document.querySelector('#acrPopover').getAttribute('title') || '') : '',
    reviews: txt('#acrCustomerReviewText'),
    availability: txt('#availability'),
    category: all('#wayfinding-breadcrumbs_feature_div li a').map(a => a.innerText.trim()).join(' > '),
    bullets: all('#feature-bullets li span.a-list-item').map(e => e.innerText.trim()).filter(Boolean),
    aplus: txt('#aplus'),
  };
  if (!out.brand) {
    const byline = all('#bylineInfo').map(e => e.innerText.trim()).join(' ');
    out.brand = byline;
  }

  // ---- attributes (tech spec tables + detail bullets)
  const attrs = {};
  all('#productDetails_techSpec_section_1 tr, #productDetails_detailBullets_sections1 tr, #productOverview_feature_div tr')
    .forEach(tr => {
      const th = tr.querySelector('th, td.a-span3, td.label');
      const td = tr.querySelector('td.a-span9, td.value, td:last-child');
      if (th && td) {
        const k = (th.innerText || '').trim().replace(/\s+/g, ' ');
        const v = (td.innerText || '').trim().replace(/\s+/g, ' ');
        if (k && v && k.length < 60) attrs[k] = v;
      }
    });
  all('#detailBullets_feature_div li').forEach(li => {
    const t = (li.innerText || '').trim();
    const m = t.split(/[:\u200f\u202a-\u202e]+/);
    if (m.length >= 2) {
      const k = m[0].trim(), v = m.slice(1).join(':').trim();
      if (k && v && k.length < 60) attrs[k] = v;
    }
  });
  out.attributes = attrs;

  // ---- variants
  out.variants = all('#twister .selection, #twister_feature_div li')
    .map(e => (e.innerText || '').trim().replace(/\s+/g, ' '))
    .filter(t => t && t.length < 60).slice(0, 12);

  // ---- gallery images: dynamic JSON (best source) + thumbnails
  const urls = [];
  const push = (u) => {
    if (u && typeof u === 'string' &&
        (u.includes('media-amazon.com') || u.includes('ssl-images-amazon.com'))) urls.push(u);
  };

  const landing = document.querySelector('#landingImage');
  if (landing) {
    const dyn = landing.getAttribute('data-a-dynamic-image');
    if (dyn) { try { Object.keys(JSON.parse(dyn)).forEach(push); } catch (e) {} }
    push(landing.getAttribute('data-old-hires') || '');
    push(landing.getAttribute('src') || '');
  }
  all('#altImages li img, #imageBlock img, #main-image-container img').forEach(img => {
    // Prefer original gallery URLs; src may be a tiny preview or placeholder.
    push(img.getAttribute('data-old-hires') || '');
    push(img.getAttribute('data-src') || '');
    push(img.getAttribute('src'));
    const dyn = img.getAttribute('data-a-dynamic-image');
    if (dyn) { try { Object.keys(JSON.parse(dyn)).forEach(push); } catch (e) {} }
  });
  // Keep references scoped to the currently selected product gallery.
  // Page-wide hiRes scans can include other colours, variants and recommendations.

  out.images = Array.from(new Set(urls));
  // ImageBlockATF maps thumbnails to different, genuinely high-resolution assets.
  // Return the data as text; Python parses it without executing page scripts.
  out.gallery_scripts = all('script')
    .map(script => script.textContent || '')
    .filter(text => text.includes('colorImages') && text.includes('initial'));
  out.canonical = document.querySelector('link[rel="canonical"]')?.href || location.href;
  return out;
}
"""


# --------------------------------------------------------------------- scraping
def _check_blocked(page, cfg: Config) -> None:
    markers = cfg.get("scrape.captcha_markers", []) or []
    try:
        body = page.content()[:400000]
    except Exception:  # noqa: BLE001
        return
    low = body.lower()
    for marker in markers:
        if marker.lower() in low:
            raise BlockedError(f"Amazon served an interstitial: '{marker}'")


def _url_for(cfg: Config, asin: str) -> str:
    domain = cfg.get("amazon.domain", "amazon.in")
    locale = cfg.get("amazon.locale", "en-IN")
    return f"https://www.{domain}/dp/{asin}?language={locale}"


def _scrape_asin_once(page, asin: str, cfg: Config) -> ProductData:
    """Scrape a single ASIN using an already-open Playwright page."""
    url = _url_for(cfg, asin)
    timeout = int(cfg.get("amazon.page_timeout_ms", 45000))
    log.info("scraping %s -> %s", asin, url)

    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    page.wait_for_timeout(1200)

    # dismiss cookie banners if present
    for label in ("Accept", "Accept All", "Got it", "Dismiss"):
        try:
            btn = page.get_by_role("button", name=re.compile(label, re.I)).first
            if btn.is_visible(timeout=800):
                btn.click(timeout=1500)
                page.wait_for_timeout(500)
                break
        except Exception:  # noqa: BLE001
            pass

    _check_blocked(page, cfg)

    # lazy-load the gallery
    for _ in range(int(cfg.get("amazon.scroll_passes", 4))):
        page.mouse.wheel(0, 1400)
        page.wait_for_timeout(600)

    raw: dict[str, Any] = page.evaluate(_JS_EXTRACT)

    if not raw.get("title"):
        _check_blocked(page, cfg)
        raise RuntimeError(f"{asin}: product title not found (page layout / bot wall)")

    product = product_from_raw(raw, asin, cfg, fallback_url=url)

    product.scrape_status = "ok"
    log.info("%s | %s | %d bullets | %d images", asin, product.title[:60], len(product.bullets), len(product.image_urls))
    return product


def scrape_asin(page, asin: str, cfg: Config) -> ProductData:
    """Apply configured bounded retries; a CAPTCHA requires operator attention."""
    asin = validate_asin(asin)
    attempts = max(1, int(cfg.get("scrape.retries", 3)))
    delay = max(0.0, float(cfg.get("scrape.retry_backoff_sec", 12)))
    for attempt in range(attempts):
        try:
            return _scrape_asin_once(page, asin, cfg)
        except BlockedError:
            raise
        except Exception as exc:
            if attempt + 1 >= attempts:
                raise
            log.warning("%s scrape attempt %d/%d failed: %s", asin, attempt + 1, attempts, exc)
            time.sleep(delay)
    raise RuntimeError("Scrape did not run")


def product_from_raw(raw: dict[str, Any], asin: str, cfg: Config, fallback_url: str = "") -> ProductData:
    """Build ProductData from the JS extractor output (pure function -> unit testable)."""
    seen_ids, candidates = set(), []
    image_values = embedded_gallery_images(raw.get("gallery_scripts") or [])
    if not image_values:
        image_values = raw.get("images") or []
    for raw_url in image_values:
        if not isinstance(raw_url, str):
            continue
        u = canonical_image_url(raw_url)
        m = re.search(r"/images/I/([A-Za-z0-9+\-_]+)", u)
        img_id = m.group(1) if m else u
        if img_id in seen_ids:
            continue
        seen_ids.add(img_id)
        candidates.append(u)
    limit = int(cfg.get("amazon.max_gallery_images", 12))

    return ProductData(
        asin=asin,
        domain=cfg.get("amazon.domain", "amazon.in"),
        url=raw.get("canonical") or fallback_url,
        title=re.sub(r"\s+", " ", raw.get("title") or "").strip(),
        brand=re.sub(r"\s+", " ", raw.get("brand") or "").strip(),
        category=raw.get("category") or "",
        price=(raw.get("price") or "").strip(),
        rating=(raw.get("rating") or "").strip(),
        reviews=(raw.get("reviews") or "").strip(),
        availability=(raw.get("availability") or "").strip(),
        bullets=[b for b in (raw.get("bullets") or []) if b][:10],
        attributes={k: v for k, v in (raw.get("attributes") or {}).items() if k and v},
        variants=raw.get("variants") or [],
        aplus_text=(raw.get("aplus") or "")[:4000],   # <- field name matches models.ProductData
        image_urls=candidates[:limit],
        scraped_at=dt.datetime.now().isoformat(timespec="seconds"),
        scrape_status="ok",
    )


def scrape_many(asins: list[str], cfg: Config) -> dict[str, ProductData]:
    """Open one browser, scrape every ASIN, honour pacing between pages."""
    from playwright.sync_api import sync_playwright  # local import: heavy dep

    results: dict[str, ProductData] = {}
    with sync_playwright() as pw:
        ctx, _browser = launch_context(pw, cfg, headless=cfg.get("browser.headless", True))
        page = None
        try:
            page = ctx.new_page()
            for idx, raw_asin in enumerate(asins, 1):
                try:
                    asin = validate_asin(raw_asin)
                except ValueError as exc:
                    log.error("invalid ASIN %r: %s", raw_asin, exc)
                    results[raw_asin] = ProductData(
                        asin=raw_asin, scrape_status="failed", scrape_error=str(exc)
                    )
                    if idx < len(asins):
                        human_delay(cfg.get("amazon.delay_between_asins", [4, 9]), "between asins")
                    continue
                log.info("[%d/%d] %s", idx, len(asins), asin)
                try:
                    results[asin] = scrape_asin(page, asin, cfg)
                except Exception as exc:  # noqa: BLE001
                    log.error("%s failed: %s", asin, exc)
                    results[asin] = ProductData(asin=asin, scrape_status="failed", scrape_error=str(exc)[:500])
                if idx < len(asins):
                    human_delay(cfg.get("amazon.delay_between_asins", [4, 9]), "between asins")
        finally:
            if _browser:
                if page is not None:
                    page.close()
            else:
                ctx.close()
    return results
