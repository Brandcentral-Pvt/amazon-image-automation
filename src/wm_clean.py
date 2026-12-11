"""Optional external Gemini watermark cleanup with strict, hash-bound provenance.

When enabled, cleanup must succeed before a generated slot counts as done:

  output/<ASIN>/generated/01_hero_white.png   <- cleaned IN PLACE (related place)
  output/<ASIN>/generated/_with_watermark/    <- pre-clean pixels (provenance)

Statuses reported for the manifest:
  removed  - sparkle found + inpainted, file replaced with the clean image
  no-mark  - detector found nothing -> file left untouched (safe default)
  error    - engine problem; the original is restored and the slot must fail
  skipped  - model/file/python missing
  disabled - watermark.enabled: false
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import Config
from .utils import (aspect_targets, atomic_write_bytes, image_fingerprint, iter_real_files,
                    read_json, safe_child, sha256_file, utc_now,
                    verify_generated_image, write_json)

WORKER = Path(__file__).resolve().parent / "wm_worker.py"

# only real images belong in the remover - reports/manifests live beside them
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def iter_generated_images(gen_dir: Path) -> list[Path]:
    """Every IMAGE file in the generated/ dir (skips clean_report.json, dotfiles)."""
    return [p for p in iter_real_files(gen_dir)
            if p.suffix.lower() in IMAGE_EXTS]


def _engine_dir(cfg: Config) -> str:
    return str(cfg.resolve(Path(str(cfg.get("watermark.engine_dir", ""))).expanduser()))


def _resolve_python(cfg: Config, engine_dir: str) -> str:
    """Prefer the remover app's own venv (wm_core + onnxruntime live there)."""
    configured = (str(cfg.get("watermark.python") or "") or "").strip()
    if configured:
        if "/" in configured or "\\" in configured:
            return str(cfg.resolve(Path(configured).expanduser()))
        return configured
    candidates = [
        Path(engine_dir) / ".venv" / "Scripts" / "python.exe",   # Windows venv
        Path(engine_dir) / ".venv" / "bin" / "python",           # POSIX venv
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return sys.executable   # last resort: current interpreter


def _venv_site_packages(venv_root: Path) -> Path | None:
    win = venv_root / "Lib" / "site-packages"
    if win.is_dir():
        return win
    lib = venv_root / "lib"
    if lib.is_dir():
        for candidate in sorted(lib.glob("python*/site-packages")):
            if candidate.is_dir():
                return candidate
    return None


def _broken_venv_fallback(python_path: str) -> tuple[str, dict[str, str]] | None:
    """Recover when a configured venv's pyvenv.cfg points to a moved/missing base Python."""
    candidate = Path(python_path)
    if candidate.parent.name not in ("Scripts", "bin"):
        return None
    venv_root = candidate.parent.parent
    cfg_file = venv_root / "pyvenv.cfg"
    if not cfg_file.is_file():
        return None
    meta: dict[str, str] = {}
    try:
        for line in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                meta[k.strip().lower()] = v.strip()
    except OSError:
        return None
    home = meta.get("home")
    exe = meta.get("executable")
    home_ok = bool(home and Path(home).is_dir())
    exe_ok = bool(exe and Path(exe).is_file())
    if home_ok and (not exe or exe_ok):
        return None
    site_packages = _venv_site_packages(venv_root)
    if site_packages is None:
        return None
    fallback = sys.executable if sys.executable and Path(sys.executable).is_file() else (
        getattr(sys, "_base_executable", None) or shutil.which("python") or sys.executable
    )
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{site_packages}{os.pathsep}{existing}" if existing else str(site_packages)
    return str(fallback), env


def _resolve_model(cfg: Config, engine_dir: str) -> Path:
    configured = (str(cfg.get("watermark.model") or "") or "").strip()
    if configured:
        return cfg.resolve(Path(configured).expanduser())
    return Path(engine_dir) / "models" / "lama_fp32.onnx"


def bound_original(path: Path) -> Path | None:
    """Return an original only when hashes bind it to this exact accepted output."""
    backup = path.parent / "_with_watermark" / path.name
    metadata = read_json(Path(str(backup) + ".provenance.json"), {}) or {}
    if not isinstance(metadata, dict):
        return None
    try:
        if (backup.is_file() and not backup.is_symlink()
                and backup.resolve().is_relative_to(path.parent.resolve())
                and metadata.get("output_sha256") == sha256_file(path)
                and metadata.get("original_sha256") == sha256_file(backup)):
            image_fingerprint(backup)  # full decode before treating it as a reference
            return backup
    except (OSError, ValueError):
        pass
    return None


def clean_generated_image(path: Path, cfg: Config) -> dict[str, Any]:
    """Run the optional external cleaner; never represent a failed worker as success."""
    if not cfg.get("watermark.enabled", False):
        return {"status": "disabled"}
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        return {"status": "skipped", "detail": "Image file is missing or is a symlink"}
    if (path.parent / "_with_watermark").is_symlink():
        return {"status": "error", "detail": "Watermark provenance directory must not be a symlink"}
    engine_dir = _engine_dir(cfg)
    model = _resolve_model(cfg, engine_dir)
    if not (Path(engine_dir) / "wm_core.py").is_file() or not model.is_file():
        return {"status": "skipped", "detail": "Configured watermark engine or model is missing"}
    original_bytes = path.read_bytes()
    before = sha256_file(path)
    try:
        before_fingerprint = image_fingerprint(original_bytes)
    except (OSError, ValueError) as exc:
        return {"status": "error", "detail": f"Input image cannot be decoded: {exc}"}
    started = time.monotonic()
    def failed(detail):
        # A timeout, nonzero exit or invalid response must not leave an unverified edit.
        try:
            if not path.is_file() or sha256_file(path) != before:
                atomic_write_bytes(path, original_bytes)
        except OSError as exc:
            detail += f"; restoring the original failed: {exc}"
        return {"status": "error", "detail": str(detail)[:500],
                "input_sha256": before, "seconds": round(time.monotonic() - started, 2)}
    python_bin = _resolve_python(cfg, engine_dir)
    worker_args = [str(WORKER), str(path), engine_dir, str(model),
                   str(path.parent / "_with_watermark"),
                   str(cfg.get("watermark.device", "cpu")), str(int(cfg.get("watermark.threads", 0)))]
    worker_env: dict[str, str] | None = None
    broken = _broken_venv_fallback(python_bin)
    if broken is not None:
        python_bin, worker_env = broken
    command = [python_bin, *worker_args]
    try:
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=int(cfg.get("watermark.timeout_sec", 180)),
                                 cwd=str(WORKER.parent.parent), env=worker_env)
        if process.returncode == 103 and "did not find executable" in (process.stderr or "") and worker_env is None:
            site_packages = _venv_site_packages(Path(python_bin).parent.parent)
            if site_packages is not None:
                fallback = getattr(sys, "_base_executable", None) or sys.executable
                env = dict(os.environ)
                existing = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = f"{site_packages}{os.pathsep}{existing}" if existing else str(site_packages)
                process = subprocess.run([str(fallback), *worker_args], capture_output=True, text=True,
                                         encoding="utf-8", errors="replace",
                                         timeout=int(cfg.get("watermark.timeout_sec", 180)),
                                         cwd=str(WORKER.parent.parent), env=env)
    except subprocess.TimeoutExpired:
        return failed("Watermark worker timed out")
    except OSError as exc:
        return failed(f"Watermark worker could not start: {exc}")
    if process.returncode != 0:
        return failed(f"Watermark worker exited with status {process.returncode}: "
                      + (process.stderr or process.stdout or "No diagnostics")[-250:])
    try:
        result = json.loads((process.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return failed("Watermark worker returned no valid result")
    if not isinstance(result, dict) or result.get("status") not in {"removed", "no-mark"} or result.get("ghost"):
        return failed("Watermark worker did not confirm a clean result")
    try:
        image_fingerprint(path)
        after = sha256_file(path)
    except (OSError, ValueError) as exc:
        return failed(f"Watermark output cannot be decoded: {exc}")
    if result["status"] == "no-mark" and after != before:
        return failed("No-mark result unexpectedly changed the image")
    backup = bound_original(path)
    if result["status"] == "removed" and backup is None:
        return failed("Cleaned output has no matching original-image provenance")
    result.update(input_sha256=before, input_image_fingerprint=before_fingerprint, output_sha256=after,
                  original_sha256=sha256_file(backup) if backup else before,
                  seconds=round(time.monotonic() - started, 2))
    return result


def reconcile_cleaned_slot(slot: dict, path: Path, result: dict, cfg: Config, *,
                           source_current: bool = False, expected_input: str | None = None,
                           expected_generation: str | None = None) -> bool:
    """Apply strict cleanup/format checks and invalidate approvals of changed bytes."""
    prior_status = slot.get("status", "pending")
    previous = slot.get("file_sha256") or (slot.get("review") or {}).get("file_sha256")
    input_current = (bool(slot.get("file_sha256")) and result.get("input_sha256") == slot["file_sha256"]
                     and bool(slot.get("image_fingerprint"))
                     and result.get("input_image_fingerprint") == slot["image_fingerprint"])
    from .backends import image_check_cfg
    check = image_check_cfg(cfg)
    validation = verify_generated_image(
        path, targets=aspect_targets(cfg),
        min_long_side=int(check.get("min_long_side_px", 1000)),
        aspect_tol=float(check.get("aspect_tolerance", 0.03)),
        expected_size=(int(cfg.get("studio.panel_width", 1536)), int(cfg.get("studio.panel_height", 2048))),
        expected_format="PNG")
    success = (result.get("status") in {"removed", "no-mark"}
               and not result.get("ghost") and validation["ok"])
    generation_current = (input_current and source_current and bool(expected_input) and (
        slot.get("input_digest") == expected_input
        or (bool(expected_generation) and slot.get("generation_digest") == expected_generation)))
    slot["watermark"] = slot["watermark_final"] = dict(result)
    if path.is_file():
        current = sha256_file(path)
        slot["file_sha256"] = current
        if previous != current:
            slot.pop("review", None)
            slot["review_status"] = "pending"
        if validation["ok"]:
            slot["image_fingerprint"] = image_fingerprint(path)
    if success and prior_status != "ok":
        # Cleanup establishes only its own result. It cannot reconstruct generation
        # provenance or make an outdated, failed, or never-accepted panel current.
        slot["status"] = prior_status
        slot["error"] = slot.get("error") or "Cleanup cannot approve outdated or unaccepted generation; regenerate this slot"
        slot.pop("review", None)
        slot["review_status"] = "pending"
        success = False
    elif success and not generation_current:
        slot["status"] = "stale"
        slot["error"] = "Cleanup cannot verify the current generation provenance; regenerate this slot"
        slot.pop("review", None)
        slot["review_status"] = "pending"
        success = False
    elif not success:
        slot["status"] = "failed"
        slot["error"] = str(result.get("detail") or validation.get("reason") or "Watermark cleanup failed")
        slot.pop("review", None)
        slot["review_status"] = "pending"
    else:
        slot["status"] = "ok"
        # Rebase only after source/generation proof and a confirmed clean result.
        slot["input_digest"] = expected_input
        slot.pop("error", None)
    slot["updated_at"] = utc_now()
    return success


def clean_bundle(asin_dir: Path, cfg: Config) -> dict[str, Any]:
    """Reconcile standalone cleanup with its manifest. Caller owns operation_lock."""
    asin_dir = Path(asin_dir)
    manifest = read_json(asin_dir / "manifest.json", {}) or {}
    slots = manifest.get("slots", {})
    totals: dict[str, Any] = {"ok": 0, "failed": 0, "slots_ok": 0, "slots_failed": 0, "images": []}
    if not cfg.get("watermark.enabled", False):
        return {**totals, "failed": 1, "error": "Watermark cleanup is disabled"}
    if not slots:
        return {**totals, "failed": 1, "error": "No recorded generated images to clean"}
    from .provenance import current_proof
    source_current, expected_inputs = current_proof(cfg, asin_dir.name, manifest)
    generation_current, expected_generations = current_proof(cfg, asin_dir.name, manifest, include_watermark=False)
    for slot_id, slot in slots.items():
        if not slot.get("file"):
            continue
        try:
            path = safe_child(asin_dir, str(slot["file"]))
            if path.parent.resolve() != (asin_dir / "generated").resolve() or path.suffix.lower() not in IMAGE_EXTS:
                raise ValueError("Slot image path is not in the generated directory")
            result = clean_generated_image(path, cfg)
            success = reconcile_cleaned_slot(slot, path, result, cfg,
                                             source_current=source_current and generation_current,
                                             expected_input=expected_inputs.get(slot_id),
                                             expected_generation=expected_generations.get(slot_id))
        except (OSError, ValueError) as exc:
            result = {"status": "error", "detail": str(exc)}
            slot.update(status="failed", error=str(exc), watermark_final=result, review_status="pending")
            slot.pop("review", None)
            success = False
        totals["slots_ok" if success else "slots_failed"] += 1
        totals["images"].append({"slot": slot_id, **result})
    if not totals["images"]:
        return {**totals, "failed": 1, "error": "No recorded generated images to clean"}
    totals["failed"] = int(bool(totals["slots_failed"]))
    totals["ok"] = int(not totals["failed"])
    manifest["updated_at"] = utc_now()
    manifest.setdefault("stages", {})["watermark"] = {
        "status": "failed" if totals["failed"] else "done", "at": utc_now(),
        "ok": totals["slots_ok"], "failed": totals["slots_failed"]}
    from .prompt_gallery import SLOT_IDS
    count = sum(slots.get(sid, {}).get("status") == "ok" for sid in SLOT_IDS)
    manifest["stages"]["generate"] = {"status": "generated" if count == 8 else "partial" if count else "failed",
                                         "ok": count, "failed": totals["slots_failed"], "at": utc_now()}
    write_json(asin_dir / "manifest.json", manifest)
    from .pipeline import write_bundle_index
    write_bundle_index(cfg, asin_dir.name, manifest)
    write_json(asin_dir / "generated" / "clean_report.json", {"at": utc_now(), **totals})
    return totals


def clean_existing(asin_dir: Path, cfg: Config) -> dict[str, Any]:
    """Compatibility entry point for manifest-aware standalone cleanup."""
    return clean_bundle(asin_dir, cfg)


def sweep_generated(asin_dir: Path, cfg: Config, manifest: dict | None = None) -> dict[str, int]:
    """Explicit inspection helper; normal generation performs one strict cleanup per slot."""
    stats: dict[str, int] = {}
    from .provenance import current_proof
    source_current, expected_inputs = current_proof(cfg, Path(asin_dir).name, manifest or {})
    generation_current, expected_generations = current_proof(cfg, Path(asin_dir).name, manifest or {}, include_watermark=False)
    for path in iter_generated_images(Path(asin_dir) / "generated"):
        result = clean_generated_image(path, cfg)
        state = result.get("status", "error")
        stats[state] = stats.get(state, 0) + 1
        if result.get("ghost"):
            stats["ghost"] = stats.get("ghost", 0) + 1
        if manifest:
            for slot_id, slot in manifest.get("slots", {}).items():
                if slot.get("file") == f"generated/{path.name}":
                    reconcile_cleaned_slot(slot, path, result, cfg,
                                           source_current=source_current and generation_current,
                                           expected_input=expected_inputs.get(slot_id),
                                           expected_generation=expected_generations.get(slot_id))
    return stats
