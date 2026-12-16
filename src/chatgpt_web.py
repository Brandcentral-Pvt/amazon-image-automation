"""Playwright driver for image creation through a signed-in ChatGPT website session.

This driver does not use an OpenAI API key. It attaches to the operator's local
Chrome CDP session and automates the ChatGPT web UI. ChatGPT's DOM and image
availability can change; selectors are configurable and live operation must be
validated by the operator.
"""
from __future__ import annotations

import base64
import time
import uuid
from pathlib import Path
from typing import Any

from .config import Config
from .utils import image_fingerprint, log


class ChatGPTError(RuntimeError):
    """A ChatGPT UI or image-generation operation failed."""


class ChatGPTSubmissionUncertain(ChatGPTError):
    """The request may have been accepted; retrying could make a duplicate image."""

    unsafe_to_retry = True


class ChatGPTLimitReached(ChatGPTError):
    """The account's plan allowance is used up; retries and later slots cannot succeed."""

    stops_batch = True


# chatgpt.com serves different message markups to different sessions. Seen live:
#   signed in:   h4[data-conversation-role=user|assistant] headings. A text
#                reply is div[data-chatgpt-assistant-response]; a generated
#                image is a separate gallery beside the assistant heading, and
#                the exchange carries data-talvt-turn-state=complete when done.
#   signed out:  li[data-message-role=user|assistant], the reply carrying
#                data-message-streaming, then data-message-complete
# data-message-author-role is the long-standing markup. All are accepted so a
# rollout does not break runs.
ASSISTANT = ('[data-chatgpt-assistant-response], [data-message-role="assistant"], '
             '[data-message-author-role="assistant"]')
USER = ('[data-conversation-role="user"], [data-message-role="user"], '
        '[data-message-author-role="user"]')


def _outermost(selector: str) -> str:
    """JS expression: matches of selector that are not nested in another match."""
    return ("Array.from(document.querySelectorAll('%s')).filter("
            "el => !(el.parentElement && el.parentElement.closest('%s')))" % (selector, selector))


# JS expression for the assistant replies in order. Where the page has role
# headings, a reply is the largest block that holds the assistant heading and no
# other heading, so it covers text and generated images alike.
_REPLIES = r"""(() => {
  const heads = Array.from(document.querySelectorAll('[data-conversation-role="assistant"]'));
  if (!heads.length) return %s;
  return heads.map(head => {
    let el = head;
    while (el.parentElement && el.parentElement !== document.body
           && el.parentElement.querySelectorAll('[data-conversation-role]').length === 1) el = el.parentElement;
    return el;
  });
})()""" % _outermost(ASSISTANT)

COUNT_ASSISTANT = "() => %s.length" % _REPLIES
COUNT_USER = "() => %s.length" % _outermost(USER)
LAST_ASSISTANT_TEXT = r"""() => {
  const nodes = %s;
  if (!nodes.length) return '';
  const reply = nodes[nodes.length - 1];
  let text = (reply.innerText || '').trim();
  // Screen-reader heading such as "ChatGPT said:" is not part of the reply.
  const heading = reply.querySelector('[data-conversation-role]');
  const label = heading ? (heading.innerText || '').trim() : '';
  if (label && text.startsWith(label)) text = text.slice(label.length).trim();
  return text;
}""" % _REPLIES
# The reply is still being produced according to the page's own state markers.
LAST_ASSISTANT_STREAMING = r"""() => {
  const nodes = %s;
  if (nodes.length && nodes[nodes.length - 1].hasAttribute('data-message-streaming')) return true;
  // The newest exchange states its own progress, with or without a reply block.
  const turns = document.querySelectorAll('[data-talvt-turn-state]');
  return turns.length ? turns[turns.length - 1].getAttribute('data-talvt-turn-state') !== 'complete' : false;
}""" % _REPLIES
# JS expression for the finished images of the reply after `baseline` earlier
# ones. A freshly generated image is not always inside a recognisable reply
# block until the chat is reloaded, so in a new conversation (baseline 0) the
# site's own generated-image elements also count: nothing older can be there.
_REPLY_IMAGES = r"""((baseline) => {
  const done = img => img.complete && img.naturalWidth >= 200 && img.naturalHeight >= 200;
  const nodes = %s;
  let images = nodes.length > baseline
    ? Array.from(nodes[nodes.length - 1].querySelectorAll('img')).filter(done) : [];
  if (!images.length && baseline === 0)
    images = Array.from(document.querySelectorAll(
      '[data-testid^="generated-image"] img, img[alt^="Generated image"]')).filter(done);
  return images;
})""" % _REPLIES
REPLY_IMAGE_SOURCES = r"""(baseline) => %s(baseline)
  .map(img => (img.currentSrc || img.src || '') + '|' + img.naturalWidth + 'x' + img.naturalHeight)""" % _REPLY_IMAGES
