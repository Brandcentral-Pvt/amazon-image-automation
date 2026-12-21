#!/usr/bin/env python3
"""Add cross-file import edges to the assembled knowledge graph."""

import json
import re
from pathlib import Path

# Load the assembled graph
graph_path = Path("G:/Amazon Image Auto/amazon-image-automation/.ua/intermediate/assembled-graph.json")
with open(graph_path, "r", encoding="utf-8") as f:
    graph = json.load(f)

# Build a set of existing node IDs for validation
node_ids = {node["id"] for node in graph["nodes"]}
print(f"Total nodes in graph: {len(node_ids)}")

# Build a set of existing edges for deduplication
existing_edges = set()
for edge in graph["edges"]:
    existing_edges.add((edge["source"], edge["target"], edge["type"]))

print(f"Total existing edges: {len(existing_edges)}")

# ============================================================
# PYTHON IMPORTS (from src/ module imports)
# ============================================================
python_imports = [
    # api_fetcher.py
    ("file:src/api_fetcher.py", "file:src/config.py"),
    ("file:src/api_fetcher.py", "file:src/models.py"),
    ("file:src/api_fetcher.py", "file:src/utils.py"),

    # api_server.py
    ("file:src/api_server.py", "file:src/auth.py"),
    ("file:src/api_server.py", "file:src/sellers.py"),
    ("file:src/api_server.py", "file:src/tracker.py"),
    ("file:src/api_server.py", "file:src/api_settings.py"),
    ("file:src/api_server.py", "file:src/config.py"),
    ("file:src/api_server.py", "file:src/browser.py"),
    ("file:src/api_server.py", "file:src/gemini_session.py"),
    ("file:src/api_server.py", "file:src/jobs.py"),
    ("file:src/api_server.py", "file:src/pipeline.py"),
    ("file:src/api_server.py", "file:src/provenance.py"),
    ("file:src/api_server.py", "file:src/prompt_gallery.py"),
    ("file:src/api_server.py", "file:src/utils.py"),
    ("file:src/api_server.py", "file:src/worker_profiles.py"),
    ("file:src/api_server.py", "file:src/wm_clean.py"),

    # api_settings.py
    ("file:src/api_settings.py", "file:src/config.py"),

    # auth.py
    ("file:src/auth.py", "file:src/config.py"),
    ("file:src/auth.py", "file:src/utils.py"),

    # backends.py
    ("file:src/backends.py", "file:src/config.py"),

    # bot_commands.py
    ("file:src/bot_commands.py", "file:src/backends.py"),
    ("file:src/bot_commands.py", "file:src/config.py"),
    ("file:src/bot_commands.py", "file:src/pipeline.py"),
    ("file:src/bot_commands.py", "file:src/prompt_gallery.py"),
    ("file:src/bot_commands.py", "file:src/provenance.py"),
    ("file:src/bot_commands.py", "file:src/utils.py"),
    ("file:src/bot_commands.py", "file:src/wm_clean.py"),

    # browser.py
    ("file:src/browser.py", "file:src/config.py"),
    ("file:src/browser.py", "file:src/utils.py"),

    # casting.py
    ("file:src/casting.py", "file:src/config.py"),
    ("file:src/casting.py", "file:src/models.py"),
    ("file:src/casting.py", "file:src/product_brief.py"),

    # chatgpt_web.py
    ("file:src/chatgpt_web.py", "file:src/config.py"),
    ("file:src/chatgpt_web.py", "file:src/utils.py"),

    # config.py
    ("file:src/config.py", "file:src/utils.py"),

    # downloader.py
    ("file:src/downloader.py", "file:src/config.py"),
    ("file:src/downloader.py", "file:src/scraper.py"),
    ("file:src/downloader.py", "file:src/utils.py"),

    # gemini_session.py
    ("file:src/gemini_session.py", "file:src/backends.py"),
    ("file:src/gemini_session.py", "file:src/browser.py"),
    ("file:src/gemini_session.py", "file:src/config.py"),

    # gemini_web.py
    ("file:src/gemini_web.py", "file:src/config.py"),
    ("file:src/gemini_web.py", "file:src/utils.py"),

    # lan.py
    ("file:src/lan.py", "file:src/config.py"),
    ("file:src/lan.py", "file:src/utils.py"),

    # pipeline.py
    ("file:src/pipeline.py", "file:src/config.py"),
    ("file:src/pipeline.py", "file:src/backends.py"),
    ("file:src/pipeline.py", "file:src/casting.py"),
    ("file:src/pipeline.py", "file:src/downloader.py"),
    ("file:src/pipeline.py", "file:src/models.py"),
    ("file:src/pipeline.py", "file:src/product_brief.py"),
    ("file:src/pipeline.py", "file:src/prompt_gallery.py"),
    ("file:src/pipeline.py", "file:src/prompts.py"),
    ("file:src/pipeline.py", "file:src/tracker.py"),
    ("file:src/pipeline.py", "file:src/utils.py"),
    ("file:src/pipeline.py", "file:src/wm_clean.py"),
    ("file:src/pipeline.py", "file:src/api_fetcher.py"),

    # planning.py
    ("file:src/planning.py", "file:src/config.py"),
    ("file:src/planning.py", "file:src/product_brief.py"),
    ("file:src/planning.py", "file:src/prompt_gallery.py"),
    ("file:src/planning.py", "file:src/utils.py"),

    # prompts.py
    ("file:src/prompts.py", "file:src/casting.py"),
    ("file:src/prompts.py", "file:src/config.py"),
    ("file:src/prompts.py", "file:src/models.py"),
    ("file:src/prompts.py", "file:src/product_brief.py"),
    ("file:src/prompts.py", "file:src/prompt_gallery.py"),
    ("file:src/prompts.py", "file:src/utils.py"),

    # prompt_gallery.py
    ("file:src/prompt_gallery.py", "file:src/config.py"),
    ("file:src/prompt_gallery.py", "file:src/models.py"),
    ("file:src/prompt_gallery.py", "file:src/utils.py"),

    # provenance.py
    ("file:src/provenance.py", "file:src/config.py"),
    ("file:src/provenance.py", "file:src/prompt_gallery.py"),
    ("file:src/provenance.py", "file:src/utils.py"),

    # scraper.py
    ("file:src/scraper.py", "file:src/config.py"),
    ("file:src/scraper.py", "file:src/models.py"),
    ("file:src/scraper.py", "file:src/utils.py"),
    ("file:src/scraper.py", "file:src/browser.py"),

    # sellers.py
    ("file:src/sellers.py", "file:src/auth.py"),
    ("file:src/sellers.py", "file:src/config.py"),
    ("file:src/sellers.py", "file:src/utils.py"),

    # tracker.py
    ("file:src/tracker.py", "file:src/config.py"),
    ("file:src/tracker.py", "file:src/utils.py"),

    # wm_clean.py
    ("file:src/wm_clean.py", "file:src/config.py"),
    ("file:src/wm_clean.py", "file:src/utils.py"),

    # worker_profiles.py
    ("file:src/worker_profiles.py", "file:src/config.py"),
    ("file:src/worker_profiles.py", "file:src/utils.py"),

    # run.py (root level)
    ("file:run.py", "file:src/config.py"),
    ("file:run.py", "file:src/api_server.py"),
    ("file:run.py", "file:src/browser.py"),
    ("file:run.py", "file:src/pipeline.py"),
    ("file:run.py", "file:src/utils.py"),
]

