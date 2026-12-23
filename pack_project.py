"""pack_project.py - zip this project folder (skips browser profiles, caches, secrets).
Usage:  python pack_project.py            -> warehouse_project_YYYYMMDD_HHMM.zip next to this file
        python pack_project.py --with-data  (also include sync_state.json / progress_checkpoint.json)"""
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".idea", ".vscode", "link_debug"}
SKIP_PREFIX = ("bot_profile", "profile_", "chrome_profile")
SKIP_FILES = {".env"}                      # secrets never go in the zip
DATA_FILES = {"sync_state.json", "progress_checkpoint.json", "activity_log.jsonl"}
SKIP_FILES |= {"settings.json"}          # proxy list / admin settings (secrets)
with_data = "--with-data" in sys.argv

out = ROOT / f"warehouse_project_{time.strftime('%Y%m%d_%H%M')}.zip"
count = 0
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(ROOT.rglob("*")):
        if not f.is_file() or f == out or f.suffix == ".zip":
            continue
        rel = f.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.startswith(SKIP_PREFIX) for part in rel.parts):
            continue
        if f.name.startswith("progress_checkpoint_") and not with_data:
            continue
        if f.name in SKIP_FILES or (f.name in DATA_FILES and not with_data):
            continue
        z.write(f, rel.as_posix())
        count += 1
print(f"Packed {count} files -> {out.name} ({out.stat().st_size/1024:.0f} KB)")