# Attachments of the composer that owns the prompt box. The site empties the
# file input once it takes the files, so its own previews are the evidence.
COMPOSER_ATTACHMENTS = r"""() => {
  const editor = document.querySelector('#mobile-composer-prompt, #prompt-textarea')
    || document.querySelector('form [contenteditable="true"], form textarea');
  const form = (editor && editor.closest('form')) || document.querySelector('form');
  if (!form) return {removable: 0, previews: 0, files: 0, pending: 0};
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return {
    removable: Array.from(form.querySelectorAll('button[aria-label^="Remove" i]')).filter(visible).length,
    previews: Array.from(form.querySelectorAll('img')).filter(img => {
      const r = img.getBoundingClientRect(); return r.width >= 32 && r.height >= 32; }).length,
    files: Array.from(form.querySelectorAll('input[type=file]'))
      .reduce((n, input) => n + (input.files ? input.files.length : 0), 0),
    // The older composer draws an SVG ring on each preview while it uploads.
    pending: form.querySelectorAll('[role=progressbar], [aria-label^="Uploading" i]').length
      + (form.hasAttribute('data-chatgpt-composer') ? form.querySelectorAll('circle').length : 0),
  };
}"""
# The clickable preview of the newest reply's generated image. Clicking it opens
# ChatGPT's viewer, whose Download button saves the original file.
LAST_REPLY_IMAGE = r"""(baseline) => {
  const images = %s(baseline);
  if (!images.length) return null;
  const image = images[images.length - 1];
  return image.closest('button, [role=button]') || image;
}""" % _REPLY_IMAGES
DOWNLOAD_BUTTON = ('[role="dialog"] button[aria-label*="Download" i], '
                   'button[aria-label*="Download" i], a[download]')
# Visible wording of the plan's upload allowance notice, for example the attach
# menu entry "Get Plus for more uploads / Or wait 23 hours to upload again".
UPLOAD_LIMIT = r"""() => {
  const pattern = /(get plus for more uploads|wait .{1,40} to upload again|upload limit|reached (your|the) .{0,30}upload)/i;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const hits = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = (node.nodeValue || '').trim();
    if (!text || !pattern.test(text) || !node.parentElement) continue;
    const r = node.parentElement.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) hits.push(text.slice(0, 120));
  }
  return hits.slice(0, 3).join('. ');
}"""
# The composer has several file inputs (camera, photos, photos or videos,
# files). References need one that accepts many images at once.
BEST_FILE_INPUT = r"""(inputs) => {
  const score = input => {
    const accept = (input.getAttribute('accept') || '').toLowerCase();
    if (!input.multiple) return 0;
    if (accept === 'image/*') return 4;
    if (accept.includes('image')) return 3;
    return accept ? 1 : 2;
  };
  let best = 0;
  inputs.forEach((input, index) => { if (score(input) > score(inputs[best])) best = index; });
  return best;
}"""
COLLECT_IMAGES = r"""async (baseline) => {
  const imgs = __REPLY_IMAGES__(baseline);
  const out = [];
  for (const img of imgs) {
    const src = img.currentSrc || img.src || '';
    if (!src) continue;
    let b64 = '';
    try {
      const response = await fetch(src, {credentials: 'include'});
      if (response.ok) {
        const bytes = new Uint8Array(await response.arrayBuffer());
        let binary = '';
        for (let i = 0; i < bytes.length; i += 8192)
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        b64 = btoa(binary);
      }
    } catch (_) {}
    out.push({src, b64, w: img.naturalWidth, h: img.naturalHeight});
  }
  return out;
}""".replace("__REPLY_IMAGES__", _REPLY_IMAGES)


PROMPT_BOX = '#prompt-textarea, [contenteditable="true"][data-placeholder]'

# chatgpt.com serves a composer to signed-out visitors too, so a visible editor
# does not prove a session. The signed-out page always offers these controls.
SIGNED_OUT = r"""() => {
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  // The same prompt appears as a dialog when a signed-out visitor exceeds a limit.
  return Array.from(document.querySelectorAll('button, a')).some(el => visible(el)
      && /^(log in|sign up|sign up for free)$/i.test((el.innerText || '').trim()))
    || Array.from(document.querySelectorAll('[role=dialog]')).some(el => visible(el)
      && /^log in or sign up/i.test((el.innerText || '').trim()));
}"""

SIGN_IN_HELP = ("ChatGPT is signed out in the dedicated Chrome profile. Close that Chrome, run "
                "'python run.py login', sign in to chatgpt.com, close the window, then run "
                "'python run.py browser-start'.")


def prompt_box_selectors(cfg: Config) -> tuple[str, ...]:
    configured = str(cfg.get("chatgpt.selectors.prompt_box", PROMPT_BOX) or PROMPT_BOX)
    return (configured, '[contenteditable="true"][role="textbox"]', '#prompt-textarea',
            '#mobile-composer-prompt', 'textarea[aria-label="Chat with ChatGPT"]')


