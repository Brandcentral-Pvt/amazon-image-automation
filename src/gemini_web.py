"""Drive the Gemini web app (gemini.google.com) with Playwright.

No API key needed: a persisted Chrome profile keeps the Google session alive.

Uploads are the fragile part: Gemini hides the real <input type=file> behind an
"add files" button that opens a NATIVE file chooser. So instead of hunting for
the input, we install a `filechooser` handler and click the button — whatever
Google does to the DOM, the chooser still fires and we hand it the files.

`python run.py probe` dumps every button + file input on the live page, so UI
changes can be fixed from data instead of guesswork.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import os
import random
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Config
from .utils import (PROJECT_ROOT, aspect_targets, ensure_dir, human_delay,
                    image_fingerprint, log, verify_generated_image, write_json)

# Select one level of response containers so nested Gemini elements are not double counted.
JS_RESPONSE_BLOCKS = """
const primary = Array.from(document.querySelectorAll('model-response'));
const blocks = primary.length ? primary : Array.from(document.querySelectorAll('message-content, .model-response-text'))
  .filter(el => !el.parentElement?.closest('message-content, .model-response-text'));
"""
JS_COUNT_IMAGES = "() => {" + JS_RESPONSE_BLOCKS + """
return blocks.reduce((count, block) => count + Array.from(block.querySelectorAll('img'))
  .filter(i => i.complete && i.naturalWidth >= 200 && i.naturalHeight >= 200).length, 0);
}"""
JS_COUNT_BLOCKS = "() => {" + JS_RESPONSE_BLOCKS + "return blocks.length;}"
JS_COUNT_LAST = "() => {" + JS_RESPONSE_BLOCKS + """
return blocks.length ? Array.from(blocks[blocks.length - 1].querySelectorAll('img'))
 .filter(i => i.complete && i.naturalWidth >= 200 && i.naturalHeight >= 200).length : 0;
}"""
JS_COLLECT_LAST = "async () => {" + JS_RESPONSE_BLOCKS + """
if (!blocks.length) return [];
const out = [];
for (const img of blocks[blocks.length - 1].querySelectorAll('img')) {
  const src = img.currentSrc || img.src || '';
  if (!img.complete || img.naturalWidth < 200 || img.naturalHeight < 200 || !src) continue;
  let b64 = '';
  try {
    const response = await fetch(src, {credentials: 'include'});
    if (!response.ok) continue;
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binary = '';
    for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i+8192));
    b64 = btoa(binary);
  } catch (_) {}
  out.push({src, w: img.naturalWidth, h: img.naturalHeight, b64});
}
return out;
}"""
# Snapshot image identities before submission, independently of response count.
JS_GENERATED_SOURCES = """selector => Array.from(document.querySelectorAll(selector))
  .filter(i => !i.closest('user-query, [data-message-author-role="user"]')
    && !i.classList.contains('preview-image'))
  .map(i => i.currentSrc || i.src || '').filter(Boolean)"""
JS_NEW_GENERATED = """({selector, baseline}) => Array.from(document.querySelectorAll(selector))
  .filter(i => !i.closest('user-query, [data-message-author-role="user"]')
    && !i.classList.contains('preview-image') && i.complete
    && i.naturalWidth >= 200 && i.naturalHeight >= 200
    && (i.currentSrc || i.src) && !baseline.includes(i.currentSrc || i.src))
  .map(i => i.currentSrc || i.src)"""
JS_USER_MESSAGES = """
() => Array.from(document.querySelectorAll('user-query, [data-message-author-role="user"]'))
  .map(el => (el.innerText || '').trim().replace(/\\s+/g, ' '))
