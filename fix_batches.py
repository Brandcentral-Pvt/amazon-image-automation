#!/usr/bin/env python3
"""Fix batch JSON files to include all files from batches.json, even those skipped by structure analyzer."""

import json
import hashlib
import glob
from pathlib import Path

# Mapping of batch index -> skipped files with their metadata from batches.json
SKIPPED_FILES = {
    2: [
        ("clean.bat", "batch", "script", 13),
        ("generate.bat", "batch", "script", 13),
        ("login.bat", "batch", "script", 13),
        ("pytest.ini", "config", "config", 3),
        ("requirements-dev.txt", "txt", "docs", 3),
        ("requirements.txt", "txt", "docs", 14),
        ("run.bat", "batch", "script", 13),
        ("scrape.bat", "batch", "script", 13),
    ],
    3: [
        ("DOCUMENTATION/all_prompts_readable.txt", "txt", "docs", 1117),
    ],
    4: [
        ("creatorsapi-nodejs-sdk/creatorsapi-nodejs-sdk/LICENSE.txt", "txt", "docs", 202),
        ("creatorsapi-nodejs-sdk/creatorsapi-nodejs-sdk/NOTICE.txt", "txt", "docs", 1),
    ],
    5: [
        ("frontend/.env.local.example", "config", "config", 2),
        ("frontend/index.html", "html", "markup", 18),
    ],
    6: [
        ("DOCUMENTATION/project_flowchart.mmd", "mmd", "code", 17),
        ("creatorsapi-nodejs-sdk/creatorsapi-nodejs-sdk/.babelrc", "unknown", "code", 15),
    ],
    10: [
        ("frontend/src/index.css", "css", "markup", 1590),
    ],
}

def get_language_label(lang):
    """Convert language to a human-readable label."""
    labels = {
        "batch": "batch",
        "config": "config",
        "txt": "txt",
        "html": "html",
        "mmd": "mermaid",
        "unknown": "text",
        "css": "css",
    }
    return labels.get(lang, lang)

def get_category_label(cat):
    """Convert fileCategory to a human-readable label."""
    labels = {
        "script": "script",
        "config": "config",
        "docs": "docs",
        "markup": "markup",
        "code": "code",
    }
    return labels.get(cat, cat)

def create_file_node(filepath, lang, cat, lines):
    """Create a file node for a skipped file."""
    name = Path(filepath).name
    lang_label = get_language_label(lang)
    cat_label = get_category_label(cat)
    return {
        "id": f"file:{filepath}",
        "type": "file",
        "name": name,
        "filePath": filepath,
        "summary": f"{lang_label} file ({cat_label}) with {lines} lines",
        "tags": [lang_label, cat_label],
        "complexity": "simple"
    }

def fix_batch(batch_index):
    """Fix a single batch JSON file."""
    batch_path = Path(f".ua/intermediate/batch-{batch_index}.json")
    if not batch_path.exists():
        print(f"Batch {batch_index} file not found: {batch_path}")
        return False

    with open(batch_path, 'r', encoding='utf-8') as f:
        batch = json.load(f)

    # Get existing file nodes to avoid duplicates
    existing_files = set()
    for node in batch.get("nodes", []):
        if node.get("type") == "file":
            existing_files.add(node.get("filePath", ""))

    # Add missing file nodes
    skipped = SKIPPED_FILES.get(batch_index, [])
    added = 0
    for filepath, lang, cat, lines in skipped:
        if filepath not in existing_files:
            node = create_file_node(filepath, lang, cat, lines)
            batch["nodes"].append(node)
            added += 1

    if added > 0:
        # Write updated batch
        with open(batch_path, 'w', encoding='utf-8') as f:
            json.dump(batch, f, indent=2, ensure_ascii=False)
        print(f"Batch {batch_index}: Added {added} file nodes")
    else:
        print(f"Batch {batch_index}: No missing files to add")

    # Update receipt
    receipt_path = Path(f".ua/intermediate/batch-{batch_index}.complete.json")
    if receipt_path.exists():
        sha256 = hashlib.sha256(batch_path.read_bytes()).hexdigest()
        with open(receipt_path, 'r', encoding='utf-8') as f:
            receipt = json.load(f)
        receipt["parts"][0]["sha256"] = sha256
        with open(receipt_path, 'w', encoding='utf-8') as f:
            json.dump(receipt, f, indent=2, ensure_ascii=False)
        print(f"  Updated receipt with SHA256: {sha256[:16]}...")

    return True

def main():
    for batch_idx in sorted(SKIPPED_FILES.keys()):
        fix_batch(batch_idx)
    print("\nAll batches fixed!")

if __name__ == "__main__":
    main()