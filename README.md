# Warehouse Ops & Universal Book Extractor Studio

FastAPI backend (`server.py`, port 8000) + single-file UI (`index.html`, served at `/`).

## Start in 3 steps (Windows)

1. Install Python 3.10+ (tick "Add to PATH").
2. Double-click **`start_helper.bat`** (it runs `run_server.bat`, which creates `.venv`, installs `requirements.txt` and the Playwright browsers on first run).
3. The UI opens at **http://localhost:8000**. Demo logins (change them in the Admin tab):
   `admin / Admin@123` · `packer / Packer@123` · `extractor / Extract@123`

Manual start: `pip install -r requirements.txt && python -m playwright install chromium firefox && python -m uvicorn server:app --port 8000`

## Fast-test checklist (about 60 seconds, no Amazon needed)

| Check | How |
|---|---|
| Server alive | open `http://localhost:8000/health` |
| Extractor UI, table, filters, exports | Login `extractor` → **Load sample inputs** → tick **Mock fixture mode** → **Run batch**. Rows appear instantly; try the filter box, binding pills, **Columns**, `.xlsx`/`.csv`. |
| Pipeline without browser | tick **Dry run** instead of Mock |
| Section 5 sequence reset | put 2 lines in Section 5, Top-N = 3 → sequence restarts at 1 per input |
| Rank tab | Login `extractor` → Tab 2 → **Mock fixture mode** → Run → export 2-sheet `.xlsx` |
| Stock & QC | Login `packer` → **Load sample data** → Box Series `BX-001` → scan a listed barcode (manual input) → fill weight → **QC OK**. Scans within 3 s are ignored. The log re-syncs every 5 s. |
| Admin | Login `admin` → create user, reset password, toggle active, trigger stock sync |

## Live Amazon runs

- Untick Mock/Dry run. Choose marketplace + browser (Edge default, falls back to Chromium if Edge is missing).
- **Background Browser (Headless)** can be flipped mid-run; the switch is applied between items (or immediately on a CAPTCHA, which forces a visible window).
- **Fast Test / Turbo** shortens post-load pauses, skips scroll sweeps when results are already present, blocks fonts/media, and retries fewer times. Use **Max items** for quick samples.
- CAPTCHA: the run pauses, a banner appears, you solve it in the browser window, then press **Resume** (it also auto-detects completion).
- Progress is checkpointed to `progress_checkpoint.json`; use **Resume checkpoint** after a stop/crash.
- One shared browser session is reused across runs (single tab enforced). Admin → *Close shared browser* resets it.

## Notes & limits

- Amazon changes its page markup often. Selectors live in the `EXTRACT_JS`, `LISTING_JS` and `RANK_JS` constants at the top of the scraping section of `server.py` — adjust there if a field comes back empty. Box-set expansion and the Best Sellers card parsing are best-effort.
- The Top 1-100 rank run reads Best Sellers (Books) pages 1-2 per marketplace; with "detect binding" on it visits each product to keep only Hardcover/Paperback (slower — use Turbo or mock for testing).
- Automated access may be restricted by Amazon's terms; keep volumes and pacing reasonable.
- Data lives in `data/` (`users.json`, `warehouse.db`, last stock upload). Back it up before upgrading.
