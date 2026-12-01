"""Provenance caches must observe bytes even when Windows timestamps stay equal."""
from __future__ import annotations

import io
import os
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from src.config import Config
from src.models import ProductData
from src.pipeline import compute_input_digest, compute_source_digest
from src.prompt_gallery import SLOT_IDS
from src.provenance import current_proof
from src.utils import PROJECT_ROOT, image_fingerprint, write_json


def _png(color: str) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (750, 1000), color).save(output, "PNG", compress_level=0)
    return output.getvalue()


class _UnchangedCreationTime:
    """Expose normal file metadata with the Windows creation-time semantics."""
    def __init__(self, actual, original):
        self.actual, self.original = actual, original

    def __getattr__(self, name):
        if name in {"st_ctime", "st_ctime_ns"}:
            return getattr(self.original, name)
        return getattr(self.actual, name)


@pytest.mark.parametrize("changed_input", ["reference", "template", "gallery"])
def test_proof_invalidates_same_size_edits_with_restored_mtime(tmp_path, changed_input):
    asin = "B0DEMO1234"
    template = tmp_path / "studio.yaml"
    template.write_bytes((PROJECT_ROOT / "prompts" / "aiie_studio.yaml").read_bytes())
    gallery = tmp_path / "gallery.json"
    gallery.write_text('{"example": "before"}', encoding="utf-8")
    cfg = Config({"amazon": {"domain": "amazon.in"}, "output": {"root": str(tmp_path / "output")},
                  "studio": {"templates": str(template)},
                  "gallery": {"enabled": True, "path": str(gallery)}})
    directory = cfg.asin_dir(asin)
    reference = directory / "base_images" / "01.png"
    reference.parent.mkdir(parents=True)
    reference.write_bytes(_png("red"))
    product = ProductData(asin=asin, title="Cotton shirt", scrape_status="ok")
    write_json(directory / "product.json", product.to_dict())
    item = {"slot_id": SLOT_IDS[0], "prompt": "Create a faithful white-background product photograph"}
    write_json(directory / "prompts" / "prompts.json", {"asin": asin, "slots": [item]})
    refs = [image_fingerprint(reference)]
    manifest = {"source_digest": compute_source_digest(product, refs),
                "stages": {"scrape": {"status": "ok"}}}
    original_digest = compute_input_digest(cfg, item, refs)
    paths = {"reference": reference, "template": template, "gallery": gallery}
    target = paths[changed_input]
    original_stat = target.stat()
    real_stat = Path.stat

    def windows_stat(path, *args, **kwargs):
        actual = real_stat(path, *args, **kwargs)
        return _UnchangedCreationTime(actual, original_stat) if path == target else actual

    # A size/mtime/ctime cache sees exactly the same key before and after these edits.
    with patch.object(Path, "stat", windows_stat):
        assert current_proof(cfg, asin, manifest) == (True, {SLOT_IDS[0]: original_digest})
        before = target.read_bytes()
        replacement = (_png("blue") if changed_input == "reference" else
                       before.replace(b"white", b"ivory", 1) if changed_input == "template" else
                       before.replace(b"before", b"after!", 1))
        assert replacement != before
        assert len(replacement) == len(before)
        target.write_bytes(replacement)
        os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        current = target.stat()
        assert (current.st_size, current.st_mtime_ns, current.st_ctime_ns) == (
            original_stat.st_size, original_stat.st_mtime_ns, original_stat.st_ctime_ns)
        source_current, expected = current_proof(cfg, asin, manifest)
        if changed_input == "reference":
            assert not source_current
            assert expected == {}
        else:
            assert source_current
            assert expected[SLOT_IDS[0]] != original_digest
