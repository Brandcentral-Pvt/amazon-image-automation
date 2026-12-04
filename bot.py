#!/usr/bin/env python3
"""Local JSON interface: bot.py status ASIN | generate ASIN... [--force] | clean ASIN.

Use run.py login for interactive Google sign-in. This entry point does not send
messages to any chat service. Logs go to stderr; stdout contains one JSON result.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.config import ConfigError, load_config  # noqa: E402
from src.bot_commands import cmd_status, cmd_generate, cmd_clean  # noqa: E402
from src.utils import setup_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    setup_logging()
    code = 0
    try:
        if not argv or argv[0] not in {"status", "generate", "clean"}:
            raise ValueError("usage: bot.py status ASIN | generate ASIN... [--force] | clean ASIN")
        command, args = argv[0], argv[1:]
        if command == "generate":
            asins = [arg for arg in args if arg != "--force"]
            if not asins or any(arg.startswith("-") for arg in asins):
                raise ValueError("usage: bot.py generate ASIN [ASIN...] [--force]")
        elif len(args) != 1:
            raise ValueError(f"usage: bot.py {command} ASIN")
        cfg = load_config()
        if command == "status":
            result = cmd_status(args[0], cfg)
        elif command == "generate":
            result = cmd_generate(asins, cfg, force="--force" in args)
        else:
            result = cmd_clean(args[0], cfg)
        code = int(bool(result.get("error") or result.get("failed")))
        if command == "generate" and result.get("ok", 0) != len({asin.strip().upper() for asin in asins}):
            code = 1
    except (ConfigError, FileNotFoundError, ValueError) as exc:
        result, code = {"error": str(exc)}, 2
    except KeyboardInterrupt:
        result, code = {"error": "Interrupted"}, 130
    except Exception as exc:  # noqa: BLE001
        result, code = {"error": f"Command failed: {exc}"}, 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
