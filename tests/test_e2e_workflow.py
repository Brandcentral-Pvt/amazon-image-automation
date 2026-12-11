#!/usr/bin/env python3
"""Live end-to-end Playwright checks for the complete Gemini workflow.

These checks launch Chrome, scrape a real Amazon ASIN, and may generate real
Gemini images, so they are opt-in. The offline regression suite runs with
``python -m pytest -q``; run this module explicitly with::

    set AMZ_LIVE_E2E=1            # Windows
    export AMZ_LIVE_E2E=1         # macOS / Linux
    python -m pytest -q tests/test_e2e_workflow.py

or execute it directly with ``python tests/test_e2e_workflow.py`` and the
variable already set in the environment.

This test validates:
1. Chrome launches with CDP debugging
2. CDP connection works
3. Gemini page loads and is ready
4. Probe command works
5. Auto command (scrape + generate) works
6. Images are generated and saved correctly
"""

import os

import pytest

if os.environ.get("AMZ_LIVE_E2E") != "1":
    pytest.skip(
        "Live Chrome/Gemini end-to-end checks are opt-in; set AMZ_LIVE_E2E=1 to run.",
        allow_module_level=True,
    )

import sys
import time
import json
import subprocess
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright
from src.config import load_config
from src.gemini_session import cdp_reachable, open_automation_chrome
from src.utils import setup_logging

# Setup logging
setup_logging(log_file=Path("logs/test_e2e.log"))

TEST_ASIN = "B0DHXHGLKY"
CDP_ENDPOINT = "http://127.0.0.1:9222"


def test_chrome_launch_and_cdp():
    """Test 1: Launch Chrome with remote debugging and verify CDP."""
    print("\n" + "="*60)
    print("TEST 1: Chrome Launch + CDP Connection")
    print("="*60)
    
    cfg = load_config("config.yaml")
    
    # Kill any existing Chrome
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    subprocess.run(["taskkill", "/F", "/IM", "chromium.exe"], capture_output=True)
    time.sleep(2)
    
    # Launch Chrome with CDP
    print("Launching Chrome with CDP...")
    profile, launched = open_automation_chrome(cfg)
    print(f"Profile: {profile}")
    print(f"Launched: {launched}")
    
    # Wait for CDP to be ready
    for i in range(20):
        if cdp_reachable(CDP_ENDPOINT):
            print(f"[OK] CDP reachable at {CDP_ENDPOINT}")
            break
        time.sleep(0.5)
    else:
        print("[FAIL] CDP NOT reachable after 10 seconds")
        return False
    
    # Test Playwright connection
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(CDP_ENDPOINT, timeout=10000)
            print("[OK] Playwright connected to Chrome")
            print(f"  Browser version: {browser.version}")
            print(f"  Contexts: {len(browser.contexts)}")
            for ctx in browser.contexts:
                print(f"  Pages in context: {len(ctx.pages)}")
                for page in ctx.pages:
                    print(f"    - {page.url}")
            browser.close()  # Just disconnect, don't close Chrome
        return True
    except Exception as e:
        print(f"[FAIL] Playwright connection failed: {e}")
        return False


