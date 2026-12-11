"""Cleanup provenance and failure reconciliation without the external engine."""
import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from src.config import Config
from src.gemini_web import GeminiWeb
from src.utils import image_fingerprint, sha256_file, write_json
from src.wm_clean import bound_original, clean_generated_image, reconcile_cleaned_slot


def pixels(color):
    stream = io.BytesIO()
    Image.new("RGB", (750, 1000), color).save(stream, "PNG")
    return stream.getvalue()


def config(tmp_path):
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "wm_core.py").write_text("")
    model = engine / "model.onnx"
    model.write_bytes(b"fake model only for subprocess mocks")
    return Config({"watermark": {"enabled": True, "engine_dir": str(engine), "model": str(model)},
                   "studio": {"panel_width": 750, "panel_height": 1000}})


def record_provenance(path, original):
    backup = path.parent / "_with_watermark" / path.name
    backup.parent.mkdir(exist_ok=True)
    backup.write_bytes(original)
    write_json(str(backup) + ".provenance.json", {"original_sha256": sha256_file(backup),
                                               "output_sha256": sha256_file(path)})
    return backup


def test_provenance_must_match_both_original_and_output(tmp_path):
    path = tmp_path / "slot.png"
    path.write_bytes(pixels("blue"))
    backup = record_provenance(path, pixels("red"))
    assert bound_original(path) == backup
    driver = GeminiWeb(Config({}))
    driver.set_completed_images([path])
    assert driver._seen_hashes == {image_fingerprint(path), image_fingerprint(backup)}
    backup.write_bytes(pixels("green"))
    assert bound_original(path) is None
    driver.set_completed_images([path])
    assert driver._seen_hashes == {image_fingerprint(path)}


def test_worker_failure_restores_original_bytes(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    original = pixels("red")
    path.write_bytes(original)
    def failure(*args, **kwargs):
        path.write_bytes(b"partial bad replacement")
        return SimpleNamespace(returncode=2, stdout='{"status":"removed"}', stderr="encoder failed")
    with patch("src.wm_clean.subprocess.run", side_effect=failure):
        result = clean_generated_image(path, cfg)
    assert result["status"] == "error"
    assert path.read_bytes() == original


def test_success_without_provenance_is_rejected_and_restored(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    original = pixels("red")
    path.write_bytes(original)
    def missing_proof(*args, **kwargs):
        path.write_bytes(pixels("blue"))
        return SimpleNamespace(returncode=0, stdout='{"status":"removed"}', stderr="")
    with patch("src.wm_clean.subprocess.run", side_effect=missing_proof):
        result = clean_generated_image(path, cfg)
    assert result["status"] == "error"
    assert "provenance" in result["detail"]
    assert path.read_bytes() == original


def test_success_has_current_hashes_and_changed_approval_is_invalidated(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    original = pixels("red")
    path.write_bytes(original)
    oldhash = sha256_file(path)
    slot = {"status": "ok", "file_sha256": oldhash, "image_fingerprint": image_fingerprint(path),
            "generation_digest": "verified-generation", "input_digest": "old-cleanup-config",
            "review": {"status": "approved", "file_sha256": oldhash}}
    def success(*args, **kwargs):
        path.write_bytes(pixels("blue"))
        record_provenance(path, original)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "removed", "ghost": False}), stderr="")
    with patch("src.wm_clean.subprocess.run", side_effect=success):
        result = clean_generated_image(path, cfg)
    assert result["original_sha256"] == oldhash
    assert result["output_sha256"] == sha256_file(path)
    assert reconcile_cleaned_slot(slot, path, result, cfg, source_current=True,
                                  expected_input="current-cleanup-config", expected_generation="verified-generation")
    assert slot["input_digest"] == "current-cleanup-config"
    assert slot["image_fingerprint"] == image_fingerprint(path)
    assert slot["review_status"] == "pending"
    assert "review" not in slot


