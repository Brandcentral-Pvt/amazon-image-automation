from pathlib import Path
import pytest

from src.config import Config


@pytest.fixture
def pipeline_config(tmp_path):
    return Config({
        "amazon": {"domain": "amazon.in", "min_image_px": 500},
        "output": {"root": str(tmp_path / "output")},
        "sheet": {"enabled": False},
        "watermark": {"enabled": False},
        "gallery": {"enabled": False},
        "studio": {"templates": str(Path(__file__).resolve().parents[1] / "prompts/aiie_studio.yaml"),
                   "panel_width": 750, "panel_height": 1000, "panel_aspect": "3:4"},
        "gemini": {"enabled": True, "url": "https://gemini.google.com/images",
                   "aspect_ratio": "3:4", "slot_retries": 0,
                   "slot_retry_delay_sec": [0, 0], "max_reference_images": 6,
                   "image_check": {"min_long_side_px": 1000}},
    })