# ============================================================
# TYPESCRIPT/REACT IMPORTS (from frontend/src/)
# ============================================================
ts_imports = [
    # App.tsx
    ("file:frontend/src/App.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/components/Connection.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/components/OutputSwitcher.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Dashboard.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Asins.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Generation.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Images.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Watermark.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Settings.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Help.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Users.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/components/Common.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/pages/Sellers.tsx"),
    ("file:frontend/src/App.tsx", "file:frontend/src/types.ts"),

    # main.tsx
    ("file:frontend/src/main.tsx", "file:frontend/src/App.tsx"),
    ("file:frontend/src/main.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/main.tsx", "file:frontend/src/index.css"),

    # components/AsinInput.tsx
    ("file:frontend/src/components/AsinInput.tsx", "file:frontend/src/lib/api.ts"),

    # components/Connection.tsx
    ("file:frontend/src/components/Connection.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/components/Connection.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/Connection.tsx", "file:frontend/src/components/Common.tsx"),
    ("file:frontend/src/components/Connection.tsx", "file:frontend/src/types.ts"),

    # components/Downloads.tsx
    ("file:frontend/src/components/Downloads.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/Downloads.tsx", "file:frontend/src/lib/api.ts"),

    # components/GeminiConnection.tsx
    ("file:frontend/src/components/GeminiConnection.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/GeminiConnection.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/components/GeminiConnection.tsx", "file:frontend/src/components/Common.tsx"),

    # components/Images.tsx
    ("file:frontend/src/components/Images.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/Images.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/components/Images.tsx", "file:frontend/src/components/Common.tsx"),

    # components/Jobs.tsx
    ("file:frontend/src/components/Jobs.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/Jobs.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/components/Jobs.tsx", "file:frontend/src/types.ts"),

    # components/OutputSwitcher.tsx
    ("file:frontend/src/components/OutputSwitcher.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/OutputSwitcher.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/components/OutputSwitcher.tsx", "file:frontend/src/types.ts"),

    # components/PlanPanel.tsx
    ("file:frontend/src/components/PlanPanel.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/components/PlanPanel.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/components/PlanPanel.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/components/PlanPanel.tsx", "file:frontend/src/components/Common.tsx"),

    # components/Common.tsx - no relative imports (only lucide-react)

    # context.tsx
    ("file:frontend/src/context.tsx", "file:frontend/src/types.ts"),

    # lib/api.ts
    ("file:frontend/src/lib/api.ts", "file:frontend/src/types.ts"),

    # pages/Asins.tsx
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/components/Images.tsx"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/components/AsinInput.tsx"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/components/Downloads.tsx"),
    ("file:frontend/src/pages/Asins.tsx", "file:frontend/src/components/PlanPanel.tsx"),

    # pages/Dashboard.tsx
    ("file:frontend/src/pages/Dashboard.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Dashboard.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/pages/Dashboard.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Dashboard.tsx", "file:frontend/src/components/Jobs.tsx"),

    # pages/Generation.tsx
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/components/GeminiConnection.tsx"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/components/AsinInput.tsx"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/components/Common.tsx"),
    ("file:frontend/src/pages/Generation.tsx", "file:frontend/src/components/Jobs.tsx"),

    # pages/Help.tsx
    ("file:frontend/src/pages/Help.tsx", "file:frontend/src/components/Common.tsx"),

    # pages/Images.tsx
    ("file:frontend/src/pages/Images.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Images.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Images.tsx", "file:frontend/src/pages/Asins.tsx"),  # imports SlotWorkspace

    # pages/Sellers.tsx
    ("file:frontend/src/pages/Sellers.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Sellers.tsx", "file:frontend/src/components/Common.tsx"),
    ("file:frontend/src/pages/Sellers.tsx", "file:frontend/src/types.ts"),

    # pages/Settings.tsx
    ("file:frontend/src/pages/Settings.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Settings.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Settings.tsx", "file:frontend/src/components/Tabs.tsx"),
    ("file:frontend/src/pages/Settings.tsx", "file:frontend/src/components/GeminiConnection.tsx"),

    # pages/Users.tsx
    ("file:frontend/src/pages/Users.tsx", "file:frontend/src/components/Common.tsx"),
    ("file:frontend/src/pages/Users.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Users.tsx", "file:frontend/src/types.ts"),

    # pages/Watermark.tsx
    ("file:frontend/src/pages/Watermark.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/pages/Watermark.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/pages/Watermark.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/pages/Watermark.tsx", "file:frontend/src/components/Jobs.tsx"),
    ("file:frontend/src/pages/Watermark.tsx", "file:frontend/src/components/AsinInput.tsx"),

    # Test files (optional but good for completeness)
    ("file:frontend/src/test/gemini-connection.test.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/test/gemini-connection.test.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/test/gemini-connection.test.tsx", "file:frontend/src/components/GeminiConnection.tsx"),
    ("file:frontend/src/test/gemini-connection.test.tsx", "file:frontend/src/pages/Generation.tsx"),
    ("file:frontend/src/test/gemini-connection.test.tsx", "file:frontend/src/types.ts"),

    ("file:frontend/src/test/http.integration.test.ts", "file:frontend/src/lib/api.ts"),

    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/components/AsinInput.tsx"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/components/Downloads.tsx"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/components/OutputSwitcher.tsx"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/components/PlanPanel.tsx"),
    ("file:frontend/src/test/studio.test.tsx", "file:frontend/src/types.ts"),

    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/context.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/lib/api.ts"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/components/Connection.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/pages/Generation.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/pages/Settings.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/pages/Asins.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/components/Images.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/components/Jobs.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/components/Tabs.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/types.ts"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/App.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/pages/Users.tsx"),
    ("file:frontend/src/test/workspace.test.tsx", "file:frontend/src/pages/Sellers.tsx"),
]

# Add edges
added = 0
skipped_missing_node = 0
skipped_duplicate = 0

for source, target in python_imports + ts_imports:
    # Verify both nodes exist
    if source not in node_ids:
        print(f"WARNING: Source node not found: {source}")
        skipped_missing_node += 1
        continue
    if target not in node_ids:
        print(f"WARNING: Target node not found: {target}")
        skipped_missing_node += 1
        continue

    edge_key = (source, target, "imports")
    if edge_key in existing_edges:
        skipped_duplicate += 1
        continue

    graph["edges"].append({
        "source": source,
        "target": target,
        "type": "imports",
        "direction": "forward",
        "weight": 0.7
    })
    existing_edges.add(edge_key)
    added += 1

print(f"\nAdded {added} import edges")
print(f"Skipped (missing node): {skipped_missing_node}")
print(f"Skipped (duplicate): {skipped_duplicate}")
print(f"Total edges now: {len(graph['edges'])}")

# Write the updated graph
with open(graph_path, "w", encoding="utf-8") as f:
    json.dump(graph, f, indent=2)

print(f"\nUpdated graph written to {graph_path}")
