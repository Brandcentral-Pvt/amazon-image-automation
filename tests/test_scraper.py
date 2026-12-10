"""Scraper hardening tests. Run: python tests/test_scraper.py
No network, no Playwright needed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.scraper import validate_asin  # noqa: E402


def test_valid_asin_accepted():
    assert validate_asin("B0DEMO1234") == "B0DEMO1234"
    assert validate_asin("b0demo5678") == "B0DEMO5678"  # lowercased + uppercased


def test_invalid_asin_rejected():
    for bad in ("B0SHORT", "B0TOOLONG123", "abc def ghij", "", "B0DEMO!234", "B0DEMO123 "):
        try:
            validate_asin(bad)
            raise AssertionError(f"should have raised ValueError for {bad!r}")
        except ValueError:
            pass


if __name__ == "__main__":
    test_valid_asin_accepted()
    print("[ok] valid ASINs accepted and normalised")
    test_invalid_asin_rejected()
    print("[ok] invalid ASINs rejected with ValueError")
    print("ALL SCRAPER TESTS PASSED")


def test_amazon_gallery_hires_candidates_cover_legacy_and_current_hosts():
    from src.scraper import hires_candidates
    for host in ("m.media-amazon.com", "images-na.ssl-images-amazon.com"):
        thumbnail = f"https://{host}/images/I/71AbCd+Z123._AC_UY218_.jpg"
        candidates = hires_candidates(thumbnail)
        assert candidates[0] == f"https://{host}/images/I/71AbCd+Z123.jpg"
        assert thumbnail in candidates
        assert len(set(candidates)) == len(candidates)
        assert any("SL2000" in candidate for candidate in candidates)
    assert hires_candidates("https://example.org/image.jpg") == ["https://example.org/image.jpg"]


def _image_block_script() -> str:
    payload = json.dumps([
        {
            "hiRes": "https://m.media-amazon.com/images/I/71MainImage._SL1500_.jpg",
            "thumb": "https://m.media-amazon.com/images/I/41MainThumb._SX38_SY50_CR,0,0,38,50_.jpg",
            "large": "https://m.media-amazon.com/images/I/41MainThumb.jpg",
            "variant": "MAIN",
        },
        {
            "hiRes": None,
            "thumb": "https://m.media-amazon.com/images/I/51SideThumb._SX38_SY50_CR,0,0,38,50_.jpg",
            "large": "https://m.media-amazon.com/images/I/51SideThumb.jpg",
            "variant": "PT01",
            "main": {
                "https://m.media-amazon.com/images/I/61SideImage._SY445_.jpg": [445, 334],
                "https://m.media-amazon.com/images/I/61SideImage._SL1500_.jpg": [1500, 1000],
            },
        },
        {
            "hiRes": "https://m.media-amazon.com/images/I/71VideoThumb._SL1500_.jpg",
            "variant": "VIDEO",
        },
    ])
    return (
        "P.when('A').register('ImageBlockATF', function(A) {"
        f"'colorImages': {{ 'initial': A.$.parseJSON('{payload}') }};"
        "});"
    )


def test_embedded_gallery_uses_original_images_not_independent_thumbnails():
    from src.scraper import embedded_gallery_images

    other_colours = """
      "colorImages":{"Blue":[{"hiRes":"https://m.media-amazon.com/images/I/71OtherColour._SL1500_.jpg"}]}
    """
    images = embedded_gallery_images([_image_block_script(), other_colours])
    assert images == [
        "https://m.media-amazon.com/images/I/71MainImage._SL1500_.jpg",
        "https://m.media-amazon.com/images/I/61SideImage._SL1500_.jpg",
    ]


def test_embedded_gallery_supports_direct_json_and_replaces_dom_thumbnails():
    from src.config import Config
    from src.scraper import product_from_raw

    direct_json = """
      "colorImages": { "initial": [
        {"hiRes":"https://images-na.ssl-images-amazon.com/images/I/71DirectImage._SL1500_.jpg","variant":"MAIN"}
      ]}
    """
    raw = {
        "title": "Gallery test",
        "images": [
            "https://m.media-amazon.com/images/I/41MainThumb._SX38_SY50_CR,0,0,38,50_.jpg",
            "https://m.media-amazon.com/images/I/51SideThumb._SX38_SY50_CR,0,0,38,50_.jpg",
        ],
        "gallery_scripts": [direct_json],
    }
    product = product_from_raw(raw, "B0DEMO1234", Config({}))
    assert product.image_urls == [
        "https://images-na.ssl-images-amazon.com/images/I/71DirectImage.jpg"
    ]


def test_canonical_image_url_removes_each_varying_resize_modifier():
    from src.scraper import canonical_image_url

    for url, expected in (
        ("https://m.media-amazon.com/images/I/81On7Lkw1YL._SY741_.jpg",
         "https://m.media-amazon.com/images/I/81On7Lkw1YL.jpg"),
        ("https://m.media-amazon.com/images/I/71AbCd+Z123._SL1500_.jpg",
         "https://m.media-amazon.com/images/I/71AbCd+Z123.jpg"),
        ("https://m.media-amazon.com/images/I/415MciuFODL._SX38_SY50_CR,0,0,38,50_.jpg",
         "https://m.media-amazon.com/images/I/415MciuFODL.jpg"),
        ("https://m.media-amazon.com/images/I/61SIhVb7-3L.SX38_SY50_CR,0,0,38,50_PKmb-play-button-overlay-thumb_.jpg",
         "https://m.media-amazon.com/images/I/61SIhVb7-3L.jpg"),
    ):
        assert canonical_image_url(url) == expected

