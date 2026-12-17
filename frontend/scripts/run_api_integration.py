"""Run the real TypeScript client against a disposable real HTTP API.

No live browser, external request, or generation is started. Jobs are durably
queued in the temporary database with the worker deliberately disabled.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1]
ROOT = FRONTEND.parent
sys.path.insert(0, str(ROOT))

import uvicorn
import yaml
from PIL import Image

from src.api_server import create_app
from src.auth import AuthStore, auth_path
from src.config import Config
from src.models import ProductData
from src.pipeline import compute_input_digest, compute_source_digest
from src.prompts import build_bundle
from src.utils import image_fingerprint, sha256_file, write_json


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="image-frontend-http-") as temporary:
        directory = Path(temporary)
        output = directory / "output"
        product = output / "B012345678"
        (product / "generated").mkdir(parents=True)
        (product / "base_images").mkdir()
        Image.new("RGB", (1536, 2048), "steelblue").save(product / "generated" / "01_hero_white.png")
        Image.new("RGB", (1536, 2048), "ivory").save(product / "base_images" / "01.png")
        Image.new("RGB", (1536, 2048), "tan").save(product / "base_images" / "02.png")
        config_path = directory / "config.yaml"
        raw = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        raw["output"] = {"root": str(output), "keep_base_images": True}
        raw["gemini"]["browser_mode"] = "isolated"
        raw["studio"]["templates"] = str(ROOT / "prompts" / "aiie_studio.yaml")
        raw["gallery"]["enabled"] = False
        raw["sheet"].update(enabled=False, csv_path=str(directory / "tracking.csv"))
        raw["api"]["jobs_db"] = str(directory / "jobs.sqlite3")
        config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        cfg = Config(raw, config_path)
        facts = ProductData(asin="B012345678", title="HTTP contract fixture", brand="Test", scrape_status="ok")
        write_json(product / "product.json", facts.to_dict())
        bundle, _ = build_bundle(facts, product, cfg)
        reference_hashes = [image_fingerprint(path) for path in sorted((product / "base_images").glob("*.png"))]
        generated = product / "generated" / "01_hero_white.png"
        write_json(product / "manifest.json", {
            "asin": facts.asin,
            "product": facts.to_dict(),
            "source_digest": compute_source_digest(facts, reference_hashes),
            "stages": {"scrape": {"status": "ok"}},
            "slots": {
                "01_hero_white": {"status": "ok", "file": "generated/01_hero_white.png",
                                  "file_sha256": sha256_file(generated),
                                  "image_fingerprint": image_fingerprint(generated),
                                  "input_digest": compute_input_digest(cfg, bundle[0], reference_hashes),
                                  "watermark": {"status": "disabled"}}
            },
        })
        password = "frontend http fixture password only"
        auth = AuthStore(auth_path(cfg, directory))
        auth.create_user("admin", "Integration Admin", password, "admin", bootstrap=True)
        token = auth.login("admin", password, "127.0.0.1")["token"]
        app = create_app(config_loader=lambda: Config(yaml.safe_load(config_path.read_text()), config_path),
                         project_root=directory, start_worker=False)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        deadline = time.monotonic() + 10
        while not server.started and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not server.started:
            listener.close()
            raise RuntimeError("Disposable HTTP API failed to start.")
        environment = {**os.environ, "FRONTEND_HTTP_URL": f"http://127.0.0.1:{listener.getsockname()[1]}",
                       "FRONTEND_HTTP_TOKEN": token, "FRONTEND_HTTP_PASSWORD": password}
        try:
            npm = "npm.cmd" if os.name == "nt" else "npm"
            return subprocess.run([npm, "exec", "--", "vitest", "run", "--config", "vite.integration.config.ts"],
                                  cwd=FRONTEND, env=environment, check=False).returncode
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
