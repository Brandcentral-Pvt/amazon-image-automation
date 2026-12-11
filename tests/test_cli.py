"""CLI exit codes and scraper retries, entirely offline."""
import json
from unittest.mock import Mock, patch

import pytest

import bot
import run
from src.config import Config
from src.models import ProductData
from src.scraper import BlockedError, scrape_asin, scrape_many


def test_cli_missing_or_malformed_input_is_nonzero():
    assert run.main(["generate"]) == 2
    assert run.main(["generate", "--asins", "B0DEMO1234,bad"]) == 2
    assert run.main(["generate", "--asin", "../escape"]) == 2
    assert run.main(["generate", "--asin", "B0DEMO1234", "--limit", "-1"]) == 2


def test_cli_removed_provider_commands_and_flags():
    for args in (["chatgpt-login"], ["probe", "--backend", "arena_web"]):
        with pytest.raises(SystemExit) as raised:
            run.build_parser().parse_args(args)
        assert raised.value.code == 2


def test_cli_returns_nonzero_for_missing_result_or_partial_batch():
    with patch("src.pipeline.Pipeline") as pipeline:
        pipeline.return_value.generate.return_value = {"ok": 1, "failed": 0}
        assert run.main(["generate", "--asins", "B0DEMO1234,B0DEMO5678"]) == 1
        pipeline.return_value.scrape.return_value = {}
        assert run.main(["scrape", "--asin", "B0DEMO1234"]) == 1


def test_cli_passes_selected_slots_without_duplicate_arguments():
    with patch("src.pipeline.Pipeline") as pipeline:
        pipeline.return_value.generate.return_value = {"ok": 1, "failed": 0}
        assert run.main(["generate", "--asin", "B0DEMO1234", "--slots", "01_hero_white,04_craft_story"]) == 0
        assert pipeline.return_value.generate.call_args.kwargs["only_slots"] == ["01_hero_white", "04_craft_story"]


def test_cli_out_flag_parses_before_or_after_the_subcommand():
    for argv in (["--out", "seller-a", "generate", "--asin", "B0DEMO1234"],
                 ["generate", "--asin", "B0DEMO1234", "--out", "seller-a"]):
        assert run.build_parser().parse_args(argv).out == "seller-a"


def test_cli_out_folder_reaches_the_pipeline_config(monkeypatch):
    cfg = Config({"amazon": {"domain": "amazon.in"}, "output": {"root": "output"},
                  "gemini": {"enabled": True, "url": "https://gemini.google.com/images"},
                  "watermark": {"enabled": False}, "sheet": {"enabled": False}})
    monkeypatch.setattr(run, "load_config", lambda _path: cfg)
    with patch("src.pipeline.Pipeline") as pipeline:
        pipeline.return_value.generate.return_value = {"ok": 1, "failed": 0}
        assert run.main(["generate", "--asin", "B0DEMO1234", "--out", "seller-a"]) == 0
    assert cfg.out_folder == "seller-a"
    assert pipeline.call_args.args[0] is cfg


def test_cli_invalid_out_folder_is_rejected_before_work(monkeypatch):
    cfg = Config({"amazon": {"domain": "amazon.in"}, "output": {"root": "output"},
                  "gemini": {"enabled": True, "url": "https://gemini.google.com/images"},
                  "watermark": {"enabled": False}, "sheet": {"enabled": False}})
    monkeypatch.setattr(run, "load_config", lambda _path: cfg)
    assert run.main(["generate", "--asin", "B0DEMO1234", "--out", "../escape"]) == 2


def test_cli_network_bind_flags_override_config_and_config_is_fallback():
    parser = run.build_parser()
    args = parser.parse_args(["api", "--host", "0.0.0.0", "--port", "9000"])
    assert run._bind_values(args, Config({"api": {"host": "127.0.0.1", "port": 8000}}), "api", 8000) == ("0.0.0.0", 9000)
    args = parser.parse_args(["dashboard"])
    assert args.host is None and args.port is None
    assert run._bind_values(args, Config({"dashboard": {"host": "0.0.0.0", "port": 5199}}),
                            "dashboard", 5173) == ("0.0.0.0", 5199)
    assert run._bind_values(args, Config({}), "dashboard", 5173) == ("127.0.0.1", 5173)


def test_bot_errors_are_single_json_and_nonzero(capsys):
    assert bot.main(["generate", "--force"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    with patch("bot.cmd_generate", return_value={"ok": 0, "failed": 1}):
        assert bot.main(["generate", "B0DEMO1234"]) == 1
    assert json.loads(capsys.readouterr().out)["failed"] == 1


def test_scraper_uses_configured_retries_and_stops_on_captcha():
    cfg = Config({"scrape": {"retries": 2, "retry_backoff_sec": 0}})
    result = ProductData(asin="B0DEMO1234")
    with patch("src.scraper._scrape_asin_once", side_effect=[RuntimeError("temporary"), result]) as scrape, patch("src.scraper.time.sleep"):
        assert scrape_asin(Mock(), result.asin, cfg) is result
        assert scrape.call_count == 2
    with patch("src.scraper._scrape_asin_once", side_effect=BlockedError("captcha")) as scrape:
        with pytest.raises(BlockedError):
            scrape_asin(Mock(), result.asin, cfg)
        assert scrape.call_count == 1


def test_scraper_closes_owned_tab_but_not_attached_browser():
    context, browser = Mock(), Mock()
    with patch("playwright.sync_api.sync_playwright"), patch("src.scraper.launch_context", return_value=(context, browser)), patch("src.scraper.scrape_asin", side_effect=RuntimeError("page failed")):
        result = scrape_many(["B0DEMO1234"], Config({}))
    assert result["B0DEMO1234"].scrape_status == "failed"
    context.new_page.return_value.close.assert_called_once()
    context.close.assert_not_called()
    browser.close.assert_not_called()
