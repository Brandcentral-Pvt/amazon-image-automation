"""Config validation tests. Run: python tests/test_config.py
No network, no Playwright, no Gemini needed.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import Config, ConfigError, load_config  # noqa: E402
import pytest  # noqa: E402


def test_missing_required_field_raises():
    cfg = Config({"browser": {"headless": True}})
    try:
        cfg.validate()
        raise AssertionError("should have raised ConfigError")
    except ConfigError as exc:
        assert "amazon.domain" in str(exc)


def test_env_expansion():
    os.environ["AMZ_TEST_VAR"] = "hello-world"
    cfg = Config({"key": "${AMZ_TEST_VAR}"})
    assert cfg.get("key") == "hello-world"


def test_env_expansion_with_default():
    cfg = Config({"key": "${UNDEFINED_VAR:-fallback}"})
    assert cfg.get("key") == "fallback"


def test_dotted_get():
    cfg = Config({"a": {"b": {"c": 42}}})
    assert cfg.get("a.b.c") == 42
    assert cfg.get("a.b.missing", "default") == "default"


def test_out_folder_scopes_every_asin_directory(tmp_path):
    cfg = Config({"output": {"root": str(tmp_path / "output")}})
    default = cfg.asin_dir("B0TEST0001")
    scoped = cfg.set_out_folder("seller-a").asin_dir("B0TEST0001")
    assert default == (tmp_path / "output" / "B0TEST0001").resolve()
    assert scoped == (tmp_path / "output" / "seller-a" / "B0TEST0001").resolve()
    assert default != scoped
    assert cfg.set_out_folder("").asin_dir("B0TEST0001") == default


def test_out_folder_rejects_paths_and_windows_device_names(tmp_path):
    cfg = Config({"output": {"root": str(tmp_path / "output")}})
    for value in ("../escape", "a/b", "a\\b", ".hidden", "CON", "nul", "name."):
        with pytest.raises(ValueError):
            cfg.set_out_folder(value)
    assert cfg.out_folder == ""


def test_watermark_engine_required_when_enabled():
    cfg = Config({
        "amazon": {"domain": "amazon.in"},
        "output": {"root": "output"},
        "gemini": {"url": "https://gemini.google.com/app"},
        "watermark": {"enabled": True},
    })
    try:
        cfg.validate()
        raise AssertionError("should have raised ConfigError")
    except ConfigError as exc:
        assert "watermark.engine_dir" in str(exc)


def test_watermark_engine_not_required_when_disabled():
    # should not raise even without engine_dir when disabled
    cfg = Config({
        "amazon": {"domain": "amazon.in"},
        "output": {"root": "output"},
        "gemini": {"url": "https://gemini.google.com/app"},
        "watermark": {"enabled": False},
    })
    cfg.validate()
    assert cfg.get("watermark.enabled") is False


def test_load_config_validates_config_yaml():
    # config.yaml ships with all required fields; this should not raise ConfigError
    try:
        load_config(str(ROOT / "config.yaml"))
    except FileNotFoundError:
        pass  # config.yaml may not exist yet; that's fine for this test


if __name__ == "__main__":
    test_missing_required_field_raises()
    print("[ok] missing required field raises ConfigError")
    test_env_expansion()
    print("[ok] ${ENV} expansion works")
    test_env_expansion_with_default()
    print("[ok] ${ENV:-default} expansion works")
    test_dotted_get()
    print("[ok] dotted key access works")
    test_watermark_engine_required_when_enabled()
    print("[ok] watermark.engine_dir required when watermark.enabled")
    test_watermark_engine_not_required_when_disabled()
    print("[ok] watermark.engine_dir not required when disabled")
    test_load_config_validates_config_yaml()
    print("[ok] load_config validates config.yaml")
    print("ALL CONFIG TESTS PASSED")


def test_example_has_one_valid_gemini_output_contract():
    cfg = load_config(ROOT / "config.example.yaml")
    assert cfg.get("generation.provider") == "gemini"
    assert cfg.get("studio.panel_width") == 1536
    assert cfg.get("studio.panel_height") == 2048
    assert cfg.get("chatgpt.url") == "https://chatgpt.com/"
    assert cfg.get("studio.ai_planning") is True
    assert not any(key in cfg.data for key in ("arena", "nim", "image_spec"))


def test_alternative_providers_and_unsafe_geometry_rejected(pipeline_config):
    import copy
    for section, key, value in (("generation", "provider", "unknown"),
                                ("image", "backend", "arena_web"),
                                ("gemini", "enabled", False),
                                ("studio", "panel_width", 1600),
                                ("studio", "model_policy", "invent")):
        data = copy.deepcopy(pipeline_config.data)
        data.setdefault(section, {})[key] = value
        try:
            Config(data).validate()
        except ConfigError:
            pass
        else:
            raise AssertionError(f"Invalid config accepted: {section}.{key}")


def test_chatgpt_web_provider_is_valid_and_selects_its_driver(pipeline_config):
    from src.backends import backend_name, get_driver
    pipeline_config.data.setdefault("generation", {})["provider"] = "chatgpt"
    pipeline_config.data.setdefault("chatgpt", {})["url"] = "https://chatgpt.com/"
    pipeline_config.validate()
    assert backend_name(pipeline_config) == "chatgpt_web"
    from src.chatgpt_web import ChatGPTWeb
    assert get_driver(pipeline_config) is ChatGPTWeb


def test_chatgpt_rejects_non_chatgpt_urls(pipeline_config):
    pipeline_config.data.setdefault("generation", {})["provider"] = "chatgpt"
    pipeline_config.data.setdefault("chatgpt", {})["url"] = "https://example.com/"
    try:
        pipeline_config.validate()
    except ConfigError as exc:
        assert "chatgpt.com" in str(exc)
    else:
        raise AssertionError("An external ChatGPT URL was accepted")


def test_dotenv_does_not_include_comment_in_value(tmp_path, monkeypatch):
    from src.config import _load_dotenv
    monkeypatch.delenv("AMZ_DOTENV_REGRESSION", raising=False)
    path = tmp_path / "env"
    path.write_text('AMZ_DOTENV_REGRESSION=value # explanation\n')
    _load_dotenv(path)
    assert os.environ["AMZ_DOTENV_REGRESSION"] == "value"


def test_safety_gates_cannot_be_disabled(pipeline_config):
    pipeline_config.data["gemini"]["image_check"]["enabled"] = False
    try:
        pipeline_config.validate()
    except ConfigError:
        pass
    else:
        raise AssertionError("The mandatory output gate was disabled")


def test_required_product_references_cannot_be_discarded(pipeline_config):
    pipeline_config.data["output"]["keep_base_images"] = False
    try:
        pipeline_config.validate()
    except ConfigError:
        pass
    else:
        raise AssertionError("A configuration that makes every scrape fail was accepted")


def test_example_has_operator_confirmed_dedicated_images_selectors():
    from src.gemini_web import DEFAULT_IMAGES_PROMPT_XPATH, DEFAULT_IMAGES_SEND_XPATH
    cfg = load_config(ROOT / "config.example.yaml")
    assert cfg.get("gemini.url") == "https://gemini.google.com/images"
    assert cfg.get("gemini.selectors.images_prompt_box") == DEFAULT_IMAGES_PROMPT_XPATH
    assert cfg.get("gemini.selectors.images_send_button") == DEFAULT_IMAGES_SEND_XPATH
    assert cfg.get("gemini.parallel_tabs") == 8


def test_parallel_tabs_and_stagger_validation(pipeline_config):
    import copy
    for key, value in (("parallel_tabs", 0), ("parallel_tabs", 9),
                       ("parallel_stagger_sec", [5, 1]), ("parallel_nav_stagger_sec", [-1, 2])):
        data = copy.deepcopy(pipeline_config.data)
        data.setdefault("gemini", {})[key] = value
        try:
            Config(data).validate()
        except ConfigError:
            pass
        else:
            raise AssertionError(f"Invalid parallel config accepted: {key}={value!r}")


def test_account_pinned_images_url_and_email_are_valid(pipeline_config):
    import copy
    data = copy.deepcopy(pipeline_config.data)
    gemini = data.setdefault("gemini", {})
    gemini["url"] = "https://gemini.google.com/u/1/images"
    gemini["account_email"] = "operator@example.com"
    Config(data).validate()


def test_invalid_account_email_is_rejected(pipeline_config):
    import copy
    for value in ("not-an-email", "a@b", "@example.com", "a b@example.com"):
        data = copy.deepcopy(pipeline_config.data)
        data.setdefault("gemini", {})["account_email"] = value
        try:
            Config(data).validate()
        except ConfigError:
            pass
        else:
            raise AssertionError(f"Invalid account email accepted: {value!r}")