def test_gemini_page_load():
    """Test 2: Navigate to Gemini and verify page loads."""
    print("\n" + "="*60)
    print("TEST 2: Gemini Page Load")
    print("="*60)
    
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(CDP_ENDPOINT, timeout=10000)
            ctx = browser.contexts[0]
            
            # Find or create Gemini tab
            gemini_page = None
            for page in ctx.pages:
                if "gemini.google.com" in (page.url or ""):
                    gemini_page = page
                    break
            
            if not gemini_page:
                gemini_page = ctx.new_page()
            
            print("Navigating to https://gemini.google.com/images...")
            gemini_page.goto("https://gemini.google.com/images", wait_until="domcontentloaded")
            gemini_page.wait_for_timeout(3000)
            
            print(f"  URL: {gemini_page.url}")
            try:
                title = gemini_page.title()
                # Sanitize title for console encoding
                title = title.encode('ascii', 'replace').decode('ascii')
                print(f"  Title: {title}")
            except Exception:
                print("  Title: [encoding issue]")
            
            # Check for prompt box
            prompt_box = gemini_page.locator('div[contenteditable="true"][aria-label="Enter a prompt for Gemini"]').first
            if prompt_box.count() > 0 and prompt_box.is_visible(timeout=10000):
                print("[OK] Prompt box is visible")
            else:
                print("[WARN] Prompt box not found with primary selector, trying alternatives...")
                for sel in [
                    'discovery-images-page rich-textarea [contenteditable="true"]',
                    'div[contenteditable="true"][role="textbox"]',
                    'rich-textarea [contenteditable="true"]',
                ]:
                    loc = gemini_page.locator(sel).first
                    if loc.count() > 0 and loc.is_visible(timeout=3000):
                        print(f"[OK] Prompt box found with: {sel}")
                        break
                else:
                    print("[FAIL] Prompt box NOT visible")
                    gemini_page.screenshot(path="logs/gemini/test_failure_prompt.png", full_page=True)
                    return False
            
            # Check for attach button
            attach_btn = gemini_page.locator('button[aria-label="Upload & tools"]').first
            if attach_btn.count() > 0 and attach_btn.is_visible(timeout=3000):
                print("[OK] Attach button is visible")
            else:
                print("[WARN] Attach button not found with primary selector")
            
            browser.close()
            return True
    except Exception as e:
        print(f"[FAIL] Gemini page load failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_probe_command():
    """Test 3: Run probe command and verify output."""
    print("\n" + "="*60)
    print("TEST 3: Probe Command")
    print("="*60)
    
    try:
        result = subprocess.run(
            [sys.executable, "run.py", "probe", "--dry-run"],
            capture_output=True, text=True, timeout=60,
            cwd=Path(__file__).resolve().parent.parent
        )
        print(f"Exit code: {result.returncode}")
        if result.stdout:
            print(f"STDOUT:\n{result.stdout}")
        if result.stderr:
            print(f"STDERR:\n{result.stderr}")
        
        # Check output files
        probe_files = list(Path("logs/gemini").glob("probe_*.json"))
        if probe_files:
            latest = max(probe_files, key=lambda p: p.stat().st_mtime)
            print(f"[OK] Probe report: {latest}")
            with open(latest) as f:
                report = json.load(f)
                print(f"  URL: {report.get('url')}")
                print(f"  Buttons found: {len(report.get('buttons') or [])}")
                print(f"  Image count: {report.get('image_count')}")
        else:
            print("[FAIL] No probe report generated")
            return False
        
        selectors_file = Path("logs/gemini/selectors.suggested.yaml")
        if selectors_file.exists():
            print(f"[OK] Selectors suggested: {selectors_file}")
        else:
            print("[FAIL] Selectors file not generated")
            return False
        
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print("[FAIL] Probe command timed out")
        return False
    except Exception as e:
        print(f"[FAIL] Probe command failed: {e}")
        return False


def test_scrape():
    """Test 4: Scrape an ASIN."""
    print("\n" + "="*60)
    print("TEST 4: Scrape ASIN")
    print("="*60)
    
    try:
        result = subprocess.run(
            [sys.executable, "run.py", "scrape", "--asin", TEST_ASIN],
            capture_output=True, text=True, timeout=120,
            cwd=Path(__file__).resolve().parent.parent
        )
        print(f"Exit code: {result.returncode}")
        if result.stdout:
            print(f"STDOUT:\n{result.stdout[-2000:]}")  # Last 2000 chars
        if result.stderr:
            print(f"STDERR:\n{result.stderr[-2000:]}")
        
        # Check output
        asin_dir = Path("output") / TEST_ASIN
        if asin_dir.exists():
            base_images = list((asin_dir / "base_images").glob("*.jpg")) if (asin_dir / "base_images").exists() else []
            print(f"[OK] Output directory: {asin_dir}")
            print(f"  Base images: {len(base_images)}")
            product_json = asin_dir / "product.json"
            if product_json.exists():
                with open(product_json) as f:
                    prod = json.load(f)
                    print(f"  Product: {prod.get('title', 'N/A')[:80]}")
                    print(f"  Brand: {prod.get('brand', 'N/A')}")
            else:
                print("[FAIL] product.json not found")
                return False
        else:
            print(f"[FAIL] Output directory not found: {asin_dir}")
            return False
        
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print("[FAIL] Scrape command timed out")
        return False
    except Exception as e:
        print(f"[FAIL] Scrape command failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_auto_dry_run():
    """Test 5: Auto command in dry-run mode."""
    print("\n" + "="*60)
    print("TEST 5: Auto Command (Dry Run)")
    print("="*60)
    
    try:
        result = subprocess.run(
            [sys.executable, "run.py", "auto", "--asin", TEST_ASIN, "--dry-run"],
            capture_output=True, text=True, timeout=120,
            cwd=Path(__file__).resolve().parent.parent
        )
        print(f"Exit code: {result.returncode}")
        if result.stdout:
            print(f"STDOUT:\n{result.stdout[-3000:]}")
        if result.stderr:
            print(f"STDERR:\n{result.stderr[-2000:]}")
        
        # Check prompts were generated
        prompts_dir = Path("output") / TEST_ASIN / "prompts"
        if prompts_dir.exists():
            prompts_json = prompts_dir / "prompts.json"
            if prompts_json.exists():
                with open(prompts_json) as f:
                    data = json.load(f)
                    # prompts.json has a "slots" array
                    if isinstance(data, dict) and "slots" in data:
                        slots = data["slots"]
                        print(f"[OK] Prompts generated: {len(slots)} slots")
                        for slot in slots[:3]:
                            print(f"  - {slot.get('slot_id')}: {slot.get('prompt', '')[:80]}...")
                    elif isinstance(data, list):
                        print(f"[OK] Prompts generated: {len(data)} slots")
                        for slot in data[:3]:
                            print(f"  - {slot.get('slot_id')}: {slot.get('prompt', '')[:80]}...")
                    else:
                        print(f"[WARN] Unexpected prompts format: {type(data)}")
            else:
                print("[FAIL] prompts.json not found")
                return False
        else:
            print(f"[FAIL] Prompts directory not found: {prompts_dir}")
            return False
        
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print("[FAIL] Auto dry-run timed out")
        return False
    except Exception as e:
        print(f"[FAIL] Auto dry-run failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_auto_generate():
    """Test 6: Auto command with actual generation (SLOW - 2+ minutes)."""
    print("\n" + "="*60)
    print("TEST 6: Auto Command (Actual Generation) - SLOW TEST")
    print("="*60)
    print("This test generates REAL images via Gemini. It will take 2-5 minutes.")
    print("Press Ctrl+C to skip, or wait for completion...")
    
    try:
        # Give user time to cancel
        for i in range(5, 0, -1):
            print(f"  Starting in {i}... (Ctrl+C to skip)")
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nSkipping actual generation test.")
        return True  # Not a failure, just skipped
    
    try:
        result = subprocess.run(
            [sys.executable, "run.py", "auto", "--asin", TEST_ASIN, "--headed"],
            capture_output=True, text=True, timeout=600,  # 10 minutes
            cwd=Path(__file__).resolve().parent.parent
        )
        print(f"Exit code: {result.returncode}")
        if result.stdout:
            print(f"STDOUT:\n{result.stdout[-5000:]}")
        if result.stderr:
            print(f"STDERR:\n{result.stderr[-3000:]}")
        
        # Check generated images
        gen_dir = Path("output") / TEST_ASIN / "generated"
        if gen_dir.exists():
            images = list(gen_dir.glob("*.png"))
            print(f"[OK] Generated images: {len(images)}")
            for img in images:
                print(f"  - {img.name} ({img.stat().st_size / 1024:.1f} KB)")
        else:
            print(f"[FAIL] Generated directory not found: {gen_dir}")
            return False
        
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print("[FAIL] Auto generation timed out (10 min)")
        return False
    except Exception as e:
        print(f"[FAIL] Auto generation failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_health_check():
    """Test 7: Health check command."""
    print("\n" + "="*60)
    print("TEST 7: Health Check Command")
    print("="*60)
    
    try:
        result = subprocess.run(
            [sys.executable, "run.py", "health", "--deep"],
            capture_output=True, text=True, timeout=30,
            cwd=Path(__file__).resolve().parent.parent
        )
        print(f"Exit code: {result.returncode}")
        if result.stdout:
            print(f"STDOUT:\n{result.stdout}")
        if result.stderr:
            print(f"STDERR:\n{result.stderr}")
        
        return result.returncode == 0
    except Exception as e:
        print(f"[FAIL] Health check failed: {e}")
        return False


def main():
    """Run all E2E tests."""
    print("="*60)
    print("END-TO-END WORKFLOW TEST SUITE")
    print("="*60)
    print(f"Test ASIN: {TEST_ASIN}")
    print(f"CDP Endpoint: {CDP_ENDPOINT}")
    print(f"Working Dir: {Path(__file__).resolve().parent.parent}")
    
    # Ensure logs directory
    Path("logs/gemini").mkdir(parents=True, exist_ok=True)
    Path("output/.locks").mkdir(parents=True, exist_ok=True)
    
    tests = [
        ("Chrome Launch + CDP", test_chrome_launch_and_cdp),
        ("Gemini Page Load", test_gemini_page_load),
        ("Probe Command", test_probe_command),
        ("Scrape ASIN", test_scrape),
        ("Auto Dry-Run", test_auto_dry_run),
        ("Health Check", test_health_check),
        ("Auto Generate (SLOW)", test_auto_generate),  # Run actual generation
    ]
    
    results = {}
    for name, test_fn in tests:
        try:
            print(f"\n{'='*60}")
            print(f"Running: {name}")
            print(f"{'='*60}")
            results[name] = test_fn()
            status = "[OK] PASS" if results[name] else "[FAIL] FAIL"
            print(f"\n{status}: {name}")
        except KeyboardInterrupt:
            print(f"\n[WARN] Interrupted during: {name}")
            results[name] = False
            break
        except Exception as e:
            print(f"\n[FAIL] ERROR in {name}: {e}")
            import traceback
            traceback.print_exc()
            results[name] = False
    
    # Summary
    print("\n" + "="*60)
    print("TEST SUMMARY")
    print("="*60)
    for name, passed in results.items():
        status = "[OK] PASS" if passed else "[FAIL] FAIL"
        print(f"  {status}: {name}")
    
    all_passed = all(results.values())
    print(f"\nOverall: {'ALL TESTS PASSED' if all_passed else 'SOME TESTS FAILED'}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())