def test_failed_clean_and_wrong_format_never_count_as_complete(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    path.write_bytes(pixels("blue"))
    slot = {"status": "ok", "file_sha256": sha256_file(path)}
    assert not reconcile_cleaned_slot(slot, path, {"status": "removed", "ghost": True}, cfg)
    assert slot["status"] == "failed"
    Image.new("RGB", (750, 1000)).save(path, format="JPEG")
    assert not reconcile_cleaned_slot(slot, path, {"status": "no-mark"}, cfg)
    assert slot["status"] == "failed"


def test_cleaning_does_not_promote_outdated_or_failed_generations(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    path.write_bytes(pixels("blue"))
    for state in ("stale", "pending", "failed", "generating"):
        slot = {"status": state, "file_sha256": sha256_file(path),
                "review": {"status": "approved", "file_sha256": sha256_file(path)}}
        assert not reconcile_cleaned_slot(slot, path, {"status": "no-mark"}, cfg)
        assert slot["status"] == state
        assert slot["review_status"] == "pending"
        assert "review" not in slot


def test_worker_encoder_failure_cannot_replace_original(tmp_path):
    import sys
    from unittest.mock import Mock
    import pytest
    from src import wm_worker
    path = tmp_path / "slot.png"
    original = pixels("red")
    path.write_bytes(original)
    array = SimpleNamespace(shape=(1000, 750, 3))
    engine = Mock()
    engine.imread_color.return_value = array
    engine.detect_for_image.return_value = (object(), "detected")
    engine.verify_sparkle_removal.return_value = {"found_after": False}
    engine.sparkle_probe.return_value = 0.0
    cv = Mock()
    cv.imwrite.return_value = False
    ort = Mock()
    ort.get_available_providers.return_value = ["CPUExecutionProvider"]
    modules = {"cv2": cv, "numpy": Mock(), "wm_core": engine, "onnxruntime": ort}
    with patch.dict(sys.modules, modules), patch.object(sys, "path", list(sys.path)):
        with pytest.raises(OSError, match="encoder"):
            wm_worker.main(["worker", str(path), str(tmp_path), "model", str(tmp_path / "backup"), "cpu", "0"])
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("tmp*"))


def test_relative_cleaner_paths_resolve_against_project(tmp_path):
    from src.utils import PROJECT_ROOT
    from src.wm_clean import _engine_dir, _resolve_model, _resolve_python
    cfg = Config({"watermark": {"engine_dir": "remover", "model": "weights/model.onnx",
                                "python": "remover/.venv/bin/python"}})
    assert _engine_dir(cfg) == str(PROJECT_ROOT / "remover")
    assert _resolve_model(cfg, _engine_dir(cfg)) == PROJECT_ROOT / "weights/model.onnx"
    assert _resolve_python(cfg, _engine_dir(cfg)) == str(PROJECT_ROOT / "remover/.venv/bin/python")


def test_cleanup_cannot_rebase_edited_file_or_unproven_generation(tmp_path):
    cfg = config(tmp_path)
    path = tmp_path / "slot.png"
    path.write_bytes(pixels("red"))
    accepted_sha, accepted_pixels = sha256_file(path), image_fingerprint(path)
    for changed_pixels, missing_generation in ((True, False), (False, True)):
        slot = {"status": "ok", "file_sha256": accepted_sha, "image_fingerprint": accepted_pixels,
                "input_digest": "old-watermark-settings"}
        if not missing_generation:
            slot["generation_digest"] = "known-generation"
        result = {"status": "no-mark", "input_sha256": "edited" if changed_pixels else accepted_sha,
                  "input_image_fingerprint": accepted_pixels}
        assert not reconcile_cleaned_slot(slot, path, result, cfg, source_current=True,
                                         expected_input="current-settings", expected_generation="known-generation")
        assert slot["status"] == "stale"
        assert slot["input_digest"] == "old-watermark-settings"


def test_retro_clean_rebases_only_unchanged_verified_generation(tmp_path):
    from src.bot_commands import cmd_status
    from src.models import ProductData
    from src.pipeline import compute_input_digest, compute_source_digest
    from src.prompts import build_bundle
    from src.provenance import current_proof
    from src.utils import read_json
    from src.wm_clean import clean_bundle

    cfg = config(tmp_path)
    cfg.data.update(amazon={"domain": "amazon.in"}, output={"root": str(tmp_path / "output")},
                    gallery={"enabled": False})
    cfg.data["watermark"]["enabled"] = False
    asin = "B0DEMO1234"
    adir = cfg.asin_dir(asin)
    reference = adir / "base_images" / "01.png"
    reference.parent.mkdir(parents=True)
    reference.write_bytes(pixels("green"))
    refs = [image_fingerprint(reference)]
    product = ProductData(asin=asin, title="Cotton shirt", scrape_status="ok")
    write_json(adir / "product.json", product.to_dict())
    prompts, _ = build_bundle(product, adir, cfg)
    item = prompts[0]
    path = adir / "generated" / item["target_file"]
    path.parent.mkdir()
    path.write_bytes(pixels("red"))
    slot = {"status": "ok", "file": path.relative_to(adir).as_posix(),
            "file_sha256": sha256_file(path), "image_fingerprint": image_fingerprint(path),
            "input_digest": compute_input_digest(cfg, item, refs),
            "generation_digest": compute_input_digest(cfg, item, refs, include_watermark=False)}
    manifest = {"asin": asin, "slots": {item["slot_id"]: slot},
                "source_digest": compute_source_digest(product, refs), "product": product.to_dict()}
    write_json(adir / "manifest.json", manifest)
    assert cmd_status(asin, cfg)["slots_ok"] == 1
    cfg.data["watermark"]["enabled"] = True
    assert cmd_status(asin, cfg)["slots_stale"] == 1
    source_ok, expected = current_proof(cfg, asin, manifest)
    assert source_ok
    result = {"status": "no-mark", "input_sha256": slot["file_sha256"],
              "input_image_fingerprint": slot["image_fingerprint"]}
    with patch("src.wm_clean.clean_generated_image", return_value=result):
        assert clean_bundle(adir, cfg)["ok"] == 1
    current = read_json(adir / "manifest.json")
    assert current["slots"][item["slot_id"]]["input_digest"] == expected[item["slot_id"]]
    assert cmd_status(asin, cfg)["slots_ok"] == 1
    write_json(adir / "product.json", {**product.to_dict(), "title": "Different product"})
    with patch("src.wm_clean.clean_generated_image", return_value=result):
        assert clean_bundle(adir, cfg)["failed"] == 1
    assert cmd_status(asin, cfg)["slots_stale"] == 1


def test_broken_venv_base_python_falls_back_with_site_packages(tmp_path):
    from src.wm_clean import _broken_venv_fallback
    venv = tmp_path / ".venv"
    scripts = venv / "Scripts"
    site_pkgs = venv / "Lib" / "site-packages"
    scripts.mkdir(parents=True)
    site_pkgs.mkdir(parents=True)
    py_exe = scripts / "python.exe"
    py_exe.write_bytes(b"")
    (venv / "pyvenv.cfg").write_text("home = Z:\\MissingPython314\nexecutable = Z:\\MissingPython314\\python.exe\n", encoding="utf-8")
    fallback = _broken_venv_fallback(str(py_exe))
    assert fallback is not None
    exe, env = fallback
    assert exe == sys.executable
    assert str(site_pkgs) in env["PYTHONPATH"]
