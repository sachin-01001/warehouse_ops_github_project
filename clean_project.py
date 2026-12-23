"""clean_project.py - project folder ko halka rakhne ke liye.
  python clean_project.py          -> sirf browser CACHE hatata hai (login/cookies safe)
  python clean_project.py --full   -> poora bot profile bhi hata deta hai (agla run fresh login/CAPTCHA se shuru)
Server band karke chalayein."""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import worker  # noqa: E402

before = worker.disk_report()["profiles_mb"]
if "--full" in sys.argv:
    for d in worker.profile_dirs():
        shutil.rmtree(d, ignore_errors=True)
    print("Poora bot profile hata diya.")
else:
    print("Cache saaf:", worker.clean_profile_cache())
for pyc in ROOT.rglob("__pycache__"):
    shutil.rmtree(pyc, ignore_errors=True)
print(f"Profile size: {before} MB -> {worker.disk_report()['profiles_mb']} MB")