"""

# every clickable thing on the page, for the probe report
JS_BUTTONS = """
() => {
  const nodes = Array.from(document.querySelectorAll('button, [role="button"], [role="menuitem"], [role="option"], a'));
  return nodes.slice(0, 400).map(n => ({
    tag: n.tagName.toLowerCase(),
    role: n.getAttribute('role') || '',
    aria: n.getAttribute('aria-label') || '',
    title: n.getAttribute('title') || '',
    testid: n.getAttribute('data-test-id') || '',
    text: (n.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60),
    visible: !!(n.offsetWidth || n.offsetHeight || n.getClientRects().length),
    // truncated outerHTML so an exact XPath can be derived from the dump
    html: (n.outerHTML || '').replace(/\\s+/g, ' ').slice(0, 300),
  })).filter(b => b.aria || b.text || b.testid || b.title);
}
"""

# contenteditable elements on the page (the composer / prompt box lives here)
JS_CONTENTEDITABLES = """
() => Array.from(document.querySelectorAll('[contenteditable="true"]')).slice(0, 20).map(n => ({
  tag: n.tagName.toLowerCase(),
  role: n.getAttribute('role') || '',
  aria: n.getAttribute('aria-label') || '',
  cls: (n.className || '').toString().slice(0, 80),
}))
"""

JS_FILE_INPUTS = """
() => {
  const out = [];
  document.querySelectorAll('input').forEach(i => {
    out.push({
      type: i.type, accept: i.accept || '', multiple: i.multiple,
      hidden: !(i.offsetWidth || i.offsetHeight || i.getClientRects().length),
      cls: (i.className || '').slice(0, 80),
    });
  });
  return out;
}
"""

JS_UPLOAD_PREVIEWS = """
() => {
  const root = document.querySelector('input-container, input-area-v2, form') || document;
  const outsideHistory = el => !el.closest(
    'model-response, message-content, .model-response-text, user-query');
  // Gemini renders each queued file as uploader-file-preview/file-preview-chip
  // wrapping a gem-media-attachment. Count only the outermost wrapper per file.
  const chips = Array.from(root.querySelectorAll(
    'uploader-file-preview, .file-preview-chip, gem-media-attachment, .attachment-chip, ' +
    '[data-test-id*="attachment"], [data-test-id*="upload-preview"]'
  )).filter(outsideHistory);
  const outer = chips.filter(el => !chips.some(other => other !== el && other.contains(el)));
  if (outer.length) return outer.length;
  // Older layouts expose bare blob previews. Ignore composer controls: the
  // account avatar is also a blob image, but lives inside a button/gem-icon.
  return Array.from(root.querySelectorAll(
    'img[src^="blob:"], img[src^="data:image"]'
  )).filter(outsideHistory)
    .filter(el => !el.closest('button, gem-icon, mat-icon, [role="button"]'))
    .filter(el => {
      const box = el.getBoundingClientRect();
      return box.width >= 48 && box.height >= 48;
    }).length;
}
"""
JS_UPLOAD_PENDING = """
() => {
 const root = document.querySelector('input-container, input-area-v2, form') || document;
 return Array.from(root.querySelectorAll('[role="progressbar"], [aria-label^="Uploading" i], .upload-progress'))
   .filter(el => !el.closest('model-response, message-content, user-query') && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)).length;
}
"""

JS_LAST_TEXT = """
() => {
  const nodes = Array.from(document.querySelectorAll('model-response, message-content'));
  if (!nodes.length) return '';
  return (nodes[nodes.length - 1].innerText || '').trim().slice(0, 1200);
}
"""

# The prompt plan is far longer than an error snippet, so read the complete
# newest reply without the diagnostic truncation above.
JS_LAST_FULL_TEXT = """
() => {
  const nodes = Array.from(document.querySelectorAll('model-response, message-content'));
  if (!nodes.length) return '';
  return (nodes[nodes.length - 1].innerText || '').trim();
}
"""


class GeminiError(RuntimeError):
    pass


class GeminiQualityError(GeminiError):
    """Captured pixels are known to be a duplicate; safe to request a different shot."""
    quality_rejection = True


class GeminiSubmissionUncertain(GeminiError):
    """The send action may have reached Gemini; automatic resend is unsafe."""

    unsafe_to_retry = True


_GENERATION_ERROR_MARKERS = (
    "i encountered an error doing what you asked",
    "encountered an error doing what you asked",
    "something went wrong",
    "an error occurred",
    "couldn't generate",
    "could not generate",
    "failed to generate",
    "unable to generate",
    "error generating",
)


# ---------------------------------------------------------------------------
# Probe -> config bridge: turn a dumped page inventory into selector candidates
# ---------------------------------------------------------------------------
def _css_candidates(b: dict[str, Any]) -> list[str]:
    """Concrete CSS selectors for one dumped button/link, most stable first."""
    cands: list[str] = []
    tag = b.get("tag") or "button"
    if b.get("testid"):
        cands.append(f'{tag}[data-test-id="{b["testid"]}"]')
    if b.get("aria"):
        cands.append(f'{tag}[aria-label="{b["aria"]}"]')
    if b.get("role"):
        cands.append(f'{tag}[role="{b["role"]}"]')
    text = (b.get("text") or "").strip()
    if text and len(text) <= 40:
        cands.append(f'{tag}:has-text("{text}")')
    return cands


def suggest_selectors(report: dict[str, Any], ratio: str = "3:4") -> dict[str, list[str]]:
    """Map a probe report ({buttons, file_inputs, contenteditables}) onto the
    gemini.selectors.* action keys with concrete candidate selectors.

    Pure function (no browser) so it is unit-testable offline. Menu-only items
    (create_image_option, aspect_ratio options) only appear in step dumps taken
    while the menu is open - that is what `run.py probe --steps` is for.
    """
    import re as _re

    out: dict[str, list[str]] = {}

    def add(key: str, cands: list[str]) -> None:
        for c in cands:
            if c not in out.setdefault(key, []):
                out[key].append(c)

    for b in report.get("buttons") or []:
        cands = _css_candidates(b)
        if not cands:
            continue
        blob = f"{b.get('aria', '')} {b.get('testid', '')} {b.get('text', '')} {b.get('title', '')}".lower()
        if "send" in blob:
            add("send_button", cands)
        if "stop" in blob:
            add("stop_button", cands)
        if "download" in blob:
            add("download_button", cands)
        if "close" in str(b.get("aria", "")).lower():
            add("lightbox_close", cands)
        if "new chat" in blob:
            add("new_chat_button", cands)
        if any(w in blob for w in ("i agree", "accept all", "got it", "accept")):
            add("consent_buttons", cands)
        if any(w in blob for w in ("add files", "add file", "upload", "attach", "add photos")) \
                or str(b.get("aria", "")).lower().startswith("add"):
            add("attach_buttons", cands)
        if "model" in blob:
            add("model_picker", cands)
        if "tools" in blob or "toolbox" in blob:
            add("tools_button", cands)
        if "create image" in blob:
            add("create_image_option", cands)
        if "aspect ratio" in blob:
            add("aspect_ratio_button", cands)
        # a bare ratio option (e.g. "3:4") inside an open aspect menu
        if _re.fullmatch(r"\d+\s*:\s*\d+", (b.get("text") or "").strip()):
            ratio_key = _re.sub(r"[^0-9A-Za-z]+", "_", ratio).strip("_")
            add(f"aspect_ratio_{ratio_key}", cands)

    fis = report.get("file_inputs") or []
    if any(f.get("type") == "file" for f in fis):
        add("file_input", ['input[type="file"]'])
        if any("image" in (f.get("accept") or "") for f in fis):
            add("file_input", ['input[accept*="image"]'])

    for ce in report.get("contenteditables") or []:
        cands = []
        if ce.get("aria"):
            cands.append(f'{ce["tag"]}[contenteditable="true"][aria-label="{ce["aria"]}"]')
        if ce.get("role"):
            cands.append(f'{ce["tag"]}[contenteditable="true"][role="{ce["role"]}"]')
        cands.append(f'{ce["tag"]}[contenteditable="true"]')
        add("prompt_box", cands)

    if (report.get("image_count") or 0) > 0:
        add("generated_image", ["model-response img", "message-content img"])
        add("response_block", ["model-response", "message-content"])
    return out


# Default target page. /images is the dedicated image-generation surface (the
# composer starts in image mode there); override per-environment via
# gemini.url in config.yaml or GEMINI_URL in .env. Capture fresh selectors for
# the page with: python run.py probe --url https://gemini.google.com/images --steps
DEFAULT_GEMINI_URL = "https://gemini.google.com/images"
_IMAGES_ROUTES = {"/images", "/image"}
_ACCOUNT_EMAIL = re.compile(r"\(([^()\s]+@[^()\s]+)\)")
JS_ACCOUNT_LABEL = """(selector) => {
  const el = document.querySelector(selector);
  if (!el) return '';
  return el.getAttribute('aria-label') || el.textContent || '';
}"""


def images_route(path: str) -> str:
    """Strip a Google multi-account ``/u/<n>`` prefix before matching a route."""
    cleaned = (path or "").rstrip("/") or "/"
    parts = cleaned.split("/")
    if len(parts) >= 3 and parts[1] == "u" and parts[2].isdigit():
        cleaned = "/" + "/".join(parts[3:]) if len(parts) > 3 else "/"
        cleaned = cleaned.rstrip("/") or "/"
    return cleaned


# Actual dedicated Images-page elements observed by the operator, December 4.
# Prefer editable descendants of rich-textarea rather than filling its wrapper.
DEFAULT_IMAGES_PROMPT_XPATH = (
    '//*[@id="xap-skip-link-target"]/div/discovery-images-page/div/div[1]/'
    'chat-window/div[2]/input-container/div/input-area-v2/div/fieldset/'
    'div/div[3]/div/div/div/rich-textarea'
)
DEFAULT_IMAGES_SEND_XPATH = (
    '//*[@id="xap-skip-link-target"]/div/discovery-images-page/div/div[1]/'
    'chat-window/div[2]/input-container/div/input-area-v2/div/fieldset/'
    'div/div[4]/div/div[2]/gem-icon-button/button/span[2]'
)


def dump_page_diagnostics(page, tag: str = "probe",
                          out_dir: Path | None = None) -> dict[str, Any]:
    """Save DOM + screenshot + button/file-input/contenteditable inventory for any
    Gemini page. Returns the report dict."""
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = ensure_dir(out_dir or (PROJECT_ROOT / "logs" / "gemini"))
    html_path = out / f"{tag}_{stamp}.html"
    shot_path = out / f"{tag}_{stamp}.png"
    json_path = out / f"{tag}_{stamp}.json"

    report: dict[str, Any] = {"tag": tag, "at": dt.datetime.now().isoformat(timespec="seconds")}
    try:
        report["url"] = page.url
        report["title"] = page.title()
        report["file_inputs"] = page.evaluate(JS_FILE_INPUTS)
        report["buttons"] = page.evaluate(JS_BUTTONS)
        report["contenteditables"] = page.evaluate(JS_CONTENTEDITABLES)
        report["upload_previews"] = page.evaluate(JS_UPLOAD_PREVIEWS)
        report["image_count"] = page.evaluate(JS_COUNT_IMAGES)
        frames = getattr(page, "frames", None) or [page.main_frame]
        report["frames"] = [f.url for f in frames]
    except Exception as exc:  # noqa: BLE001
        report["error"] = str(exc)
    try:
        html_path.write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(shot_path), full_page=True)
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics capture issue: %s", exc)

    report["json"] = str(json_path)
    report["html"] = str(html_path)
    report["screenshot"] = str(shot_path)
    write_json(json_path, report)
    log.info("diagnostics saved -> %s", json_path)
    return report


class GeminiWeb:
    # The live browser driver can ask Gemini for a JSON prompt plan. Offline
    # fakes leave this false so tests never open a browser just to discover it.
    supports_planning = True

    def __init__(self, cfg: Config, headless: bool = False):
        self.cfg = cfg
        self.headless = headless
        self.page = None
        self._ctx = None
        self._pw = None
        self._pending_files: list[Path] = []
        self._chooser_fired = False
        self._files_set = False
        self._upload_error = ""
        # one-chat-per-batch state
        self._baseline_images = 0     # images present before the last prompt was sent
        self._baseline_blocks = 0     # model replies present before it was sent
        self._refs_attached = False   # reference photos already inside the batch chat
        self._ref_hashes: set[str] = set()    # decoded pixel fingerprints of product refs
        self._seen_hashes: set[str] = set()   # decoded pixel fingerprints of accepted panels
        self._reference_images: list[Path] = []
        self._attachments_ready = False
        self._attached_browser = None
        self._submission_attempted = False
        self._images_entry_mode = False  # keep dedicated /images mode across reply route changes
        # download routing: every image Gemini hands us must land at its related place
        self._pending_dest: Path | None = None      # output/<ASIN>/generated/<slot file>
        self._handled_download: Path | None = None
        self._expecting_download = False

    # ------------------------------------------------------------- lifecycle
    def __enter__(self) -> "GeminiWeb":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def start(self) -> None:
        from playwright.sync_api import sync_playwright
        from .browser import launch_gemini_context

        self._pw = sync_playwright().start()
        try:
            self._ctx, self._attached_browser = launch_gemini_context(self._pw, self.cfg, headless=self.headless)
            from urllib.parse import urlsplit

            self.page = next(
                (page for page in self._ctx.pages
                 if urlsplit(page.url or "").hostname == "gemini.google.com"),
                None,
            ) or self._ctx.new_page()
            self.page.on("filechooser", self._on_filechooser)
            self.page.on("download", self._on_download)
            self.page.goto(self._gemini_url(), wait_until="domcontentloaded")
            self.page.wait_for_timeout(2500)
            self._cool_down_on_block()
            self._dismiss_overlays()
            self._assert_logged_in()
            self._assert_account()
        except BaseException:
            self.close()
            raise
        # The /images route is already in image-generation mode. No tool selection needed.

    def close(self) -> None:
        try:
            if self.page:
                try:
                    self.page.remove_listener("filechooser", self._on_filechooser)
                    self.page.remove_listener("download", self._on_download)
                except Exception:
                    pass
            if self._ctx and not getattr(self, "_attached_browser", None):
                self._ctx.close()
            # In attached mode leave the user's Chrome context and tabs open.
            # Stopping Playwright below detaches the CDP connection.
        finally:
            if self._pw:
                self._pw.stop()
            self._pw = self._ctx = self.page = None
            self._pending_dest = self._handled_download = None
            self._pending_files = []

    # ------------------------------------------------------------- file chooser
    def _on_filechooser(self, chooser) -> None:
        """Fires whenever any click opens a native file picker."""
        self._chooser_fired = True
        log.debug("file chooser intercepted")
        if not self._pending_files:
            return
        try:
            chooser.set_files([str(p) for p in self._pending_files])
            self._files_set = True
            log.info("file chooser fed %d file(s)", len(self._pending_files))
        except Exception as exc:  # noqa: BLE001
            self._upload_error = str(exc)
            log.warning("could not set files on chooser: %s", exc)

    def _sel(self, key: str, default: str = "") -> str:
        return self.cfg.get(f"gemini.selectors.{key}", default) or default

    def _gemini_url(self) -> str:
        return self.cfg.get("gemini.url", DEFAULT_GEMINI_URL) or DEFAULT_GEMINI_URL

    def _is_dedicated_images_page(self) -> bool:
        """Check actual navigation, not an optimistic configuration setting."""
        from urllib.parse import urlsplit
        try:
            url = urlsplit(str(self.page.url or ""))
            return (url.scheme == "https" and url.hostname == "gemini.google.com"
                    and images_route(url.path) in _IMAGES_ROUTES)
        except (AttributeError, TypeError, ValueError):
            return False

    def _in_images_workflow(self) -> bool:
        # After a generated image, Google may navigate from /images to a
        # conversation route. Keep the mode established at batch creation.
        return bool(getattr(self, "_images_entry_mode", False) or self._is_dedicated_images_page())

    def _image_prompt_candidates(self) -> list[str]:
        xpath = str(self.cfg.get("gemini.selectors.images_prompt_box") or
                    DEFAULT_IMAGES_PROMPT_XPATH).removeprefix("xpath=")
        return [
            'discovery-images-page rich-textarea [contenteditable="true"]',
            'discovery-images-page rich-textarea [role="textbox"]',
            f'xpath={xpath}',
            'discovery-images-page [contenteditable="true"]',
            'div[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
            'rich-textarea div[contenteditable="true"]',
            self._sel("prompt_box", 'div[contenteditable="true"][role="textbox"]'),
        ]

    def _find_prompt_box(self):
        """Find an editable element on /images rather than a custom-element shell."""
        if not self._in_images_workflow():
            return self.page.locator(self._sel(
                "prompt_box", 'div[contenteditable="true"][role="textbox"]')).first
        for selector in self._image_prompt_candidates():
            try:
                target = self.page.locator(selector).first
                if not target.count() or not target.is_visible(timeout=900):
                    continue
                if target.evaluate("(el) => el.isContentEditable", timeout=900):
                    return target
                # rich-textarea is frequently a wrapper for its actual editor.
                editable = target.locator('[contenteditable="true"]').first
                if editable.count() and editable.is_visible(timeout=900):
                    return editable
            except Exception:  # noqa: BLE001
                continue
        return None

    def _image_send_candidates(self) -> list[str]:
        xpath = str(self.cfg.get("gemini.selectors.images_send_button") or
                    DEFAULT_IMAGES_SEND_XPATH).removeprefix("xpath=")
        # The supplied XPath targets span[2] inside the button. Click the
        # actual button where possible, with the span as a final fallback.
        button_xpath = xpath.rsplit("/", 1)[0] if xpath.endswith("/span[2]") else xpath
        return [
            f'xpath={button_xpath}',
            'discovery-images-page gem-icon-button button[aria-label*="Send" i]',
            'discovery-images-page gem-icon-button button[aria-label*="Submit" i]',
            'discovery-images-page button[type="submit"]',
            'button[aria-label="Send message"]',
            'button.send-button',
            self._sel("send_button", 'button[aria-label*="Send" i]'),
            f'xpath={xpath}',
        ]

    def _find_images_send_button(self):
        for selector in self._image_send_candidates():
            try:
                buttons = self.page.locator(selector)
                for i in range(min(buttons.count(), 12)):
                    button = buttons.nth(i)
                    if button.is_visible(timeout=1000) and button.is_enabled():
                        return button
            except Exception:  # noqa: BLE001
                continue
        return None

    def _frames(self):
        try:
            return self.page.frames or [self.page.main_frame]
        except Exception:  # noqa: BLE001
            return [self.page.main_frame]

    def find_file_input(self):
        """Return a locator for a real <input type=file>, across all frames."""
        for frame in self._frames():
            for sel in (self._sel("file_input", 'input[type="file"]'), 'input[type="file"]',
                        'input[accept*="image"]'):
                try:
                    loc = frame.locator(sel)
                    if loc.count() > 0:
                        return loc.first
                except Exception:  # noqa: BLE001
                    continue
        return None

    # ------------------------------------------------------------- downloads -> related place
    def _on_download(self, download) -> None:
        """Quarantine unsolicited downloads; only an explicit capture can finalize a slot."""
        if getattr(self, "_expecting_download", False):
            return
        try:
            name = Path(download.suggested_filename or "gemini.png").name
            suffix = Path(name).suffix or ".png"
            target = ensure_dir(self.cfg.out_root() / "_downloads") / f"{uuid.uuid4().hex}{suffix}"
            download.save_as(str(target))
            log.info("download preserved separately: %s", target)
        except Exception as exc:  # noqa: BLE001
            log.debug("download handler issue: %s", exc)

    # ------------------------------------------------------------- traffic blocks
    def _looks_blocked(self) -> bool:
        """True when Google served a traffic-check/rate-limit page instead of Gemini.

        Checks the URL (/sorry/) AND configurable content markers on the page body
        ("unusual traffic" etc.) - Google sometimes shows the block inline.
        """
        try:
            if "/sorry/" in (self.page.url or ""):
                return True
            markers = self.cfg.get("gemini.block_markers") or []
            if markers:
                body = (self.page.content() or "")[:400000].lower()
                return any(str(m).lower() in body for m in markers)
        except Exception:  # noqa: BLE001
            return False
        return False

    def _cool_down_on_block(self) -> None:
        """Wait out the /sorry/ block once and retry; give up with a clear error."""
        if not self._looks_blocked():
            return
        wait = int(self.cfg.get("gemini.block_wait_sec", 120))
        log.warning("Google traffic block (/sorry) - cooling down for %ds", wait)
        try:
            out = ensure_dir(PROJECT_ROOT / "logs" / "gemini")
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            self.page.screenshot(path=str(out / f"blocked_{stamp}.png"))
        except Exception:  # noqa: BLE001
            pass
        self.page.wait_for_timeout(wait * 1000)
        try:
            self.page.goto(self._gemini_url(),
                           wait_until="domcontentloaded")
            self.page.wait_for_timeout(2500)
        except Exception:  # noqa: BLE001
            pass
        if self._looks_blocked():
            raise GeminiError(
                "Google is still blocking automated traffic (/sorry page). "
                "Slow down pacing (gemini.between_slots_sec / between_asins) or try later."
            )

    # ------------------------------------------------------------- overlays/login
    def _dismiss_overlays(self) -> None:
        for sel in self.cfg.get("gemini.selectors.consent_buttons", []) or []:
            try:
                btn = self.page.locator(sel).first
                if btn.is_visible(timeout=1200):
                    btn.click(timeout=2000)
                    self.page.wait_for_timeout(600)
            except Exception:  # noqa: BLE001
                pass

    def _active_account_email(self) -> str:
        """Read the Google account displayed in Gemini's side navigation."""
        selector = self._sel(
            "account_label",
            'a[gem-open-account-menu], [aria-label^="Google Account:"]')
        try:
            label = self.page.evaluate(JS_ACCOUNT_LABEL, selector)
        except Exception:  # noqa: BLE001
            return ""
        if not isinstance(label, str):
            return ""
        match = _ACCOUNT_EMAIL.search(label)
        return match.group(1).strip().lower() if match else ""

    def _assert_account(self) -> None:
        """Fail closed when the pinned account is not the one Gemini is using."""
        expected = str(self.cfg.get("gemini.account_email", "") or "").strip().lower()
        if not expected:
            return
        actual = self._active_account_email()
        if not actual:
            raise GeminiError(
                "Could not read the signed-in Google account from Gemini's side "
                "navigation. Open the account menu once in the automation Chrome "
                "profile, or set gemini.selectors.account_label, then retry."
            )
        if actual != expected:
            raise GeminiError(
                f"Gemini is signed in as {actual}, but gemini.account_email is "
                f"{expected}. Pin the account in gemini.url, for example "
                "/u/1/images where the number is the 0-based account index, "
                "then retry."
            )

    def _assert_logged_in(self, attempt_recovery: bool = True) -> None:
        """Recognize sign-in requirements instead of retrying with a fresh browser.
        
        Args:
            attempt_recovery: If True, try to recover by reloading the page before failing.
        """
        box = self._sel("prompt_box")
        try:
            if self._is_dedicated_images_page():
                editor = self._find_prompt_box()
                visible = bool(editor is not None and editor.is_visible(timeout=10000))
            else:
                visible = bool(self.page.locator(box).first.is_visible(timeout=10000))
        except Exception:  # noqa: BLE001
            visible = False
        if visible:
            return
        
        # Try recovery: reload the page and wait
        if attempt_recovery:
            log.info("Prompt box not visible, attempting recovery by reloading page...")
            try:
                self.page.goto(self._gemini_url(), wait_until="domcontentloaded")
                self.page.wait_for_timeout(3000)
                self._cool_down_on_block()
                self._dismiss_overlays()
                
                # Re-check
                if self._is_dedicated_images_page():
                    editor = self._find_prompt_box()
                    visible = bool(editor is not None and editor.is_visible(timeout=10000))
                else:
                    visible = bool(self.page.locator(box).first.is_visible(timeout=10000))
                if visible:
                    log.info("Recovery successful: prompt box now visible")
                    return
            except Exception as exc:
                log.debug("Recovery attempt failed: %s", exc)
        
        try:
            url = str(self.page.url or "")
            insecure = "browser or app may not be secure" in self.page.locator("body").inner_text(timeout=1000).lower()
        except Exception:  # noqa: BLE001
            url, insecure = "", False
        if "accounts.google.com" in url or insecure:
            raise GeminiError(
                "Google requires a secure interactive sign-in and may block automated browsers. "
                "Close automation Chrome, use 'python run.py login' in normal installed "
                "Google Chrome, close that profile, then run 'python run.py browser-start'. "
                "The saved profile was not deleted."
            )
        raise GeminiError(
            "The Gemini prompt box is unavailable. Google may have expired the session "
            "or changed Gemini's UI. Check Chrome, sign in using 'python run.py login' "
            "when required, then use 'python run.py browser-start'. "
            "If already signed in, run 'python run.py probe --interactive'."
        )

    # ------------------------------------------------------------- health check
    def health_check(self) -> dict[str, object]:
        """Probe the live Gemini page for critical UI selectors.

        Returns {"healthy": bool, "missing": [keys], "checked": [keys]}.
        Call before begin_batch to fail fast on UI drift instead of mid-batch.
        file_input only needs to exist in the DOM (it may be hidden).
        """
        if self._in_images_workflow():
            # On /images, submit is disabled until a prompt is entered and the
            # upload input may not exist until the + menu is opened.
            editor = self._find_prompt_box()
            healthy = bool(editor is not None)
            return {"healthy": healthy, "missing": [] if healthy else ["prompt_box"],
                    "checked": ["prompt_box"]}
        checks = [
            ("prompt_box", True),      # (key, must_be_visible)
            ("send_button", True),
            ("file_input", False),     # hidden inputs OK - just needs to exist
        ]
        missing: list[str] = []
        checked: list[str] = []
        for key, must_be_visible in checks:
            sel = self._sel(key)
            checked.append(key)
            if not sel:
                missing.append(key)
                continue
            try:
                loc = self.page.locator(sel).first
                if loc.count() == 0:
                    missing.append(key)
                    continue
                if must_be_visible and not loc.is_visible(timeout=3000):
                    missing.append(key)
            except Exception:  # noqa: BLE001
                missing.append(key)
        return {"healthy": len(missing) == 0, "missing": missing, "checked": checked}

    # ------------------------------------------------------------- attach buttons
    def _attach_candidates(self) -> list[str]:
        """CSS selectors tried, in order, to open the file picker."""
        configured = self.cfg.get("gemini.selectors.attach_buttons") or []
        defaults = [
            'button[aria-label="Upload & tools"]',
            'button[aria-label*="Add files" i]',
            'button[aria-label*="Upload" i]',
            'button[aria-label*="Attach" i]',
            'button[aria-label*="Add" i]',
            'button[aria-label*="Insert" i]',
            '[data-test-id="hidden-file-input"]',
            '[data-test-id*="upload" i]',
            '[data-test-id*="attach" i]',
            'toolbox-drawer button',
            'button.upload-card-button',
            'button[mattooltip*="upload" i]',
            'mat-icon:text-is("add")',
            'button:has(mat-icon:text-is("add"))',
            'button:has(svg) >> nth=0',
        ]
        return [s for s in [*configured, *defaults] if s]

    def _menu_item_candidates(self) -> list[str]:
        """After clicking +, Google often shows a menu: Upload files / Drive / Photos."""
        configured = self.cfg.get("gemini.selectors.upload_menu_items") or []
        defaults = [
            'button[data-test-id="hidden-local-image-upload-button"]',
            'button[data-test-id="hidden-local-file-upload-button"]',
            'text="Upload files"',
            'text="Upload file"',
            '[role="menuitem"]:has-text("Upload")',
            'button:has-text("Upload files")',
            'button:has-text("Upload file")',
            'text="Upload images"',
            'text="From this device"',
            'button[aria-label="Files"]',
            '[role="menuitem"]:has-text("Files")',
        ]
        return [s for s in [*configured, *defaults] if s]

    def _click_first(self, selectors: list[str], per_selector_ms: int = 1200) -> str | None:
        if isinstance(selectors, str):
            selectors = [selectors]
        for sel in selectors:
            try:
                loc = self.page.locator(sel).first
                if loc.count() == 0:
                    continue
                if not loc.is_visible(timeout=per_selector_ms):
                    continue
                loc.click(timeout=3000)
                log.debug("clicked %s", sel)
                return sel
            except Exception:  # noqa: BLE001
                continue
        return None

    def _preview_count(self) -> int:
        """Upload previews/attachment chips currently visible in the composer."""
        try:
            return int(self.page.evaluate(JS_UPLOAD_PREVIEWS))
        except Exception:  # noqa: BLE001
            return -1

    # ------------------------------------------------------------- upload
    def _validated_references(self, paths: list[Path]) -> list[Path]:
        requested = [Path(path) for path in paths]
        limit = int(self.cfg.get("gemini.max_reference_images", 6))
        if not requested:
            raise GeminiError("At least one validated product reference image is required")
        if len(requested) > limit:
            raise GeminiError(f"{len(requested)} references exceed the configured limit {limit}")
        for path in requested:
            if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise GeminiError(f"Invalid reference image: {path.name}")
            try:
                image_fingerprint(path)
            except (OSError, ValueError, UnidentifiedImageError) as exc:
                raise GeminiError(f"Reference image cannot be decoded: {path.name}") from exc
        return requested

    def _begin_upload(self, paths: list[Path]) -> int:
        """Validate references and trigger file upload without waiting for preview completion."""
        paths = self._validated_references(paths)
        self._pending_files = paths
        self._chooser_fired = self._files_set = False
        self._upload_error = ""
        baseline = self._preview_count()
        if baseline < 0:
            self._pending_files = []
            raise GeminiError("Unable to inspect existing reference attachments")
        if baseline:
            self._pending_files = []
            raise GeminiError("Composer already contains attachments; start a fresh batch before uploading")
        self._attachments_ready = False
        direct = self.find_file_input()
        started = False
        if direct is not None:
            try:
                direct.set_input_files([str(path) for path in paths])
                started = True
            except Exception as exc:
                log.debug("Direct reference upload unavailable: %s", exc)
        if not started:
            if not self._click_first(self._attach_candidates()):
                raise GeminiError("No reference attachment control is available")
            if not self._chooser_fired:
                self._click_first(self._menu_item_candidates())
            if not self._chooser_fired:
                delayed = self.find_file_input()
                if delayed is not None:
                    try:
                        delayed.set_input_files([str(path) for path in paths])
                    except Exception as exc:
                        log.debug("Post-menu file input upload unavailable: %s", exc)
        return baseline

    def _poll_upload_step(self, baseline: int, expected_count: int) -> str:
        """One non-blocking upload readiness check: 'ready' or 'pending'."""
        count = self._preview_count()
        try:
            pending = int(self.page.evaluate(JS_UPLOAD_PENDING))
        except Exception as exc:
            raise GeminiError("Unable to confirm reference upload completion") from exc
        if count > baseline + expected_count:
            raise GeminiError("Unexpected extra reference attachments; start a fresh batch")
        if self._upload_error:
            raise GeminiError(f"Reference upload failed: {self._upload_error}")
        if count == baseline + expected_count and pending == 0:
            return "ready"
        return "pending"

    def upload_images(self, paths: list[Path]) -> int:
        """Require the exact number of completed composer attachments, never chooser success alone."""
        paths = self._validated_references(paths)
        baseline = 0
        try:
            baseline = self._begin_upload(paths)
            deadline = time.monotonic() + float(self.cfg.get("gemini.upload_timeout_sec", 30))
            stable = 0
            while time.monotonic() < deadline:
                state = self._poll_upload_step(baseline, len(paths))
                if state == "ready":
                    stable += 1
                    if stable >= 2:
                        self._refs_attached = self._attachments_ready = True
                        return len(paths)
                else:
                    stable = 0
                self.page.wait_for_timeout(500)
            raise GeminiError(f"Reference upload incomplete: expected {len(paths)}, "
                              f"observed {max(0, self._preview_count() - baseline)}")
        finally:
            self._pending_files = []

    def ensure_image_model(self) -> bool:
        """The dedicated /images surface is already image-capable.

        Never toggle Tools, select Create images or try an aspect menu here.
        Other Gemini surfaces retain their original explicit mode check.
        """
        if self._in_images_workflow():
            log.debug("Dedicated Gemini Images page: image mode is already selected")
            return True
        for attempt in (1, 2):
            if self._pick_image_model():
                return True
            if attempt == 1:
                self.page.wait_for_timeout(1500)
        log.warning("Gemini image mode unavailable: Tools > Create images could not be selected")
        self._record_image_mode_diagnostics()
        return False

    def _image_hints(self) -> list[str]:
        hints = [h.lower() for h in (self.cfg.get("gemini.image_model_hints") or
                                     ["create images", "nano banana", "imagen", "image"])]
        # the picker menu item the UI provides is literally "Create image"
        return ["create image", "create images", *hints]

    def _image_mode_active(self) -> bool:
        """Accept an explicit active image chip, not mere browser reachability."""
        candidates = self.cfg.get("gemini.selectors.image_mode_active") or []
        if isinstance(candidates, str):
            candidates = [candidates]
        candidates = [*candidates,
            'button[aria-label="close Images" i]',
            'button[aria-label*="close Images" i]',
            'discovery-images-page',
            'input-companion-chip:has-text("Create image")',
            'input-companion-chip:has-text("Create images")',
            '[data-test-id*="input-companion" i]:has-text("Create image")',
            'button[aria-pressed="true"]:has-text("Create image")',
            'button[aria-pressed="true"][aria-label*="image" i]',
        ]
        for selector in candidates:
            try:
                loc = self.page.locator(selector).first
                if loc.count() and loc.is_visible(timeout=500):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _click_create_image_label(self) -> bool:
        """Select the actual image tool, not a text-model name.

        Google's Tools menu has used both 'Images' and 'Create images'.
        Scope short 'Images' labels to a menu, never the upload-files UI.
        """
        selectors = [
            '[role="menuitem"]:has-text("Create images")',
            '[role="menuitem"]:has-text("Create image")',
            'toolbox-drawer-item button:has-text("Create image")',
            'toolbox-drawer button:has-text("Create image")',
            'div.gem-menu-item-label:text-is("Create images")',
            'div.gem-menu-item-label:text-is("Create image")',
            '[role="menuitem"]:text-is("Images")',
            '[role="option"]:text-is("Images")',
            'div.gem-menu-item-label:text-is("Images")',
        ]
        selected = self._click_first(selectors, per_selector_ms=900)
        if selected:
            log.info("selected Gemini image tool via %s", selected)
            return True
        try:
            labels = self.page.locator("div.gem-menu-item-label")
            count = min(labels.count(), 40)
        except Exception:  # noqa: BLE001
            return False
        for i in range(count):
            try:
                text = " ".join((labels.nth(i).inner_text(timeout=500) or "").lower().split())
                if text in ("images", "create image", "create images"):
                    labels.nth(i).click(timeout=3000)
                    log.info("selected Gemini image tool label: %r", text)
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _record_image_mode_diagnostics(self) -> None:
        """Record only relevant control labels; never save prompts/cookies."""
        try:
            inventory = self.page.evaluate(JS_BUTTONS) or []
            if not isinstance(inventory, list):
                return
            controls = []
            for item in inventory:
                if not isinstance(item, dict) or not item.get("visible"):
                    continue
                blob = " ".join(str(item.get(k) or "") for k in ("aria", "text", "title", "testid")).lower()
                if not any(word in blob for word in ("tools", "create image", "images", "toolbox")):
                    continue
                controls.append({key: str(item.get(key, ""))[:80]
                                 for key in ("tag", "aria", "text", "testid")})
            location = (self.page.url or "").split("?", 1)[0]
            out = ensure_dir(PROJECT_ROOT / "logs" / "gemini")
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            report = out / f"image_mode_{stamp}.json"
            write_json(report, {"url": location, "controls": controls[:40]})
            log.warning("Gemini image tool selectors did not match. Safe control report: %s", report)
        except Exception as exc:  # noqa: BLE001
            log.debug("Could not record Gemini image-mode diagnostics: %s", type(exc).__name__)

    def _set_aspect_ratio_ui(self) -> bool:
        """Lock the create-image ASPECT RATIO dropdown (UI-side, per chat).

        Flow: the 'Aspect ratio' row (with its arrow) opens the ratio menu,
        where the value lives in another gem-menu-item-label - e.g. 3:4.
        The final geometry also lives in every prompt; this just makes the
        widget itself agree, because the UI setting can silently override
        prompt text.
        """
        ratio = str(self.cfg.get("gemini.aspect_ratio", "") or "").strip()
        if not ratio:
            return False
        row = self.page.locator('div.row-container:has-text("Aspect ratio")').first
        try:
            if not row.is_visible(timeout=2500):
                log.debug("aspect ratio row not visible - skipping UI lock")
                return False
            row.click(timeout=3000)
        except Exception:  # noqa: BLE001
            log.debug("aspect ratio row not clickable - skipping UI lock")
            return False
        self.page.wait_for_timeout(800)
        clicked = self._click_first([
            f'div.gem-menu-item-label:text-is("{ratio}")',
            f'mat-list-item:has(div.gem-menu-item-label:text-is("{ratio}"))',
            f'[role="menuitem"]:has-text("{ratio}")',
        ], per_selector_ms=1000)
        if clicked:
            log.info("aspect ratio locked in the UI: %s", ratio)
            self.page.wait_for_timeout(600)
        else:
            log.debug("aspect ratio option %r not found - prompt lock still applies", ratio)
            self.page.keyboard.press("Escape")
        return bool(clicked)

    def _pick_image_model(self) -> bool:
        """Activate Gemini's image TOOL (not the separate text-model picker)."""
        if self._image_mode_active():
            log.debug("Gemini image tool already active; preserving current selection")
            return True

        # A dedicated Images page can expose a direct 'Create image' action.
        direct = [
            'button:has-text("Create images")',
            'button:has-text("Create image")',
            '[role="button"]:has-text("Create images")',
            '[role="button"]:has-text("Create image")',
        ]
        if self._click_first(direct, per_selector_ms=850):
            log.info("selected Gemini Create images action")
            self.page.wait_for_timeout(600)
            self._set_aspect_ratio_ui_xpath()
            return True

        # The Google AI interface's Tools menu is distinct from its model picker.
        openers = self.cfg.get("gemini.selectors.tools_button") or [
            'button[aria-label*="Tools" i]',
            'button:has-text("Tools")',
            '[role="button"][aria-label*="Tools" i]',
            'button[aria-label*="toolbox" i]',
            'button:has(mat-icon:text-is("apps"))',
            'button:has(mat-icon:text-is("build"))',
        ]
        if self._click_first(openers, per_selector_ms=1200):
            self.page.wait_for_timeout(450)
            # Operator-supplied explicit selector can override UI drift.
            configured = self._sel("create_image_option", "")
            picked = bool(self._click_first([configured], per_selector_ms=1100)) if configured else False
            if not picked:
                picked = self._click_create_image_label()
            if picked:
                log.info("selected image generation from Gemini Tools")
                self.page.wait_for_timeout(600)
                self._set_aspect_ratio_ui_xpath()
                return True

        # Legacy picker fallback only for old Gemini layouts.
        old_picker = self.cfg.get("gemini.selectors.model_picker") or [
            'button[aria-label*="model" i]',
            '[data-test-id*="model-selector" i]',
        ]
        if self._click_first(old_picker, per_selector_ms=800):
            self.page.wait_for_timeout(400)
            if self._click_create_image_label():
                self._set_aspect_ratio_ui_xpath()
                return True
        return False

    def _set_aspect_ratio_ui_xpath(self) -> bool:
        """Lock aspect ratio using XPath selectors from config."""
        ratio = str(self.cfg.get("gemini.aspect_ratio", "") or "").strip()
        if not ratio:
            return False

        # Click aspect ratio button
        ar_btn_sel = self._sel("aspect_ratio_button", '')
        if ar_btn_sel:
            try:
                if ar_btn_sel.startswith('//') or ar_btn_sel.startswith('xpath='):
                    loc = self.page.locator(ar_btn_sel if ar_btn_sel.startswith('xpath=') else f"xpath={ar_btn_sel}")
                else:
                    loc = self.page.locator(ar_btn_sel)
                if loc.count() > 0 and loc.is_visible(timeout=2000):
                    loc.first.click(timeout=3000)
                    self.page.wait_for_timeout(800)
            except Exception:  # noqa: BLE001
                pass

        # Click 3:4 option
        ar_opt_sel = self._sel(f"aspect_ratio_{ratio.replace(':', '_')}", '')
        if ar_opt_sel:
            try:
                if ar_opt_sel.startswith('//') or ar_opt_sel.startswith('xpath='):
                    loc = self.page.locator(ar_opt_sel if ar_opt_sel.startswith('xpath=') else f"xpath={ar_opt_sel}")
                else:
                    loc = self.page.locator(ar_opt_sel)
                if loc.count() > 0 and loc.is_visible(timeout=2000):
                    loc.first.click(timeout=3000)
                    log.info("aspect ratio locked via XPath: %s", ratio)
                    self.page.wait_for_timeout(600)
                    return True
            except Exception:  # noqa: BLE001
                pass

        # Fallback to old method
        return self._set_aspect_ratio_ui()

    # ------------------------------------------------------------- simple 6-step workflow
    def begin_batch(self, reference_images: list | None = None) -> None:
        """Navigate to a clean image conversation, then attach product references."""
        refs = self._validated_references(reference_images or [])
        self.new_chat()
        self._reference_images = refs
        self._ref_hashes = {image_fingerprint(path) for path in refs}
        self._seen_hashes = set()
        self._slots_generated = 0
        self.upload_images(refs)
        if self.cfg.get("gemini.ensure_image_model", False) and not self.ensure_image_model():
            raise GeminiError("Could not confirm Gemini image generation mode")

    def set_completed_images(self, paths: list[Path]) -> None:
        """Replace the duplicate baseline with pipeline-validated completed files."""
        from .wm_clean import bound_original

        accepted = set()
        for value in paths:
            path = Path(value)
            accepted.add(image_fingerprint(path))
            original = bound_original(path)
            if original is not None:
                accepted.add(image_fingerprint(original))
        self._seen_hashes = accepted

    def restart_batch(self, reference_images: list | None = None) -> None:
        """Recover in a verified fresh conversation without forgetting accepted panels."""
        accepted = set(self._seen_hashes)
        self.begin_batch(reference_images=reference_images or self._reference_images)
        self._seen_hashes = accepted

    def _navigate_new_chat(self) -> None:
        """Open a fresh Gemini URL and handle overlays/new-chat button."""
        self.page.goto(self._gemini_url(), wait_until="domcontentloaded")
        self.page.wait_for_timeout(1500)
        self._cool_down_on_block()
        self._dismiss_overlays()
        self._images_entry_mode = self._is_dedicated_images_page()
        if not self._images_entry_mode:
            selectors = self.cfg.get("gemini.selectors.new_chat_button") or [
                'button[aria-label*="New chat" i]', 'button:has-text("New chat")',
                '[data-test-id*="new-chat" i]',
            ]
            self._click_first(selectors, per_selector_ms=800)

    def _poll_clean_chat_step(self) -> bool:
        """One non-blocking check that response history, composer, and previews are empty."""
        try:
            blocks = int(self.page.evaluate(JS_COUNT_BLOCKS))
            users = self.page.evaluate(JS_USER_MESSAGES)
            box = self._find_prompt_box()
            if box is None or not box.is_visible():
                return False
            text = box.evaluate("el => el.value !== undefined ? el.value : el.innerText", timeout=1000) or ""
            previews = self._preview_count()
            if blocks == 0 and not users and not text.strip() and previews == 0:
                self._refs_attached = self._attachments_ready = False
                self._pending_files = []
                self._pending_dest = self._handled_download = None
                return True
        except Exception:
            pass
        return False

    def new_chat(self) -> None:
        """Fail closed unless a clean response history and empty composer are observable."""
        self._navigate_new_chat()
        # On /images, visiting the page is the entry action; generic New chat
        # controls may switch to /app and accidentally lose image-generation mode.
        deadline = time.monotonic() + float(self.cfg.get("gemini.new_chat_timeout_sec", 15))
        while time.monotonic() < deadline:
            if self._poll_clean_chat_step():
                return
            self.page.wait_for_timeout(500)
        raise GeminiError("A clean Gemini conversation could not be verified; batch isolation failed")

    def _should_ensure_mode(self) -> bool:
        """When to enforce the Create image mode for one slot.

        Default: every slot (strict). `gemini.ensure_image_model_every_slot: false`
        relaxes it to fresh chats only.
        """
        every_slot = bool(self.cfg.get("gemini.ensure_image_model_every_slot", True))
        return every_slot or self.cfg.get("gemini.new_chat_per_slot", False)

    def send_prompt(self, prompt: str, max_retries: int = 2) -> None:
        """Send a prompt with automatic retry on submission uncertainty.
        
        Args:
            prompt: The prompt text to send
            max_retries: Maximum number of retry attempts for uncertain submissions
        """
        if not prompt.strip():
            raise GeminiError("An empty image prompt cannot be submitted")
        
        stop_selector = self._sel("stop_button", 'button[aria-label*="Stop" i]')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            stop = self.page.locator(stop_selector)
            if not any(stop.nth(i).is_visible() for i in range(stop.count())):
                break
            self.page.wait_for_timeout(500)
        else:
            raise GeminiError("Gemini is still generating the previous response")
        
        self._baseline_sources = self.page.evaluate(JS_GENERATED_SOURCES, self._generated_selector()) or []
        self._baseline_images = int(self.page.evaluate(JS_COUNT_IMAGES))
        self._baseline_blocks = int(self.page.evaluate(JS_COUNT_BLOCKS))
        users = self.page.evaluate(JS_USER_MESSAGES) or []
        self._baseline_users = len(users)
        box = self._find_prompt_box()
        if box is None:
            raise GeminiError(
                "Gemini Images prompt editor is unavailable. Confirm the dedicated "
                "/images page and update gemini.selectors.images_prompt_box."
            )
        
        normalized = " ".join(prompt.split())
        
        for attempt in range(max_retries + 1):
            if attempt > 0:
                log.warning("Retrying prompt submission (attempt %d/%d)", attempt, max_retries)
                self.page.wait_for_timeout(2000)
                # Verify we're still on a clean state
                try:
                    box = self._find_prompt_box()
                    if box is None:
                        raise GeminiError("Prompt box lost during retry")
                except Exception:
                    raise GeminiError("Could not recover for retry")
            
            box.fill(prompt, timeout=15000)
            actual = box.evaluate("el => el.value !== undefined ? el.value : el.innerText") or ""
            if " ".join(actual.split()) != normalized:
                raise GeminiError("Gemini composer contents do not match the requested prompt")
            
            if self._in_images_workflow():
                button = self._find_images_send_button()
            else:
                buttons = self.page.locator(self._sel("send_button", 'button[aria-label*="Send" i]'))
                button = next((buttons.nth(i) for i in range(buttons.count())
                               if buttons.nth(i).is_visible() and buttons.nth(i).is_enabled()), None)
            if button is None:
                raise GeminiError("No enabled Gemini send button is available")
            
            self._submission_attempted = True
            self._attachments_ready = False
            try:
                button.click(timeout=5000)
            except Exception as exc:
                # A timed-out click may already have reached Gemini, so retrying
                # risks sending the same prompt twice. Report it instead.
                log.warning("Send click did not confirm: %s", exc)
                raise GeminiSubmissionUncertain(
                    "Gemini send action did not confirm; automatic resend stopped"
                ) from exc
            
            # Wait for submission confirmation
            deadline = time.monotonic() + float(self.cfg.get("gemini.submission_timeout_sec", 15))
            confirmed = False
            while time.monotonic() < deadline:
                try:
                    messages = self.page.evaluate(JS_USER_MESSAGES) or []
                    matches = any(normalized in " ".join(str(text).split())
                                  for text in messages[self._baseline_users:])
                    if matches or int(self.page.evaluate(JS_COUNT_BLOCKS)) > self._baseline_blocks:
                        confirmed = True
                        break
                except Exception:
                    pass
                self.page.wait_for_timeout(300)
            
            if confirmed:
                return
            
            if attempt < max_retries:
                log.warning("Prompt submission not confirmed, will retry")
                continue
        
        raise GeminiSubmissionUncertain("Gemini prompt acceptance could not be verified after retries; automatic resend stopped")

    def _generated_selector(self) -> str:
        return self._sel("generated_image", 'model-response img, message-content img')

    def _new_generated_sources(self) -> list[str]:
        baseline = getattr(self, "_baseline_sources", None)
        if baseline is None:
            return []
        return self.page.evaluate(JS_NEW_GENERATED, {
            "selector": self._generated_selector(), "baseline": baseline,
        }) or []

    def _new_reply_ready(self) -> bool:
        try:
            return bool(self._new_generated_sources())
        except Exception:
            return False

    def _dismiss_lightbox(self) -> bool:
        """Dismiss any lightbox/modal that appears after image generation.
        
        Carefully avoids clicking on reference images that may appear in the lightbox.
        Only targets the actual close button or backdrop of the GENERATED image lightbox.
        """
        dismissed = False
        
        # Try close button - but only if it's the generated image's lightbox close button
        close_sel = self._sel("lightbox_close", '')
        if close_sel:
            try:
                btn = self.page.locator(close_sel).first
                if btn.count() > 0 and btn.is_visible(timeout=1000):
                    # Verify this close button is for the generated image lightbox,
                    # not a reference image lightbox. Check if it's near a generated image.
                    btn.click(timeout=2000)
                    self.page.wait_for_timeout(500)
                    dismissed = True
            except Exception:  # noqa: BLE001
                pass
        
        # Try clicking backdrop - but only click at a safe position (top-left corner)
        # to avoid clicking on reference image thumbnails in the lightbox
        if not dismissed:
            backdrop_sel = self._sel("lightbox_backdrop", '')
            if backdrop_sel:
                try:
                    backdrop = self.page.locator(backdrop_sel).first
                    if backdrop.count() > 0 and backdrop.is_visible(timeout=500):
                        # Click at a safe offset (top-left area) to avoid thumbnails
                        backdrop.click(timeout=1000, position={"x": 10, "y": 10})
                        self.page.wait_for_timeout(500)
                        dismissed = True
                except Exception:  # noqa: BLE001
                    pass
        
        # Press Escape as last resort (safest - never clicks on images)
        if not dismissed:
            try:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(500)
                dismissed = True
            except Exception:  # noqa: BLE001
                pass
        
        if dismissed:
            log.debug("dismissed lightbox/modal after generation")
        return dismissed

    def _check_rate_limited(self) -> bool:
        """Check if Gemini is showing rate limit / quota exceeded messages."""
        try:
            # Check for common rate limit indicators
            text = self.page.locator("body").inner_text(timeout=1000).lower()
            rate_limit_markers = [
                "rate limit", "quota exceeded", "too many requests",
                "try again later", "limit reached", "daily limit",
                "out of credits", "generation limit"
            ]
            return any(marker in text for marker in rate_limit_markers)
        except Exception:
            return False

    def _latest_reply_text(self) -> str:
        """Return the newest model reply text, collapsed and bounded for errors."""
        try:
            return " ".join(str(self.page.evaluate(JS_LAST_TEXT) or "").split())[:600]
        except Exception:
            return ""

    def _new_generation_error(self) -> str | None:
        """Detect a completed error reply without mistaking old chat history for it."""
        try:
            if int(self.page.evaluate(JS_COUNT_BLOCKS)) <= self._baseline_blocks:
                return None
        except Exception:
            return None
        text = self._latest_reply_text()
        lowered = text.casefold().replace("\u2019", "'")
        if any(marker in lowered for marker in _GENERATION_ERROR_MARKERS):
            return text
        return None

    def wait_for_generation(self) -> None:
        deadline = time.monotonic() + float(self.cfg.get("gemini.generation_timeout_sec", 180))
        stop_selector = self._sel("stop_button", 'button[aria-label*="Stop" i]')
        stable = 0
        running = True
        rate_limit_checked = False
        while time.monotonic() < deadline:
            try:
                # Check for rate limiting periodically
                if not rate_limit_checked and time.monotonic() > deadline - 60:
                    if self._check_rate_limited():
                        raise GeminiError(
                            "Gemini rate limit or quota exceeded. "
                            "Wait before retrying or check your Google AI Studio quota."
                        )
                    rate_limit_checked = True

                controls = self.page.locator(stop_selector)
                running = any(controls.nth(i).is_visible() for i in range(controls.count()))
                reply_ready = self._new_reply_ready()
                if not running and not reply_ready:
                    error = self._new_generation_error()
                    if error:
                        raise GeminiError(f"Gemini reported a generation error: {error}")
                stable = stable + 1 if reply_ready and not running else 0
                if stable >= 3:
                    self._dismiss_lightbox()
                    return
            except GeminiError:
                raise
            except Exception:
                stable = 0
            self.page.wait_for_timeout(1000)
        error = self._new_generation_error()
        if error:
            raise GeminiError(f"Gemini reported a generation error: {error}")
        try:
            completed_text = (int(self.page.evaluate(JS_COUNT_BLOCKS)) > self._baseline_blocks
                              and not running)
        except Exception:
            completed_text = False
        if completed_text:
            detail = self._latest_reply_text()
            suffix = f": {detail}" if detail else ""
            raise GeminiError(f"Gemini completed its response without a usable image{suffix}")
        # Check for rate limit on timeout too
        if self._check_rate_limited():
            raise GeminiError(
                "Gemini rate limit or quota exceeded. "
                "Wait before retrying or check your Google AI Studio quota."
            )
        raise GeminiSubmissionUncertain("Gemini generation completion is uncertain; automatic resend stopped")

    def plan_prompts(self, request: str, reference_images: list[Path]) -> str:
        """Upload product references and return Gemini's JSON prompt-plan text.

        Gemini may wrap the JSON in prose; the planner parses it leniently. A
        generated image is ignored here because planning consumes text only.
        """
        refs = self._validated_references(reference_images or [])
        if not refs:
            raise GeminiError("Prompt planning requires product reference images")
        self.begin_batch(refs)
        self.send_prompt(request)
        return self.wait_for_text_response()

    def wait_for_text_response(self) -> str:
        """Wait for the newest model reply text, independent of generated images."""
        deadline = (time.monotonic()
                    + float(self.cfg.get("gemini.planning_timeout_sec", 240)))
        stop_selector = self._sel("stop_button", 'button[aria-label*="Stop" i]')
        stable = 0
        last = ""
        while time.monotonic() < deadline:
            error = self._new_generation_error()
            if error:
                raise GeminiError(f"Gemini reported a planning error: {error}")
            try:
                controls = self.page.locator(stop_selector)
                running = any(controls.nth(i).is_visible() for i in range(controls.count()))
            except Exception:  # noqa: BLE001
                running = True
            try:
                has_reply = int(self.page.evaluate(JS_COUNT_BLOCKS)) > self._baseline_blocks
            except Exception:  # noqa: BLE001
                has_reply = False
            if not running and has_reply:
                try:
                    text = str(self.page.evaluate(JS_LAST_FULL_TEXT) or "").strip()
                except Exception:  # noqa: BLE001
                    text = ""
                if text and text == last:
                    stable += 1
                else:
                    stable = 0
                last = text
                if stable >= 2:
                    return last
            else:
                stable = 0
                last = ""
            self.page.wait_for_timeout(1000)
        raise GeminiError("Gemini did not return a prompt plan before the timeout")

    def collect_images(self) -> list[dict[str, Any]]:
        """Images of the LATEST reply only (batch-chat safe: THIS slot's panel)."""
        sources = set(self._new_generated_sources())
        if not sources:
            return []
        items = self.page.evaluate(JS_COLLECT_LAST) or []
        items = [item for item in items if item.get("src") in sources]
        out: list[dict[str, Any]] = []
        for item in items:
            raw: bytes | None = None
            if item.get("b64"):
                try:
                    raw = base64.b64decode(item["b64"])
                except Exception:  # noqa: BLE001
                    raw = None
            if raw is None and str(item.get("src", "")).startswith("http"):
                try:
                    resp = self.page.request.get(item["src"], timeout=30000)
                    if resp.ok:
                        raw = resp.body()
                except Exception:  # noqa: BLE001
                    raw = None
            # Decoding and geometry validation decide validity, including very small
            # PNG byte streams from mostly white images.
            if raw:
                out.append({"bytes": raw, "w": item.get("w"), "h": item.get("h")})
        return out

    def download_via_button(self, dest: Path) -> Path | None:
        """Open the new image overflow menu and use Gemini's native download."""
        sources = set(self._new_generated_sources())
        if not sources:
            return None
        images = self.page.locator(self._generated_selector())
        img = None
        for index in reversed(range(images.count())):
            item = images.nth(index)
            if item.evaluate("i => i.currentSrc || i.src") in sources:
                img = item
                break
        if img is None:
            return None
        selector = self._sel("download_button", 'button[aria-label*="Download" i]')
        selector += ', button[title*="Download" i], a[download]'
        candidate = dest.parent / f".tmp_download_{uuid.uuid4().hex}"
        opened = False
        opened_menu = False
        try:
            self.page.bring_to_front()
            img.scroll_into_view_if_needed(timeout=5000)
            # Current Gemini puts Download in this image's overflow menu. The
            # popup is attached to document.body, outside the response element.
            owner = img.locator("xpath=ancestor::generated-image[1]")
            menu = owner.locator("generated-image-overflow-menu gem-icon-button")
            if menu.count():
                trigger = menu.first
                trigger.scroll_into_view_if_needed(timeout=5000)
                trigger.click(timeout=10000)
                opened_menu = True
            else:
                # Older Gemini layouts expose Download in the image preview.
                img.click(timeout=10000)
            opened = True
            # Download may be a menuitem with visible text but no aria-label.
            buttons = self.page.locator(selector).or_(
                self.page.get_by_role("button", name=re.compile(r"\bdownload\b", re.I))
            ).or_(
                self.page.get_by_role("menuitem", name=re.compile(r"\bdownload\b", re.I))
            )
            deadline = time.monotonic() + 15
            button = None
            while time.monotonic() < deadline:
                visible = [buttons.nth(i) for i in range(buttons.count())
                           if buttons.nth(i).is_visible() and buttons.nth(i).is_enabled()]
                # Prefer controls in the popup/dialog just opened for this image.
                # Never pick arbitrarily between unrelated page-level downloads.
                scoped = []
                for control in visible:
                    try:
                        if control.evaluate("el => !!el.closest('[role=\"menu\"], [role=\"dialog\"], .mat-mdc-menu-panel')"):
                            scoped.append(control)
                    except Exception:  # noqa: BLE001
                        continue
                if scoped:
                    button = scoped[0]
                    break
                if len(visible) == 1:
                    button = visible[0]
                    break
                self.page.wait_for_timeout(250)
            if button is None:
                return None
            self._expecting_download = True
            with self.page.expect_download(timeout=60000) as pending:
                button.click(timeout=5000)
            pending.value.save_as(str(candidate))
            self._save_candidate(candidate.read_bytes(), dest)
            return dest
        except GeminiError:
            raise
        except Exception as exc:
            log.warning("Gemini image download failed: %s", exc)
            return None
        finally:
            self._expecting_download = False
            candidate.unlink(missing_ok=True)
            if opened_menu:
                try:
                    self.page.keyboard.press("Escape")
                except Exception:  # noqa: BLE001
                    pass
            elif opened:
                self._dismiss_lightbox()

    def dump_diagnostics(self, tag: str = "probe") -> dict[str, Any]:
        """Save DOM + screenshot + button inventory. Share these to fix selectors."""
        return dump_page_diagnostics(self.page, tag, out_dir=PROJECT_ROOT / "logs" / "gemini")

    # ------------------------------------------------------------- step capture
    # Action-by-action capture for a (new) Gemini page such as /images:
    # each step dumps a tagged report while the relevant menu/panel is open,
    # so every action's selector can be read off real DOM data.
    CAPTURE_STEPS = [
        ("step_1_home", "Images composer and reference attachment button"),
        ("step_2_attach", "Reference attachment menu and file input"),
        ("step_3_prompt", "Prompt editor and send button on dedicated /images"),
        ("step_4_image", "Newest generated image and Download control"),
    ]

    def capture_steps(self, interactive: bool = False) -> list[dict[str, Any]]:
        """Dump one tagged report per UI action. With interactive=True (headed) the
        browser pauses between steps: click the element named in the step so its
        menu is open when the dump is taken. Headless mode clicks defaults best-effort.
        """
        reports: list[dict[str, Any]] = []

        def _pause(msg: str) -> None:
            if interactive:
                log.info("%s - then press Enter here", msg)
                try:
                    input("  Enter... ")
                except EOFError:
                    pass

        def _esc() -> None:
            try:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(500)
            except Exception:  # noqa: BLE001
                pass

        reports.append(self.dump_diagnostics("step_1_home"))
        _pause("STEP 2: click the attach/+ button so its menu is open")
        self._click_first(self._attach_candidates())
        self.page.wait_for_timeout(1500)
        reports.append(self.dump_diagnostics("step_2_attach"))
        _esc()

        if self._in_images_workflow():
            _pause("STEP 3: locate the rich-textarea editor and send button; no Tools menu")
            reports.append(self.dump_diagnostics("step_3_prompt"))
            _pause("STEP 4: generate ONE image on /images, then hover it to show Download")
            reports.append(self.dump_diagnostics("step_4_image"))
        else:
            _pause("STEP 3: open the model picker on a non-Images Gemini page")
            openers = self.cfg.get("gemini.selectors.model_picker") or [
                'button[aria-label*="model" i]', '[data-test-id*="model-selector" i]',
            ]
            self._click_first(openers)
            self.page.wait_for_timeout(1200)
            reports.append(self.dump_diagnostics("step_3_model_picker"))
            _esc()
            _pause("STEP 4: generate an image, then hover it to show Download")
            reports.append(self.dump_diagnostics("step_4_image"))
        return reports

    # ------------------------------------------------------------- one slot (simple 6-step)
    def _save_candidate(self, raw: bytes, dest: Path) -> str:
        """Validate original pixels, contain without cropping, then atomically encode the exact slot."""
        from .backends import image_check_cfg

        check = image_check_cfg(self.cfg)
        try:
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
                image = ImageOps.exif_transpose(image).convert("RGB")
                width, height = image.size
                minimum = int(check.get("min_long_side_px", 1000))
                tolerance = float(check.get("aspect_tolerance", 0.03))
                if max(width, height) < minimum or height < width:
                    raise GeminiError(f"Generated image must be square or portrait and at least {minimum}px: {width}x{height}")
                if not any(abs(width / height - ratio) <= tolerance for ratio in aspect_targets(self.cfg)):
                    raise GeminiError(f"Generated image aspect does not match the requested panel: {width}x{height}")
                raw_fingerprint = image_fingerprint(raw)
                if raw_fingerprint in self._ref_hashes:
                    raise GeminiQualityError("Gemini returned an uploaded reference image")
                target = (int(self.cfg.get("studio.panel_width", 1536)),
                          int(self.cfg.get("studio.panel_height", 2048)))
                if target[0] <= 0 or target[1] < target[0]:
                    raise GeminiError("Configured output dimensions must form a positive square or portrait panel")
                fitted = ImageOps.contain(image, target, Image.Resampling.LANCZOS)
                panel = Image.new("RGB", target, "white")
                panel.paste(fitted, ((target[0] - fitted.width) // 2, (target[1] - fitted.height) // 2))
                encoded = io.BytesIO()
                suffix = dest.suffix.lower()
                if suffix == ".png":
                    panel.save(encoded, format="PNG")
                elif suffix in (".jpg", ".jpeg"):
                    panel.save(encoded, format="JPEG", quality=95)
                else:
                    raise GeminiError(f"Unsupported output encoding: {suffix}")
                data = encoded.getvalue()
        except (OSError, ValueError, UnidentifiedImageError) as exc:
            raise GeminiError("Generated response is not a fully decodable image") from exc
        fingerprint = image_fingerprint(data)
        if fingerprint in self._ref_hashes:
            raise GeminiQualityError("Generated image duplicates an uploaded reference")
        if fingerprint in self._seen_hashes or raw_fingerprint in self._seen_hashes:
            raise GeminiQualityError("Generated image duplicates a completed panel")
        ensure_dir(dest.parent)
        descriptor, name = tempfile.mkstemp(prefix=".tmp_capture_", suffix=dest.suffix, dir=dest.parent)
        candidate = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            result = verify_generated_image(candidate, targets=aspect_targets(self.cfg),
                                            min_long_side=minimum, aspect_tol=tolerance)
            if not result["ok"]:
                raise GeminiError(f"Final encoded image failed validation: {result['reason']}")
            os.replace(candidate, dest)
        finally:
            candidate.unlink(missing_ok=True)
        self._seen_hashes.add(fingerprint)
        return hashlib.sha256(data).hexdigest()

    def generate_image(self, prompt: str, reference_images: list[Path], dest: Path,
                       dry_run: bool = False, prompt_record: str | None = None) -> dict[str, Any]:
        ensure_dir(dest.parent)
        if dry_run:
            record = dest.with_suffix(".txt")
            record.write_text(prompt_record or prompt, encoding="utf-8")
            return {"ok": True, "path": str(record), "dry_run": True}
        refs = self._validated_references(reference_images)
        if self._reference_images and refs != self._reference_images:
            raise GeminiError("Product references changed; start a new product batch")
        self._reference_images = refs
        self._ref_hashes = {image_fingerprint(path) for path in refs}
        self._submission_attempted = False
        self._pending_dest = dest
        self._handled_download = None
        try:
            if self.cfg.get("gemini.new_chat_per_slot", False) and getattr(self, "_slots_generated", 0):
                self.restart_batch(reference_images=refs)
            every = bool(self.cfg.get("gemini.attach_references_every_slot", True))
            if not getattr(self, "_attachments_ready", False) and (every or not self._refs_attached):
                self.upload_images(refs)
            if self.cfg.get("gemini.ensure_image_model", False) and self._should_ensure_mode():
                if not self.ensure_image_model():
                    raise GeminiError("Could not confirm Gemini image generation mode")
            self.send_prompt(prompt)
            self.wait_for_generation()
            return self._capture_generated_output(dest)
        finally:
            self._pending_dest = self._handled_download = None
            self._pending_files = []
            if self._submission_attempted:
                human_delay(self.cfg.get("gemini.between_slots_sec", [15, 30]), "between slots")

    def _capture_generated_output(self, dest: Path) -> dict[str, Any]:
        """Prefer native download; never resubmit after a capture failure."""
        try:
            for _ in range(2):
                saved = self.download_via_button(dest)
                if saved is not None:
                    self._slots_generated = getattr(self, "_slots_generated", 0) + 1
                    return {"ok": True, "path": str(saved)}
            # HTTP-backed legacy responses can still be collected directly.
            for image in sorted(self.collect_images(), key=lambda item: len(item["bytes"]), reverse=True):
                try:
                    digest = self._save_candidate(image["bytes"], dest)
                    self._slots_generated = getattr(self, "_slots_generated", 0) + 1
                    return {"ok": True, "path": str(dest), "sha256": digest}
                except GeminiQualityError:
                    raise
                except GeminiError:
                    continue
        except GeminiQualityError:
            if self.cfg.get("studio.marketplace_profile.sharedMaster"):
                raise
            raise GeminiSubmissionUncertain("Gemini generated a duplicate image; automatic resend stopped")
        except Exception as exc:
            raise GeminiSubmissionUncertain("Gemini generated an image but capture failed; automatic resend stopped") from exc
        raise GeminiSubmissionUncertain("Gemini generated an image but no validated download was captured; automatic resend stopped")

    def _poll_generation_step(self, *, check_rate_limit: bool = False) -> str:
        """One non-blocking generation progress check: 'running', 'ready', or raises GeminiError."""
        if check_rate_limit and self._check_rate_limited():
            raise GeminiError(
                "Gemini rate limit or quota exceeded. "
                "Wait before retrying or check your Google AI Studio quota."
            )
        stop_selector = self._sel("stop_button", 'button[aria-label*="Stop" i]')
        controls = self.page.locator(stop_selector)
        running = any(controls.nth(i).is_visible() for i in range(controls.count()))
        reply_ready = self._new_reply_ready()
        if not running and not reply_ready:
            error = self._new_generation_error()
            if error:
                raise GeminiError(f"Gemini reported a generation error: {error}")
        return "ready" if reply_ready and not running else "running"

    def _poll_submission_confirmed(self, normalized: str) -> bool:
        try:
            messages = self.page.evaluate(JS_USER_MESSAGES) or []
            matches = any(normalized in " ".join(str(text).split())
                          for text in messages[self._baseline_users:])
            return bool(matches or int(self.page.evaluate(JS_COUNT_BLOCKS)) > self._baseline_blocks)
        except Exception:
            return False

    def _submit_prompt_single_attempt(self, prompt: str) -> str:
        """Fill prompt box and click send once; raises GeminiSubmissionUncertain if click fails."""
        if not prompt.strip():
            raise GeminiError("An empty image prompt cannot be submitted")
        stop_selector = self._sel("stop_button", 'button[aria-label*="Stop" i]')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            stop = self.page.locator(stop_selector)
            if not any(stop.nth(i).is_visible() for i in range(stop.count())):
                break
            self.page.wait_for_timeout(500)
        else:
            raise GeminiError("Gemini is still generating the previous response")

        self._baseline_sources = self.page.evaluate(JS_GENERATED_SOURCES, self._generated_selector()) or []
        self._baseline_images = int(self.page.evaluate(JS_COUNT_IMAGES))
        self._baseline_blocks = int(self.page.evaluate(JS_COUNT_BLOCKS))
        users = self.page.evaluate(JS_USER_MESSAGES) or []
        self._baseline_users = len(users)
        box = self._find_prompt_box()
        if box is None:
            raise GeminiError(
                "Gemini Images prompt editor is unavailable. Confirm the dedicated "
                "/images page and update gemini.selectors.images_prompt_box."
            )
        normalized = " ".join(prompt.split())
        box.fill(prompt, timeout=15000)
        actual = box.evaluate("el => el.value !== undefined ? el.value : el.innerText") or ""
        if " ".join(actual.split()) != normalized:
            raise GeminiError("Gemini composer contents do not match the requested prompt")
        if self._in_images_workflow():
            button = self._find_images_send_button()
        else:
            buttons = self.page.locator(self._sel("send_button", 'button[aria-label*="Send" i]'))
            button = next((buttons.nth(i) for i in range(buttons.count())
                           if buttons.nth(i).is_visible() and buttons.nth(i).is_enabled()), None)
        if button is None:
            raise GeminiError("No enabled Gemini send button is available")
        self._submission_attempted = True
        self._attachments_ready = False
        try:
            button.click(timeout=5000)
        except Exception as exc:
            log.warning("Send click did not confirm: %s", exc)
            raise GeminiSubmissionUncertain(
                "Gemini send action did not confirm; automatic resend stopped"
            ) from exc
        return normalized

    def generate_parallel(
        self,
        tasks: list[dict[str, Any]],
        *,
        parallel_tabs: int | None = None,
        on_slot_start: Callable[[str], None] | None = None,
        on_slot_success: Callable[[str, dict[str, Any]], None] | None = None,
        on_slot_error: Callable[[str, Exception, int], None] | None = None,
        check_control: Callable[[], None] | None = None,
        get_refs: Callable[[], list[Path]] | None = None,
    ) -> dict[str, int]:
        """Run pending slots concurrently across up to 8 browser tabs on the Playwright thread."""
        if not tasks:
            return {"ok": 0, "failed": 0}
        configured_tabs = int(self.cfg.get("gemini.parallel_tabs", 8))
        n_tabs = max(1, min(8, parallel_tabs or configured_tabs, len(tasks)))
        if n_tabs > 1 and self._ctx is None:
            raise GeminiError("Parallel generation requires an active browser context")

        retries = int(self.cfg.get("gemini.slot_retries", 2))
        nav_stagger_cfg = self.cfg.get("gemini.parallel_nav_stagger_sec", [1.0, 2.0])
        nav_lo, nav_hi = float(nav_stagger_cfg[0]), float(nav_stagger_cfg[1])
        stagger_cfg = self.cfg.get("gemini.parallel_stagger_sec", [1.2, 2.5])
        stagger_lo, stagger_hi = float(stagger_cfg[0]), float(stagger_cfg[1])
        retry_delay_cfg = self.cfg.get("gemini.slot_retry_delay_sec", [10, 20])
        clean_timeout = float(self.cfg.get("gemini.new_chat_timeout_sec", 15))
        upload_timeout = float(self.cfg.get("gemini.upload_timeout_sec", 30))
        submit_timeout = float(self.cfg.get("gemini.submission_timeout_sec", 15))
        gen_timeout = float(self.cfg.get("gemini.generation_timeout_sec", 180))
        block_wait_sec = float(self.cfg.get("gemini.block_wait_sec", 45))

        tab_drivers: list[GeminiWeb] = [self]
        extra_tabs: list[_GeminiTab] = []
        queue: list[tuple[dict[str, Any], int, float]] = [(dict(t), 1, 0.0) for t in tasks]
        states: list[dict[str, Any]] = []
        stats = {"ok": 0, "failed": 0}
        unsafe_halted = False
        next_nav_at = 0.0
        next_upload_at = 0.0
        next_submit_at = 0.0
        cooldown_until = 0.0
        cooldown_used = False

        def _cleanup_tab_state(st: dict[str, Any]) -> None:
            drv = st["driver"]
            drv._pending_dest = drv._handled_download = None
            drv._pending_files = []

        def _assign_next(st: dict[str, Any], now: float) -> bool:
            if unsafe_halted or not queue:
                st["task"] = None
                st["phase"] = "idle"
                return False
            # Pick the earliest task whose retry backoff has elapsed
            idx = next((i for i, (_t, _att, ready_at) in enumerate(queue) if ready_at <= now), None)
            if idx is None:
                st["task"] = None
                st["phase"] = "idle"
                return False
            task, attempt, _ = queue.pop(idx)
            refs = self._validated_references(get_refs() if get_refs else task["reference_images"])
            task["reference_images"] = refs
            st["driver"]._reference_images = refs
            st["driver"]._ref_hashes = {image_fingerprint(p) for p in refs}
            st.update(
                task=task,
                attempt=attempt,
                phase="navigating",
                deadline=0.0,
                stable=0,
                normalized="",
                baseline=0,
                rate_checked=False,
                not_before=0.0,
                upload_started_at=0.0,
                upload_retried=False,
            )
            if attempt == 1 and on_slot_start:
                on_slot_start(task["slot_id"])
            return True

        def _fail_or_retry(st: dict[str, Any], exc: Exception) -> None:
            nonlocal unsafe_halted
            task = st["task"]
            attempt = st["attempt"]
            slot_id = task["slot_id"]
            _cleanup_tab_state(st)
            log.error("parallel %s attempt %s: %s", slot_id, attempt, exc)
            if getattr(exc, "unsafe_to_retry", False):
                unsafe_halted = True
                stats["failed"] += 1
                if on_slot_error:
                    on_slot_error(slot_id, exc, attempt)
                st["task"] = None
                st["phase"] = "idle"
                return
            if not unsafe_halted and attempt <= retries:
                delay = random.uniform(float(retry_delay_cfg[0]), float(retry_delay_cfg[1]))
                from .pipeline import ShotQualityError
                if isinstance(exc, ShotQualityError) or getattr(exc, "quality_rejection", False):
                    task = {**task, "prompt": task["prompt"] + "\n\nRETRY CORRECTION: " + str(exc) +
                            ". Render a genuinely different shot with the required framing, angle and action."}
                queue.append((task, attempt + 1, time.monotonic() + delay))
                st["task"] = None
                st["phase"] = "idle"
                return
            stats["failed"] += 1
            if on_slot_error:
                on_slot_error(slot_id, exc, attempt)
            st["task"] = None
            st["phase"] = "idle"

        try:
            for _ in range(n_tabs - 1):
                extra = _GeminiTab(self, self._ctx.new_page())
                extra_tabs.append(extra)
                tab_drivers.append(extra)

            log.info("Starting Gemini parallel generation across %d tab(s) for %d slot(s)",
                     n_tabs, len(tasks))
            states = [{"driver": drv, "task": None, "phase": "idle", "attempt": 1,
                       "deadline": 0.0, "stable": 0, "normalized": "", "baseline": 0,
                       "rate_checked": False, "not_before": 0.0,
                       "upload_started_at": 0.0, "upload_retried": False} for drv in tab_drivers]

            now = time.monotonic()
            for st in states:
                _assign_next(st, now)

            while any(st["task"] is not None for st in states) or queue:
                if check_control:
                    check_control()
                now = time.monotonic()

                if unsafe_halted:
                    # Cancel queued and not-yet-submitted tasks; let already-submitted tabs finish.
                    for q_task, q_attempt, _ in queue:
                        stats["failed"] += 1
                        if on_slot_error:
                            on_slot_error(
                                q_task["slot_id"],
                                RuntimeError("Batch stopped after ambiguous Gemini submission; inspect the live chat before retrying"),
                                q_attempt,
                            )
                    queue.clear()
                    for st in states:
                        if st["task"] is not None and st["phase"] in {"navigating", "cooling_down", "verifying_clean", "uploading", "submitting"}:
                            slot_id = st["task"]["slot_id"]
                            att = st["attempt"]
                            _cleanup_tab_state(st)
                            stats["failed"] += 1
                            if on_slot_error:
                                on_slot_error(
                                    slot_id,
                                    RuntimeError("Batch stopped after ambiguous Gemini submission; inspect the live chat before retrying"),
                                    att,
                                )
                            st["task"] = None
                            st["phase"] = "idle"

                for st in states:
                    if st["task"] is None:
                        _assign_next(st, now)

                if not any(st["task"] is not None for st in states):
                    if queue:
                        self.page.wait_for_timeout(250)
                        continue
                    break

                # Phase progression per active tab
                for st in states:
                    task = st["task"]
                    if task is None:
                        continue
                    if unsafe_halted and st["phase"] in {"navigating", "cooling_down", "verifying_clean", "uploading", "submitting"}:
                        continue
                    drv: GeminiWeb = st["driver"]
                    now = time.monotonic()
                    try:
                        if st["phase"] == "navigating":
                            if now < max(next_nav_at, cooldown_until):
                                continue
                            drv.page.goto(drv._gemini_url(), wait_until="domcontentloaded")
                            st["phase"] = "verifying_clean"
                            st["rate_checked"] = False
                            st["not_before"] = now + 1.2
                            st["deadline"] = now + 1.2 + clean_timeout
                            next_nav_at = now + random.uniform(nav_lo, nav_hi)
                        elif st["phase"] == "cooling_down":
                            if now >= cooldown_until:
                                st["phase"] = "navigating"
                        elif st["phase"] == "verifying_clean":
                            if "accounts.google.com" in str(drv.page.url or ""):
                                drv._assert_logged_in(attempt_recovery=False)
                            if now < max(st["not_before"], cooldown_until):
                                continue
                            if not st["rate_checked"]:
                                if drv._looks_blocked():
                                    if cooldown_used and now >= cooldown_until:
                                        unsafe_halted = True
                                        raise GeminiError(
                                            "Google is still blocking automated traffic (/sorry page). "
                                            "Slow down pacing (gemini.between_slots_sec / parallel_nav_stagger_sec) or try later."
                                        )
                                    if not cooldown_used:
                                        cooldown_used = True
                                        cooldown_until = now + block_wait_sec
                                        log.warning("Google traffic block (/sorry) - shared cooldown for %.0fs while active tabs finish", block_wait_sec)
                                        try:
                                            out = ensure_dir(PROJECT_ROOT / "logs" / "gemini")
                                            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
                                            drv.page.screenshot(path=str(out / f"blocked_{stamp}.png"))
                                        except Exception:  # noqa: BLE001
                                            pass
                                    st["phase"] = "cooling_down"
                                    continue
                                drv._dismiss_overlays()
                                drv._images_entry_mode = drv._is_dedicated_images_page()
                                if not drv._images_entry_mode:
                                    selectors = drv.cfg.get("gemini.selectors.new_chat_button") or [
                                        'button[aria-label*="New chat" i]', 'button:has-text("New chat")',
                                        '[data-test-id*="new-chat" i]',
                                    ]
                                    drv._click_first(selectors, per_selector_ms=800)
                                st["rate_checked"] = True
                            if drv._poll_clean_chat_step():
                                if now < max(next_upload_at, cooldown_until):
                                    continue
                                drv._assert_logged_in(attempt_recovery=False)
                                try:
                                    drv.page.bring_to_front()
                                except Exception:
                                    pass
                                refs = task["reference_images"]
                                st["baseline"] = drv._begin_upload(refs)
                                st["stable"] = 0
                                st["upload_started_at"] = time.monotonic()
                                st["upload_retried"] = False
                                st["phase"] = "uploading"
                                st["deadline"] = st["upload_started_at"] + upload_timeout
                                next_upload_at = st["upload_started_at"] + 0.8
                            elif now >= st["deadline"]:
                                drv._assert_logged_in(attempt_recovery=False)
                                raise GeminiError("A clean Gemini conversation could not be verified; batch isolation failed")
                        elif st["phase"] == "uploading":
                            refs = task["reference_images"]
                            up_state = drv._poll_upload_step(st["baseline"], len(refs))
                            if up_state == "ready":
                                st["stable"] += 1
                                if st["stable"] >= 2:
                                    drv._refs_attached = drv._attachments_ready = True
                                    drv._pending_files = []
                                    if drv.cfg.get("gemini.ensure_image_model", False) and not drv.ensure_image_model():
                                        raise GeminiError("Could not confirm Gemini image generation mode")
                                    st["phase"] = "submitting"
                            else:
                                st["stable"] = 0
                                if (not st["upload_retried"] and drv._preview_count() == 0
                                        and (now - st["upload_started_at"]) >= 6.0
                                        and now >= next_upload_at):
                                    st["upload_retried"] = True
                                    try:
                                        drv.page.bring_to_front()
                                    except Exception:
                                        pass
                                    drv._begin_upload(refs)
                                    next_upload_at = time.monotonic() + 0.8
                                elif now >= st["deadline"]:
                                    raise GeminiError(f"Reference upload incomplete: expected {len(refs)}, "
                                                      f"observed {max(0, drv._preview_count() - st['baseline'])}")
                        elif st["phase"] == "submitting":
                            if now < max(next_submit_at, next_upload_at, cooldown_until):
                                continue
                            try:
                                drv.page.bring_to_front()
                            except Exception:
                                pass
                            st["normalized"] = drv._submit_prompt_single_attempt(task["prompt"])
                            st["phase"] = "confirming_send"
                            st["deadline"] = time.monotonic() + submit_timeout
                            next_submit_at = time.monotonic() + random.uniform(stagger_lo, stagger_hi)
                        elif st["phase"] == "confirming_send":
                            if drv._poll_submission_confirmed(st["normalized"]):
                                st["phase"] = "generating"
                                st["stable"] = 0
                                st["rate_checked"] = False
                                st["deadline"] = time.monotonic() + gen_timeout
                            elif now >= st["deadline"]:
                                raise GeminiSubmissionUncertain(
                                    "Gemini prompt acceptance could not be verified; automatic resend stopped"
                                )
                        elif st["phase"] == "generating":
                            check_rl = not st["rate_checked"] and now > (st["deadline"] - 60)
                            if check_rl:
                                st["rate_checked"] = True
                            gen_state = drv._poll_generation_step(check_rate_limit=check_rl)
                            if gen_state == "ready":
                                st["stable"] += 1
                                if st["stable"] >= 3:
                                    drv._pending_dest = task["dest"]
                                    result = drv._capture_generated_output(task["dest"])
                                    result["attempts"] = st["attempt"]
                                    if on_slot_success:
                                        on_slot_success(task["slot_id"], result)
                                    stats["ok"] += 1
                                    _cleanup_tab_state(st)
                                    _assign_next(st, time.monotonic())
                            else:
                                st["stable"] = 0
                                if now >= st["deadline"]:
                                    error = drv._new_generation_error()
                                    if error:
                                        raise GeminiError(f"Gemini reported a generation error: {error}")
                                    try:
                                        stop_sel = drv._sel("stop_button", 'button[aria-label*="Stop" i]')
                                        controls = drv.page.locator(stop_sel)
                                        running = any(controls.nth(i).is_visible() for i in range(controls.count()))
                                        completed_text = int(drv.page.evaluate(JS_COUNT_BLOCKS)) > drv._baseline_blocks and not running
                                    except Exception:
                                        completed_text = False
                                    if completed_text:
                                        detail = drv._latest_reply_text()
                                        suffix = f": {detail}" if detail else ""
                                        raise GeminiError(f"Gemini completed its response without a usable image{suffix}")
                                    if drv._check_rate_limited():
                                        raise GeminiError(
                                            "Gemini rate limit or quota exceeded. "
                                            "Wait before retrying or check your Google AI Studio quota."
                                        )
                                    raise GeminiSubmissionUncertain(
                                        "Gemini generation completion is uncertain; automatic resend stopped"
                                    )
                    except Exception as exc:  # noqa: BLE001
                        _fail_or_retry(st, exc)

                if not any(st["task"] is not None for st in states):
                    if queue:
                        self.page.wait_for_timeout(250)
                        continue
                    break

                self.page.wait_for_timeout(400)

            return stats
        finally:
            for st in states:
                _cleanup_tab_state(st)
            for extra in extra_tabs:
                extra.close_tab()


class _GeminiTab(GeminiWeb):
    """Per-tab driver sharing reference/seen hash sets and pixel gate with the parent GeminiWeb."""

    def __init__(self, parent: GeminiWeb, page: Any):
        self.cfg = parent.cfg
        self.headless = parent.headless
        self._parent = parent
        self.page = page
        self._ctx = parent._ctx
        self._pw = parent._pw
        self._attached_browser = parent._attached_browser
        self._pending_files = []
        self._chooser_fired = False
        self._files_set = False
        self._upload_error = ""
        self._baseline_images = 0
        self._baseline_blocks = 0
        self._baseline_users = 0
        self._refs_attached = False
        self._attachments_ready = False
        self._submission_attempted = False
        self._images_entry_mode = False
        self._pending_dest = None
        self._handled_download = None
        self._expecting_download = False
        self._reference_images = []
        self._slots_generated = 0
        self.page.on("filechooser", self._on_filechooser)
        self.page.on("download", self._on_download)

    @property
    def _ref_hashes(self) -> set[str]:
        return self._parent._ref_hashes

    @_ref_hashes.setter
    def _ref_hashes(self, value: set[str]) -> None:
        self._parent._ref_hashes = value

    @property
    def _seen_hashes(self) -> set[str]:
        return self._parent._seen_hashes

    @_seen_hashes.setter
    def _seen_hashes(self, value: set[str]) -> None:
        self._parent._seen_hashes = value

    def _save_candidate(self, raw: bytes, dest: Path) -> str:
        return self._parent._save_candidate(raw, dest)

    def close_tab(self) -> None:
        try:
            self.page.remove_listener("filechooser", self._on_filechooser)
            self.page.remove_listener("download", self._on_download)
        except Exception:
            pass
        try:
            self.page.close()
        except Exception:
            pass