def signed_out(page) -> bool:
    """True when the page shows ChatGPT's Log in / Sign up controls."""
    try:
        return bool(page.evaluate(SIGNED_OUT))
    except Exception:
        return False


class ChatGPTWeb:
    """ChatGPT web driver supporting per-user browser windows and parallel tab generation."""

    supports_planning = True
    supports_parallel = True

    def __init__(self, cfg: Config, headless: bool = False, user_id: str | None = None):
        self.cfg, self.headless = cfg, headless
        self.user_id = user_id
        self.page = None
        self._ctx = None
        self._pw = None
        self._attached_browser = None
        self._owned_page = False
        self._baseline_assistant = 0
        self._baseline_user = 0
        self._validator = None
        self._ref_hashes: set[str] = set()
        self._pending_files: list[Path] = []
        self._chooser_error = ""
        self._chooser_fired = False
        # Parallel tab management
        self._parallel_pages: list = []
        self._parallel_baselines: dict[int, tuple[int, int]] = {}

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.close()

    def _sel(self, name: str, default: str = "") -> str:
        return str(self.cfg.get(f"chatgpt.selectors.{name}", default) or default)

    def _url(self) -> str:
        return str(self.cfg.get("chatgpt.url", "https://chatgpt.com/") or "https://chatgpt.com/")

    def start(self) -> None:
        from playwright.sync_api import sync_playwright
        from .browser import launch_gemini_context

        self._pw = sync_playwright().start()
        try:
            # Reuse the already-authorized, loopback-only Chrome session. The
            # browser profile may have both Google and ChatGPT signed in.
            self._ctx, self._attached_browser = launch_gemini_context(
                self._pw, self.cfg, headless=self.headless)
            self.page = self._ctx.new_page()
            self._owned_page = True
            self.page.on("filechooser", self._on_filechooser)
            self.page.goto(self._url(), wait_until="domcontentloaded")
            self.page.wait_for_timeout(1800)
            if signed_out(self.page):
                raise ChatGPTError(SIGN_IN_HELP)
            if not self._editor_visible():
                raise ChatGPTError(
                    "ChatGPT's composer is unavailable. Sign in to chatgpt.com in the "
                    "same Chrome profile used by the local CDP session, then retry. "
                    "If the UI changed, update chatgpt.selectors.prompt_box."
                )
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            if self.page:
                try:
                    self.page.remove_listener("filechooser", self._on_filechooser)
                except Exception:
                    pass
                if self._owned_page:
                    try:
                        self.page.close()
                    except Exception:
                        pass
            # In CDP mode do not close the user's Chrome context or browser.
            if self._ctx and not self._attached_browser:
                self._ctx.close()
        finally:
            if self._pw:
                self._pw.stop()
            self.page = self._ctx = self._pw = self._attached_browser = None
            self._pending_files = []

    def _editor(self):
        for selector in prompt_box_selectors(self.cfg):
            try:
                loc = self.page.locator(selector).first
                if loc.count() and loc.is_visible(timeout=600):
                    return loc
            except Exception:
                continue
        return None

    def _editor_visible(self) -> bool:
        return self._editor() is not None

    def _on_filechooser(self, chooser) -> None:
        self._chooser_fired = True
        if self._pending_files:
            try:
                chooser.set_files([str(path) for path in self._pending_files])
            except Exception as exc:
                self._chooser_error = str(exc)

    def _new_chat(self) -> None:
        """Open a verified empty conversation for exactly one request.

        The site root is ChatGPT's new-chat surface. Loading it does not depend
        on a sidebar control that may be collapsed, renamed, or leave the
        previous conversation on screen.
        """
        self.page.goto(self._url(), wait_until="domcontentloaded")
        deadline = time.monotonic() + 20
        while not self._editor_visible():
            if time.monotonic() >= deadline:
                raise ChatGPTError("Could not open a clean ChatGPT conversation")
            self.page.wait_for_timeout(300)
        # The editor is drawn before the page has attached its handlers.
        try:
            self.page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
        self.page.wait_for_timeout(1500)
        # A session can expire between slots of a long batch.
        if signed_out(self.page):
            raise ChatGPTError(SIGN_IN_HELP)
        if self._user_count() or self._assistant_count():
            raise ChatGPTError("ChatGPT did not open an empty conversation")

    def _file_input(self):
        """The upload input that takes several images, not the single-shot camera input."""
        for selector in (self._sel("file_input", 'input[type="file"]'), 'input[type="file"]'):
            try:
                loc = self.page.locator(selector)
                if not loc.count():
                    continue
                index = int(loc.evaluate_all(BEST_FILE_INPUT))
                return loc.nth(index)
            except Exception:
                continue
        return None

    def _upload_images(self, paths: list[Path]) -> None:
        paths = [Path(path) for path in paths]
        limit = int(self.cfg.get("chatgpt.max_reference_images", 6))
        if not paths or len(paths) > limit:
            raise ChatGPTError(f"Expected 1 to {limit} reference images; got {len(paths)}")
        for path in paths:
            if not path.is_file():
                raise ChatGPTError(f"Reference image is missing: {path}")
            try:
                image_fingerprint(path)
            except Exception as exc:
                raise ChatGPTError(f"Reference image cannot be decoded: {path.name}") from exc

        self._pending_files, self._chooser_error = paths, ""
        self._chooser_fired = False
        upload = self._file_input()
        if upload is not None:
            try:
                upload.set_input_files([str(path) for path in paths], timeout=5000)
            except Exception:
                upload = None
        if upload is None:
            attach = self._sel("attach_button", 'button[aria-label*="Attach" i], button[aria-label*="Add files" i], button[data-testid*="composer-plus" i]')
            try:
                button = self.page.locator(attach).first
                if not button.count() or not button.is_visible(timeout=1500):
                    raise ChatGPTError("ChatGPT attachment control is unavailable")
                button.click(timeout=3000)
                self.page.wait_for_timeout(250)
                if not self._chooser_fired:
                    menu = self._sel("upload_menu_item", '[role="menuitem"]:has-text("Upload from computer"), [role="menuitem"]:has-text("Upload file"), button:has-text("Upload from computer")')
                    item = self.page.locator(menu).first
                    if item.count() and item.is_visible(timeout=1000):
                        item.click(timeout=1500)
                if not self._chooser_fired:
                    upload = self._file_input()
                    if upload is None:
                        raise ChatGPTError("ChatGPT did not expose a file upload control")
                    upload.set_input_files([str(path) for path in paths], timeout=5000)
            except ChatGPTError:
                raise
            except Exception as exc:
                raise ChatGPTError(f"Could not upload product references: {exc}") from exc

        # The composer must show exactly this set, finished uploading, on two
        # consecutive checks before the prompt is submitted.
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.upload_timeout_sec", 45))
        last_count, settled = -1, 0
        attached_at, reattached = time.monotonic(), 0
        while time.monotonic() < deadline:
            if self._chooser_error:
                raise ChatGPTError(f"Reference upload failed: {self._chooser_error}")
            try:
                state = self.page.evaluate(COMPOSER_ATTACHMENTS)
                last_count = int(state["removable"] or state["previews"] or state["files"])
                settled = settled + 1 if last_count == len(paths) and not int(state["pending"]) else 0
                if settled >= 2:
                    self._pending_files = []
                    return
                # An empty composer means the selection was ignored: either the
                # plan's upload allowance is used up, or the page was not ready,
                # in which case selecting again cannot duplicate files.
                if (not last_count and not int(state["pending"]) and reattached < 2
                        and not self._chooser_fired and time.monotonic() - attached_at > 4):
                    notice = self._upload_limit_notice()
                    if notice:
                        self._pending_files = []
                        raise ChatGPTLimitReached(
                            f"ChatGPT is not accepting uploads on this account ({notice}). "
                            "Reference photos are required for every panel.")
                    retry = self._file_input()
                    if retry is not None:
                        retry.set_input_files([str(path) for path in paths], timeout=5000)
                    reattached += 1
                    attached_at = time.monotonic()
            except ChatGPTError:
                raise
            except Exception:
                settled = 0
            self.page.wait_for_timeout(350)
        self._pending_files = []
        detail = f"expected {len(paths)}, observed {max(0, last_count)}"
        if signed_out(self.page):
            # Signed-out visitors may attach only a few files before a login prompt.
            raise ChatGPTError(f"{SIGN_IN_HELP} (reference upload: {detail})")
        raise ChatGPTError(f"Reference upload was not confirmed: {detail}")

    def _assistant_count(self) -> int:
        return int(self.page.evaluate(COUNT_ASSISTANT))

    def _user_count(self) -> int:
        return int(self.page.evaluate(COUNT_USER))

    def _stop_visible(self) -> bool:
        selector = self._sel("stop_button", 'button[aria-label*="Stop" i], button[data-testid*="stop" i]')
        try:
            loc = self.page.locator(selector)
            return any(loc.nth(i).is_visible(timeout=300) for i in range(loc.count()))
        except Exception:
            return False

    def _generating(self) -> bool:
        """The reply is still being produced: stop control shown or message streaming."""
        if self._stop_visible():
            return True
        try:
            return bool(self.page.evaluate(LAST_ASSISTANT_STREAMING))
        except Exception:
            return True

    def _upload_limit_notice(self) -> str:
        """The plan's upload-allowance notice, which ChatGPT shows in the attach menu."""
        attach = self._sel("attach_button", 'button[aria-label*="Attach" i], button[aria-label*="Add files" i], button[data-testid*="composer-plus" i]')
        try:
            notice = str(self.page.evaluate(UPLOAD_LIMIT) or "")
            if notice:
                return notice
            button = self.page.locator(attach).first
            if not button.count() or not button.is_visible():
                return ""
            button.click(timeout=2000)
            self.page.wait_for_timeout(700)
            notice = str(self.page.evaluate(UPLOAD_LIMIT) or "")
            self.page.keyboard.press("Escape")
            return notice
        except Exception:
            return ""

    def _dismiss_comparison(self) -> bool:
        """Leave the "Which option do you prefer?" screen, which hides the reply."""
        try:
            prompt = self.page.get_by_text("Which option do you prefer?", exact=True).first
            if not prompt.is_visible():
                return False
            # Skip keeps a reply without recording a preference on the user's behalf.
            self.page.get_by_role("button", name="Skip", exact=True).first.click(timeout=2000)
            self.page.wait_for_timeout(800)
            return True
        except Exception:
            return False

    def _send_button(self):
        selector = self._sel("send_button", 'button[data-testid="send-button"], button[aria-label*="Send" i]')
        # The control appears, or becomes enabled, only once text and uploads are in.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                candidates = self.page.locator(selector)
                for index in range(candidates.count()):
                    button = candidates.nth(index)
                    if button.is_visible() and button.is_enabled():
                        return button
            except Exception:
                pass
            self.page.wait_for_timeout(250)
        return None

    def _submit(self, prompt: str) -> None:
        if not prompt.strip():
            raise ChatGPTError("Cannot submit an empty prompt")
        editor = self._editor()
        if editor is None:
            raise ChatGPTError("ChatGPT prompt composer is unavailable")
        self._baseline_assistant, self._baseline_user = self._assistant_count(), self._user_count()
        try:
            editor.fill(prompt, timeout=5000)
        except Exception:
            editor.click()
            self.page.keyboard.insert_text(prompt)
        send = self._send_button()
        try:
            if send is not None:
                send.click(timeout=3000)
            else:
                editor.press("Enter", timeout=2000)
        except Exception as exc:
            raise ChatGPTSubmissionUncertain(f"ChatGPT submission outcome is uncertain: {exc}") from exc
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.submit_timeout_sec", 20))
        while time.monotonic() < deadline:
            if self._user_count() > self._baseline_user:
                return
            self.page.wait_for_timeout(250)
        raise ChatGPTSubmissionUncertain("ChatGPT did not confirm the submitted message; automatic resend stopped")

    def _last_assistant_text(self) -> str:
        try:
            return str(self.page.evaluate(LAST_ASSISTANT_TEXT))
        except Exception:
            return ""

    def _wait_text(self) -> str:
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.planning_timeout_sec", 240))
        previous, stable = "", 0
        while time.monotonic() < deadline:
            self._dismiss_comparison()
            if self._assistant_count() > self._baseline_assistant and not self._generating():
                current = self._last_assistant_text()
                if current and current == previous:
                    stable += 1
                    if stable >= 3:
                        return current
                else:
                    stable, previous = 0, current
            else:
                stable, previous = 0, ""
            self.page.wait_for_timeout(900)
        raise ChatGPTError("ChatGPT did not return a complete prompt plan before timeout")

    def _collect_images(self) -> list[bytes]:
        try:
            values = self.page.evaluate(COLLECT_IMAGES, self._baseline_assistant) or []
        except Exception as exc:
            raise ChatGPTError(f"Could not read ChatGPT's generated image: {exc}") from exc
        result = []
        for item in values:
            raw = None
            if item.get("b64"):
                try:
                    raw = base64.b64decode(item["b64"], validate=True)
                except Exception:
                    raw = None
            if raw is None and item.get("src", "").startswith("http"):
                try:
                    response = self.page.request.get(item["src"], timeout=30000)
                    if response.ok:
                        raw = response.body()
                except Exception:
                    raw = None
            if raw:
                result.append(raw)
        return result

    def _download_image(self, dest: Path) -> bytes | None:
        """Download the newest generated image through ChatGPT's own viewer.

        Clicking the image opens a viewer whose Download button saves the
        original file. Returns None when that route is unavailable, so the
        caller can read the image shown on the page instead.
        """
        folder = Path(dest).parent
        temp = folder / f".tmp_download_{uuid.uuid4().hex}"
        try:
            preview = self.page.evaluate_handle(LAST_REPLY_IMAGE, self._baseline_assistant).as_element()
            if preview is None:
                return None
            folder.mkdir(parents=True, exist_ok=True)
            preview.scroll_into_view_if_needed(timeout=2000)
            preview.click(timeout=3000)
            selector = self._sel("download_button", DOWNLOAD_BUTTON)
            button, deadline = None, time.monotonic() + 8
            while button is None and time.monotonic() < deadline:
                candidates = self.page.locator(selector)
                button = next((candidates.nth(i) for i in range(candidates.count())
                               if candidates.nth(i).is_visible() and candidates.nth(i).is_enabled()), None)
                if button is None:
                    self.page.wait_for_timeout(250)
            if button is None:
                return None
            with self.page.expect_download(timeout=30000) as pending:
                button.click(timeout=5000)
            pending.value.save_as(str(temp))
            return temp.read_bytes()
        except Exception as exc:
            log.warning("ChatGPT image download was unavailable (%s); reading the image from the page", exc)
            return None
        finally:
            temp.unlink(missing_ok=True)
            self._close_viewer()

    def _close_viewer(self) -> None:
        try:
            close = self.page.locator('button[aria-label="Close viewer"]').first
            if close.count() and close.is_visible():
                close.click(timeout=2000)
            else:
                self.page.keyboard.press("Escape")
        except Exception:
            pass

    def _wait_image(self) -> None:
        timeout = float(self.cfg.get("chatgpt.generation_timeout_sec", 300))
        deadline = time.monotonic() + timeout
        stable, previous = 0, []
        while time.monotonic() < deadline:
            self._dismiss_comparison()
            try:
                sources = list(self.page.evaluate(REPLY_IMAGE_SOURCES, self._baseline_assistant) or [])
            except Exception:
                sources = []
            # The same finished image must be shown on consecutive checks; a
            # preview that is still rendering changes its source or size.
            if sources and sources == previous and not self._generating():
                stable += 1
                if stable >= 3:
                    return
            else:
                stable = 0
            previous = sources
            self.page.wait_for_timeout(1000)
        text = self._last_assistant_text()[:500]
        if self._assistant_count() > self._baseline_assistant and not self._generating() and not self._collect_images():
            raise ChatGPTError("ChatGPT completed without a usable image" + (f": {text}" if text else ""))
        raise ChatGPTSubmissionUncertain("ChatGPT image generation completion is uncertain; automatic resend stopped")

    def _prepare_validator(self, refs: list[Path]):
        from .gemini_web import GeminiWeb
        if self._validator is None:
            self._validator = GeminiWeb(self.cfg)
        self._ref_hashes = {image_fingerprint(path) for path in refs}
        self._validator._ref_hashes = set(self._ref_hashes)
        return self._validator

    def set_completed_images(self, paths: list[Path]) -> None:
        self._prepare_validator([]).set_completed_images(paths)

    def begin_batch(self, reference_images: list[Path] | None = None) -> None:
        # ChatGPT uses an isolated conversation for each plan or image request.
        return None

    def restart_batch(self, reference_images: list[Path] | None = None) -> None:
        return None

    def plan_prompts(self, request: str, reference_images: list[Path]) -> str:
        self._new_chat()
        self._upload_images(reference_images)
        self._submit(request)
        return self._wait_text()

    def generate_image(self, prompt: str, reference_images: list[Path], dest: Path,
                       dry_run: bool = False, prompt_record: str | None = None) -> dict[str, Any]:
        if dry_run:
            return {"ok": True, "path": str(dest), "dry_run": True}
        validator = self._prepare_validator(reference_images)
        self._new_chat()
        self._upload_images(reference_images)
        self._submit(prompt)
        self._wait_image()
        # Only the newest assistant response is eligible; never accept a prior
        # conversation image as the result for this slot. The viewer's Download
        # button is preferred; the image shown on the page is the fallback.
        errors = []
        downloaded = self._download_image(Path(dest))
        if downloaded:
            try:
                digest = validator._save_candidate(downloaded, Path(dest))
                return {"ok": True, "path": str(dest), "sha256": digest, "capture": "download"}
            except Exception as exc:
                errors.append(str(exc))
        images = [raw for raw in self._collect_images() if raw != downloaded]
        if not images and not errors:
            raise ChatGPTError("ChatGPT's latest response contained no downloadable image")
        for raw in images:
            try:
                digest = validator._save_candidate(raw, Path(dest))
                return {"ok": True, "path": str(dest), "sha256": digest, "capture": "page"}
            except Exception as exc:
                errors.append(str(exc))
        raise ChatGPTError("ChatGPT image failed validation: " + "; ".join(errors[:3]))

    # ------------------------------------------------------------------ parallel tabs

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
        """Run pending slots concurrently across multiple ChatGPT tabs.

        Slot 01 (hero) runs solo first to establish the model anchor, then the
        remaining slots generate in parallel tabs for faster completion.
        Uses sequential setup + parallel polling (avoids Playwright sync API
        threading limits while achieving true server-side parallelism).
        """
        if not tasks:
            return {"ok": 0, "failed": 0}

        import time as _t

        n_tabs = max(1, min(8, parallel_tabs or int(self.cfg.get("chatgpt.parallel_tabs", 8)), len(tasks)))
        retries = int(self.cfg.get("chatgpt.slot_retries", 2))
        stats = {"ok": 0, "failed": 0}
        stop_reason = ""

        # Sort: slot 01 (hero) first, then remaining
        ordered = sorted(tasks, key=lambda t: t["slot_id"])
        hero = [t for t in ordered if t["slot_id"] == "01_hero_white"]
        rest = [t for t in ordered if t["slot_id"] != "01_hero_white"]

        # ---------- Helper: run one slot setup on a page ----------
        def _setup_and_submit(page, task):
            """Navigate, upload refs, submit prompt on one page. Returns error or None."""
            sid = task["slot_id"]
            dest = Path(task["dest"])
            prompt = task["prompt"]
            refs = list(get_refs() if get_refs else task["reference_images"])

            page.goto(self._url(), wait_until="domcontentloaded")
            page.wait_for_timeout(1500)

            if signed_out(page):
                return ChatGPTError(SIGN_IN_HELP)

            editor = self._editor_on_page(page)
            if editor is None:
                return ChatGPTError("ChatGPT composer unavailable in tab")

            # Upload references
            self._pending_files, self._chooser_error = refs, ""
            self._chooser_fired = False
            upload = self._file_input_on_page(page)
            if upload is not None:
                upload.set_input_files([str(p) for p in refs], timeout=5000)

            # Wait for uploads to settle
            deadline = _t.monotonic() + float(self.cfg.get("chatgpt.upload_timeout_sec", 45))
            settled = 0
            while _t.monotonic() < deadline:
                try:
                    state = page.evaluate(COMPOSER_ATTACHMENTS)
                    count = int(state["removable"] or state["previews"] or state["files"])
                    settled = settled + 1 if count == len(refs) and not int(state["pending"]) else 0
                    if settled >= 2:
                        break
                except Exception:
                    settled = 0
                page.wait_for_timeout(350)

            # Submit prompt
            editor.click()
            page.wait_for_timeout(300)
            try:
                editor.fill(prompt, timeout=5000)
            except Exception:
                editor.click()
                page.keyboard.insert_text(prompt)

            send = self._send_button_on_page(page)
            if send is not None:
                send.click(timeout=3000)
            else:
                editor.press("Enter", timeout=2000)

            # Wait for submission confirmed
            baseline_user = self._user_count_on_page(page)
            deadline2 = _t.monotonic() + float(self.cfg.get("chatgpt.submit_timeout_sec", 20))
            while _t.monotonic() < deadline2:
                if self._user_count_on_page(page) > baseline_user:
                    return None
                page.wait_for_timeout(250)
            return ChatGPTSubmissionUncertain("ChatGPT did not confirm submission")

        # ---------- Helper: collect result from one page ----------
        def _collect_result(page, task, dest):
            """Wait for image generation and save result."""
            sid = task["slot_id"]
            validator = self._prepare_validator(list(get_refs() if get_refs else task["reference_images"]))

            # Wait for image to stabilize
            deadline3 = _t.monotonic() + float(self.cfg.get("chatgpt.generation_timeout_sec", 300))
            stable, previous = 0, []
            while _t.monotonic() < deadline3:
                try:
                    sources = list(page.evaluate(REPLY_IMAGE_SOURCES, 0) or [])
                except Exception:
                    sources = []
                if sources and sources == previous:
                    stable += 1
                    if stable >= 3:
                        break
                else:
                    stable = 0
                previous = sources
                page.wait_for_timeout(1000)

            # Try download via viewer
            downloaded = self._download_image_in_page(page, dest)
            if downloaded:
                try:
                    digest = validator._save_candidate(downloaded, dest)
                    return {"ok": True, "path": str(dest), "sha256": digest, "capture": "download"}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}

            # Fallback: read images from page
            images = [raw for raw in self._collect_images_in_page(page) if raw != downloaded]
            if not images:
                return {"ok": False, "error": "No downloadable image in tab"}
            for raw in images:
                try:
                    digest = validator._save_candidate(raw, dest)
                    return {"ok": True, "path": str(dest), "sha256": digest, "capture": "page"}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            return {"ok": False, "error": "Image failed validation in tab"}

        # ---------- Phase 1: Hero (slot 01) solo ----------
        for task in hero:
            sid = task["slot_id"]
            dest = Path(task["dest"])
            page = self._ctx.new_page()
            self._parallel_pages.append(page)
            page.on("filechooser", self._on_filechooser)
            try:
                if on_slot_start:
                    on_slot_start(sid)
                exc = _setup_and_submit(page, task)
                if exc:
                    on_slot_error(sid, exc, 1)
                    stats["failed"] += 1
                    stop_reason = str(exc)[:200]
                    page.close()
                    continue
                result = _collect_result(page, task, dest)
                if result.get("ok"):
                    on_slot_success(sid, result)
                    stats["ok"] += 1
                else:
                    on_slot_error(sid, RuntimeError(result.get("error", "unknown")), 1)
                    stats["failed"] += 1
            finally:
                try:
                    page.close()
                except Exception:
                    pass

        # ---------- Phase 2: Remaining slots in parallel tabs ----------
        if rest and not stop_reason:
            pages = []
            page_tasks = []
            try:
                # Setup all tabs sequentially
                for task in rest:
                    sid = task["slot_id"]
                    dest = Path(task["dest"])
                    page = self._ctx.new_page()
                    self._parallel_pages.append(page)
                    page.on("filechooser", self._on_filechooser)
                    pages.append(page)
                    page_tasks.append(task)
                    if on_slot_start:
                        on_slot_start(sid)
                    exc = _setup_and_submit(page, task)
                    if exc:
                        on_slot_error(sid, exc, 1)
                        stats["failed"] += 1
                        stop_reason = str(exc)[:200]

                # Poll all pages for completion
                active = list(zip(pages, page_tasks))
                while active:
                    still_active = []
                    for page, task in active:
                        sid = task["slot_id"]
                        dest = Path(task["dest"])
                        try:
                            sources = list(page.evaluate(REPLY_IMAGE_SOURCES, 0) or [])
                            # Check if image is stable
                            if sources:
                                # Try to collect result
                                result = _collect_result(page, task, dest)
                                if result.get("ok"):
                                    on_slot_success(sid, result)
                                    stats["ok"] += 1
                                else:
                                    on_slot_error(sid, RuntimeError(result.get("error", "unknown")), 1)
                                    stats["failed"] += 1
                                continue  # Done with this page
                            still_active.append((page, task))
                        except Exception:
                            still_active.append((page, task))
                    active = still_active
                    if active:
                        _t.sleep(1)
            finally:
                for page in pages:
                    try:
                        page.close()
                    except Exception:
                        pass

        return stats

    def _editor_on_page(self, page):
        for selector in prompt_box_selectors(self.cfg):
            try:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible(timeout=600):
                    return loc
            except Exception:
                continue
        return None

    def _file_input_on_page(self, page):
        for selector in (self._sel("file_input", 'input[type="file"]'), 'input[type="file"]'):
            try:
                loc = page.locator(selector)
                if not loc.count():
                    continue
                index = int(loc.evaluate_all(BEST_FILE_INPUT))
                return loc.nth(index)
            except Exception:
                continue
        return None

    def _send_button_on_page(self, page):
        selector = self._sel("send_button", 'button[data-testid="send-button"], button[aria-label*="Send" i]')
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                candidates = page.locator(selector)
                for index in range(candidates.count()):
                    button = candidates.nth(index)
                    if button.is_visible() and button.is_enabled():
                        return button
            except Exception:
                pass
            page.wait_for_timeout(250)
        return None

    def _user_count_on_page(self, page):
        try:
            return int(page.evaluate(COUNT_USER))
        except Exception:
            return 0

    def _download_image_in_page(self, page, dest: Path):
        """Trigger download of the latest generated image in a page."""
        temp = None
        try:
            folder = Path(dest).parent
            temp = folder / f".tmp_download_{uuid.uuid4().hex}"
            folder.mkdir(parents=True, exist_ok=True)
            img_js = LAST_REPLY_IMAGE.replace("__REPLY_IMAGES__", _REPLY_IMAGES)
            preview = page.evaluate_handle(f"({img_js})(0)").as_element()
            if preview is None:
                return None
            preview.scroll_into_view_if_needed(timeout=2000)
            preview.click(timeout=3000)
            selector = self._sel("download_button", DOWNLOAD_BUTTON)
            button, deadline = None, time.monotonic() + 8
            while button is None and time.monotonic() < deadline:
                candidates = page.locator(selector)
                for i in range(candidates.count()):
                    b = candidates.nth(i)
                    if b.is_visible() and b.is_enabled():
                        button = b
                        break
                if button is None:
                    page.wait_for_timeout(250)
            if button is None:
                return None
            with page.expect_download(timeout=30000) as pending:
                button.click(timeout=5000)
            pending.value.save_as(str(temp))
            return temp.read_bytes()
        except Exception as exc:
            log.warning("ChatGPT image download unavailable (%s); reading from page", exc)
            return None
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except Exception:
                    pass
            try:
                self._close_viewer_on_page(page)
            except Exception:
                pass

    def _close_viewer_on_page(self, page):
        try:
            close = page.locator('button[aria-label="Close viewer"]').first
            if close.is_visible(timeout=1000):
                close.click(timeout=2000)
        except Exception:
            pass

    def _collect_images_in_page(self, page):
        try:
            values = page.evaluate(COLLECT_IMAGES, 0) or []
            return values
        except Exception:
            return []

    def health_check(self) -> dict[str, Any]:
        healthy = self._editor_visible()
        return {"healthy": healthy, "missing": [] if healthy else ["prompt_box"],
                "checked": ["prompt_box"]}
