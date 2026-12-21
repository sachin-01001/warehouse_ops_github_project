import os
import re
import io
import json
import time
import random
import shutil
import subprocess
import threading
from datetime import datetime
from typing import List, Optional, Dict, Any
from urllib.parse import quote_plus, urlparse, urljoin, parse_qs, urlencode, urlunparse

from bs4 import BeautifulSoup
from fastapi.responses import FileResponse
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
import openpyxl

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

try:
    import pdfplumber
except Exception:
    pdfplumber = None

try:
    from playwright.sync_api import sync_playwright
except Exception:
    sync_playwright = None

import worker as W
from worker import *  # noqa: F401,F403 (helpers, PROGRESS_STATE, run_extraction_worker ...)

app = FastAPI(title="Warehouse Ops & Universal Book Extractor Studio Backend v33")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ExtractRequest(BaseModel):
    mode: str
    items: List[Dict[str, Any]]
    marketplace: str = "amazon.in"
    max_pages: int = 1
    headless: bool = False
    browser: str = "edge"
    selected_fields: Optional[List[str]] = None
    concurrency: int = 1
    turbo: bool = False
    http_first: Optional[bool] = None
    proxy: Optional[str] = None
    proxy_rotate: bool = False


class VisibilityRequest(BaseModel):
    headless: bool


@app.get("/")
def serve_ui():
    """Laptop par http://localhost:8000/ se UI khulti hai (GitHub Pages ki zaroorat nahi)."""
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    if os.path.exists(f):
        return FileResponse(f)
    raise HTTPException(status_code=404, detail="index.html server.py ke saath rakhein")


@app.get("/maintenance/disk")
def maintenance_disk():
    return disk_report()


@app.post("/maintenance/clean-cache")
def maintenance_clean_cache():
    if PROGRESS_STATE.get("running"):
        raise HTTPException(status_code=409, detail="Extraction chal raha hai — khatam hone ke baad clean karein.")
    return {**clean_profile_cache(), **disk_report()}


@app.middleware("http")
async def _allow_private_network(request, call_next):
    """HTTPS page (GitHub Pages) -> http://localhost needs this header on the CORS preflight."""
    resp = await call_next(request)
    if request.headers.get("access-control-request-private-network"):
        resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


@app.get("/health")
def health():
    return {"status": "ok", "version": "v41+universal", "browser": "edge/firefox/chromium", "chrome_ready": sync_playwright is not None}


@app.post("/shutdown")
def shutdown_server():
    """Frontend se Server OFF dabane par uvicorn process ko band karein."""
    def _die():
        time.sleep(0.6)
        os._exit(0)
    threading.Thread(target=_die, daemon=True).start()
    return {"ok": True, "shutting_down": True, "message": "Server band ho raha hai..."}


@app.post("/browser/visibility")
def set_browser_visibility(req: VisibilityRequest):
    with PROGRESS_LOCK:
        PROGRESS_STATE["headless"] = bool(req.headless)
        PROGRESS_STATE["visibility_toggle_requested"] = True
    return {"ok": True, "headless": bool(req.headless)}


@app.post("/extract/resume-captcha")
def resume_after_captcha():
    with PROGRESS_LOCK:
        PROGRESS_STATE["captcha_confirmed_resume"] = True
        PROGRESS_STATE["captcha_paused"] = False
        PROGRESS_STATE["status_msg"] = "✅ OK clicked — resuming working..."
    return {"ok": True, "resumed": True}


@app.post("/extract/start")
def start_extraction(req: ExtractRequest):
    # Allow any marketplace so vendor/publisher links (Goodreads, Scholastic, Simon & Schuster, etc.)
    # can be extracted via the generic book-page parser in worker.py.
    if not req.marketplace or not isinstance(req.marketplace, str):
        req.marketplace = "amazon.in"
    with PROGRESS_LOCK:
        if PROGRESS_STATE["running"]:
            raise HTTPException(status_code=409, detail="Extraction already running")
    W.SPEED_FACTOR = 0.35 if req.turbo else 1.0
    W.HTTP_FIRST = bool(req.http_first) if req.http_first is not None else W.HTTP_FIRST_DEFAULT
    t = threading.Thread(
        target=run_extraction_worker,
        args=(req.mode, req.items, req.marketplace, req.max_pages, req.headless, req.browser, req.selected_fields, req.proxy, req.proxy_rotate),
        daemon=True,
    )
    t.start()
    return {"started": True, "marketplace": req.marketplace, "total": len(req.items)}


@app.get("/extract/progress")
def get_progress():
    with PROGRESS_LOCK:
        return dict(PROGRESS_STATE)


@app.get("/checkpoint")
def get_checkpoint():
    if os.path.exists(CHECKPOINT_FILE):
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            return {"rows": json.load(f)}
    return {"rows": []}


@app.delete("/checkpoint")
def clear_checkpoint():
    if os.path.exists(CHECKPOINT_FILE):
        os.remove(CHECKPOINT_FILE)
    return {"cleared": True}


@app.post("/pdf/extract-entries")
async def parse_pdf_to_title_author(file: UploadFile = File(...)):
    content = await file.read()
    lines: List[str] = []

    if pdfplumber is not None:
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for pg in pdf.pages:
                    for tbl in pg.extract_tables() or []:
                        for row in tbl:
                            cells = [clean_str(c) for c in row if clean_str(c)]
                            if len(cells) >= 2:
                                lines.append(f"{cells[0]} | {cells[1]}")
                    for ln in (pg.extract_text() or "").splitlines():
                        if clean_str(ln):
                            lines.append(clean_str(ln))
        except Exception:
            pass

    if not lines and PdfReader is not None:
        reader = PdfReader(io.BytesIO(content))
        for pg in reader.pages:
            for ln in (pg.extract_text() or "").splitlines():
                if clean_str(ln):
                    lines.append(clean_str(ln))

    entries: List[Dict[str, str]] = []
    seen = set()
    skip_headers = {"title", "book title", "author", "isbn", "sr", "no", "s.no"}

    for ln in lines:
        if len(ln) < 3 or ln.isdigit():
            continue
        title, author = "", ""
        if "|" in ln:
            parts = [clean_str(x) for x in ln.split("|") if clean_str(x)]
            title = parts[0] if len(parts) > 0 else ""
            author = parts[1] if len(parts) > 1 else ""
        elif "\t" in ln:
            parts = [clean_str(x) for x in ln.split("\t") if clean_str(x)]
            title = parts[0] if len(parts) > 0 else ""
            author = parts[1] if len(parts) > 1 else ""
        elif " - " in ln:
            parts = ln.rsplit(" - ", 1)
            title, author = clean_str(parts[0]), clean_str(parts[1])
        elif " by " in ln.lower():
            parts = re.split(r"\s+by\s+", ln, maxsplit=1, flags=re.I)
            title, author = clean_str(parts[0]), clean_str(parts[1])
        else:
            title = clean_str(ln)

        if title.lower() in skip_headers:
            continue
        key = f"{title.lower()}::{author.lower()}"
        if title and key not in seen:
            seen.add(key)
            entries.append({"title": title, "author": author})

    return {"count": len(entries), "entries": entries}


@app.post("/pdf/extract-table-xlsx")
async def export_pdf_to_detailed_excel(file: UploadFile = File(...)):
    content = await file.read()
    all_rows: List[List[str]] = []

    if pdfplumber is not None:
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for pg_idx, pg in enumerate(pdf.pages, start=1):
                    tables = pg.extract_tables() or []
                    if tables:
                        for tbl in tables:
                            for row in tbl:
                                cleaned = [clean_str(c) for c in row]
                                if any(cleaned):
                                    all_rows.append([f"Page {pg_idx}"] + cleaned)
                    else:
                        for ln in (pg.extract_text() or "").splitlines():
                            s = clean_str(ln)
                            if not s:
                                continue
                            if "\t" in s:
                                parts = [clean_str(x) for x in s.split("\t")]
                            elif "|" in s:
                                parts = [clean_str(x) for x in s.split("|")]
                            elif "  " in s:
                                parts = [clean_str(x) for x in re.split(r"\s{2,}", s)]
                            else:
                                parts = [s]
                            all_rows.append([f"Page {pg_idx}"] + parts)
        except Exception:
            pass

    if not all_rows and PdfReader is not None:
        reader = PdfReader(io.BytesIO(content))
        for pg_idx, pg in enumerate(reader.pages, start=1):
            for ln in (pg.extract_text() or "").splitlines():
                s = clean_str(ln)
                if s:
                    all_rows.append([f"Page {pg_idx}", s])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PDF_Extracted_Data"
    max_cols = max((len(r) for r in all_rows), default=2)
    ws.append(["Page"] + [f"Column {i}" for i in range(1, max_cols)])
    for r in all_rows:
        ws.append(r + [""] * (max_cols - len(r)))

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="pdf_extracted_table.xlsx"'},
    )


# ---------------- AMAZON TOP 1-100 SALES RANK BOOKS ----------------
TOP100_PROGRESS: Dict[str, Any] = {
    "running": False,
    "status_msg": "Idle",
    "in_rows": [],
    "com_rows": [],
}
TOP100_LOCK = threading.Lock()


class Top100Request(BaseModel):
    browser: str = "edge"
    headless: bool = False
    limit: int = 100


def scrape_bestseller_books_for_site(page, marketplace: str, limit: int = 100) -> List[Dict[str, Any]]:
    base_domain = f"https://www.{marketplace}"
    bestseller_urls = [
        f"{base_domain}/gp/bestsellers/books",
        f"{base_domain}/gp/bestsellers/books/ref=zg_bs_pg_1?ie=UTF8&pg=1",
        f"{base_domain}/gp/bestsellers/books/ref=zg_bs_pg_2?ie=UTF8&pg=2",
    ]
    book_urls: List[str] = []
    for u in bestseller_urls:
        if len(book_urls) >= limit:
            break
        with TOP100_LOCK:
            TOP100_PROGRESS["status_msg"] = f"Loading {marketplace} bestsellers ({len(book_urls)} found)..."
        if safe_goto_url(page, u):
            for _ in range(10):
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(500)
            for bu in extract_book_urls_from_listing_html(page.content(), base_domain):
                if bu not in book_urls:
                    book_urls.append(bu)
                if len(book_urls) >= limit:
                    break

    collected: List[Dict[str, Any]] = []
    for idx, bu in enumerate(book_urls[:limit], start=1):
        with TOP100_LOCK:
            TOP100_PROGRESS["status_msg"] = f"{marketplace} Rank {idx}/{min(limit, len(book_urls))} (Matched: {len(collected)})..."
        if not safe_goto_url(page, bu):
            continue
        html_now = page.content()
        parsed = parse_product_page_dom(html_now, bu, marketplace, f"Top-{limit}")
        if not parsed:
            continue
        b_low = (parsed.get("binding") or "").lower()
        if not ("hardcover" in b_low or "paperback" in b_low):
            soup_p = BeautifulSoup(html_now, "lxml")
            for sw in soup_p.select("#tmmSwatches .swatchElement a[href*='/dp/']"):
                sw_txt = clean_str(sw.parent.get_text(" ", strip=True) if sw.parent else "").lower()
                if "paperback" in sw_txt or "hardcover" in sw_txt:
                    alt_url = urljoin(base_domain, sw["href"]).split("?")[0]
                    if safe_goto_url(page, alt_url):
                        parsed_alt = parse_product_page_dom(page.content(), alt_url, marketplace, f"Top-{limit}")
                        if parsed_alt and ("hardcover" in (parsed_alt.get("binding") or "").lower() or "paperback" in (parsed_alt.get("binding") or "").lower()):
                            parsed = parsed_alt
                            b_low = (parsed.get("binding") or "").lower()
                            break
        if "hardcover" in b_low or "paperback" in b_low:
            if not parsed.get("sales_rank"):
                parsed["sales_rank"] = str(idx)
            collected.append(parsed)
    return collected


def run_top100_worker(browser_name: str = "edge", headless: bool = False, limit: int = 100):
    with TOP100_LOCK:
        TOP100_PROGRESS.update({"running": True, "status_msg": "Starting Top 1-100 extraction...", "in_rows": [], "com_rows": []})
    try:
        with sync_playwright() as p:
            session, page, _ = launch_browser_session(p, browser_name, "top100", headless=headless)
            force_single_tab(page)
            in_rows = scrape_bestseller_books_for_site(page, "amazon.in", limit)
            with TOP100_LOCK:
                TOP100_PROGRESS["in_rows"] = in_rows
            com_rows = scrape_bestseller_books_for_site(page, "amazon.com", limit)
            with TOP100_LOCK:
                TOP100_PROGRESS["com_rows"] = com_rows
            close_browser_session(session)
        with TOP100_LOCK:
            TOP100_PROGRESS.update({
                "running": False,
                "status_msg": f"✅ Done — amazon.in: {len(in_rows)} rows, amazon.com: {len(com_rows)} rows.",
            })
    except Exception as e:
        with TOP100_LOCK:
            TOP100_PROGRESS.update({"running": False, "status_msg": f"Top 100 error: {e}"})


@app.post("/top100/start")
def start_top100(req: Top100Request):
    with TOP100_LOCK:
        if TOP100_PROGRESS["running"]:
            raise HTTPException(status_code=409, detail="Top 100 job already running")
    t = threading.Thread(
        target=run_top100_worker,
        args=(req.browser, req.headless, max(1, min(100, req.limit))),
        daemon=True,
    )
    t.start()
    return {"started": True}


@app.get("/top100/progress")
def get_top100_progress():
    with TOP100_LOCK:
        return dict(TOP100_PROGRESS)



STOCK_STORE: Dict[str, Dict[str, Any]] = {}
STOCK_VERSION: int = 1
STOCK_UPDATES_LOG: List[Dict[str, Any]] = []
PACKING_QC_RECORDS: List[Dict[str, Any]] = []
PACKING_VERSION: int = 1
WAREHOUSE_STORE_LOCK = threading.Lock()


class StockBulkPayload(BaseModel):
    items: List[Dict[str, Any]] = []
    replace_existing: bool = False


class StockSingleUpdate(BaseModel):
    row: Dict[str, Any]
    version: int = 0


class PackingQcPayload(BaseModel):
    record: Dict[str, Any]


@app.post("/stock/bulk-upload")
def upload_stock_bulk(payload: StockBulkPayload):
    global STOCK_VERSION
    with WAREHOUSE_STORE_LOCK:
        if payload.replace_existing:
            STOCK_STORE.clear()
        count = 0
        for item in payload.items:
            code = re.sub(r"[^A-Za-z0-9]", "", str(item.get("isbn") or "")).upper()
            if not code:
                continue
            STOCK_STORE[code] = {
                "isbn": code,
                "location": str(item.get("location") or "").strip(),
                "restriction": str(item.get("restriction") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "author": str(item.get("author") or "").strip(),
                "publisher": str(item.get("publisher") or "").strip(),
                "wh02_stock": item.get("wh02_stock", item.get("wh02", 0)),
                "wh03_stock": item.get("wh03_stock", item.get("wh03", 0)),
                "total_stock": item.get("total_stock", item.get("totalStock", 0)),
                "comment": str(item.get("comment") or "").strip(),
            }
            count += 1
        STOCK_VERSION += 1
        STOCK_UPDATES_LOG.append({"version": STOCK_VERSION, "bulk_count": count, "ts": time.time()})
        return {"ok": True, "loaded": count, "total_stored": len(STOCK_STORE), "version": STOCK_VERSION}


@app.post("/stock/update")
def update_single_stock(req: StockSingleUpdate):
    global STOCK_VERSION
    r = req.row or {}
    code = re.sub(r"[^A-Za-z0-9]", "", str(r.get("isbn") or "")).upper()
    if not code:
        raise HTTPException(status_code=400, detail="Valid ISBN is required")
    with WAREHOUSE_STORE_LOCK:
        existing = STOCK_STORE.get(code, {"isbn": code})
        existing.update({
            "location": str(r.get("location") if r.get("location") is not None else existing.get("location", "")).strip(),
            "total_stock": r.get("stock", r.get("total_stock", existing.get("total_stock", 0))),
            "comment": str(r.get("comment") if r.get("comment") is not None else existing.get("comment", "")).strip(),
        })
        STOCK_STORE[code] = existing
        STOCK_VERSION += 1
        STOCK_UPDATES_LOG.append({"version": STOCK_VERSION, "item": existing, "ts": time.time()})
        return {"ok": True, "version": STOCK_VERSION, "item": existing}


@app.get("/stock/sync")
def sync_stock(since: int = 0):
    with WAREHOUSE_STORE_LOCK:
        changed = [entry["item"] for entry in STOCK_UPDATES_LOG if entry["version"] > since and "item" in entry]
        return {"version": STOCK_VERSION, "total_items": len(STOCK_STORE), "updates": changed[-500:]}


@app.post("/packing/qc-record")
def save_packing_qc(payload: PackingQcPayload):
    global PACKING_VERSION
    rec = dict(payload.record or {})
    rec["saved_at"] = datetime.now().isoformat(timespec="seconds")
    with WAREHOUSE_STORE_LOCK:
        PACKING_QC_RECORDS.insert(0, rec)
        PACKING_VERSION += 1
        return {"ok": True, "version": PACKING_VERSION, "total_qc": len(PACKING_QC_RECORDS)}


@app.get("/packing/sync")
def sync_packing(since: int = 0):
    with WAREHOUSE_STORE_LOCK:
        return {
            "version": PACKING_VERSION,
            "changed": PACKING_VERSION > since,
            "records": PACKING_QC_RECORDS[:500],
        }


# ---------------- Admin-authenticated manual PULL / PUSH (replacing auto-sync) ----------------
class AdminKeyPayload(BaseModel):
    admin_key: str


def _require_admin(admin_key: str) -> bool:
    return admin_key == "asswc"


@app.post("/stock/push")
def stock_push(payload: StockBulkPayload, admin_key: str = Form(...)):
    """Manual PUSH: admin pushes stock to server. Requires admin key."""
    if not _require_admin(admin_key):
        raise HTTPException(status_code=401, detail="Admin access required")
    return upload_stock_bulk(payload)


@app.get("/stock/pull")
def stock_pull(since: int = 0, admin_key: str = ""):
    """Manual PULL: admin pulls stock changes from server. Requires admin key."""
    if not _require_admin(admin_key):
        raise HTTPException(status_code=401, detail="Admin access required")
    return sync_stock(since=since)


@app.post("/packing/pull")
def packing_pull(admin_key: str = Form(...)):
    """Manual PULL packing QC: admin pulls packing records from server."""
    if not _require_admin(admin_key):
        raise HTTPException(status_code=401, detail="Admin access required")
    return sync_packing(since=0)


# ---------------- Browser Extension: Auto-load from project folder (no file selection) ----------------

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

_EXT_SRC_DIRS = {
    "chrome": os.path.join(PROJECT_DIR, "Extention", "chrome"),
    "edge": os.path.join(PROJECT_DIR, "Extention", "Microsoft Edge"),
    "firefox": os.path.join(PROJECT_DIR, "Extention", "firefox"),
}


def _ext_src_dir(browser: str) -> str:
    """Return the project's Extention/<browser> source directory."""
    return _EXT_SRC_DIRS.get((browser or "chrome").lower(), _EXT_SRC_DIRS["chrome"])


@app.post("/admin/auto-load-extension")
def admin_auto_load_extension(browser: str = Form("chrome"), admin_key: str = Form("")):
    """Auto-load extension from project's Extention/<browser> folder into the browser. No file selection needed."""
    if not _require_admin(admin_key):
        raise HTTPException(status_code=401, detail="Admin access required")
    browser = (browser or "chrome").lower()
    src_dir = _ext_src_dir(browser)
    if not os.path.isdir(src_dir):
        return {"ok": False, "error": f"Extension folder not found: {src_dir}"}
    manifest = os.path.join(src_dir, "manifest.json")
    if not os.path.exists(manifest):
        return {"ok": False, "error": f"manifest.json not found in {src_dir}"}
    # Stage files to install dir (clean copy from project folder)
    install_dir = _get_ext_install_dir(browser)
    os.makedirs(install_dir, exist_ok=True)
    # Stage files cleanly to install_dir (overwrite existing files)
    for item in os.listdir(src_dir):
        s = os.path.join(src_dir, item)
        d = os.path.join(install_dir, item)
        if os.path.isdir(s):
            shutil.rmtree(d, ignore_errors=True)
            shutil.copytree(s, d)
        else:
            shutil.copy2(s, d)
    # Launch browser with extension loaded
    launch_result = _launch_browser_with_extension(browser, install_dir)
    return {
        "ok": True,
        "browser": browser,
        "staged": install_dir,
        "source": src_dir,
        "launch": launch_result,
    }


@app.get("/admin/ext-status")
def admin_ext_status(browser: str = "chrome"):
    """Get extension status — checks if extension files are staged for the browser."""
    browser = (browser or "chrome").lower()
    ext_dir = _get_ext_install_dir(browser)
    manifest = _find_manifest(ext_dir)
    active = manifest is not None
    return {
        "ok": True,
        "browser": browser,
        "active": active,
        "path": ext_dir,
        "status": "extension_loaded" if active else "not_loaded",
    }


@app.post("/admin/ext-toggle")
def admin_ext_toggle(browser: str = Form("chrome"), admin_key: str = Form("")):
    """Toggle extension ON/OFF. ON: launch browser with extension loaded from project folder. OFF: mark inactive."""
    if not _require_admin(admin_key):
        raise HTTPException(status_code=401, detail="Admin access required")
    browser = (browser or "chrome").lower()
    src_dir = _ext_src_dir(browser)
    install_dir = _get_ext_install_dir(browser)
    os.makedirs(install_dir, exist_ok=True)
    if os.path.exists(os.path.join(src_dir, "manifest.json")):
        for item in os.listdir(src_dir):
            s = os.path.join(src_dir, item)
            d = os.path.join(install_dir, item)
            if os.path.isdir(s):
                shutil.rmtree(d, ignore_errors=True)
                shutil.copytree(s, d)
            else:
                shutil.copy2(s, d)
    manifest = _find_manifest(install_dir)
    if not manifest:
        return {
            "ok": False,
            "error": f"No extension files for {browser}. Source folder: {src_dir}",
        }
    launch_result = _launch_browser_with_extension(browser, install_dir)
    active = bool(launch_result.get("ok", False))
    return {
        "ok": True,
        "browser": browser,
        "active": active,
        "method": f"{browser}_load_extension",
        "message": "Extension loaded into browser" if active else "Failed to load extension",
        "launch": launch_result,
    }


def _get_ext_install_dir(browser: str) -> str:
    """Return a base directory under which we stage the extension for the browser."""
    base = os.path.join(os.path.expanduser("~"), ".cloude_web_scraper", "extensions", browser.lower())
    os.makedirs(base, exist_ok=True)
    return base


def _find_manifest(ext_dir: str):
    """Search for manifest.json at root, one level deep, or any nested depth."""
    root_manifest = os.path.join(ext_dir, "manifest.json")
    if os.path.exists(root_manifest):
        return root_manifest
    try:
        for root, dirs, files in os.walk(ext_dir):
            depth = root.replace(ext_dir, "").count(os.sep)
            if depth >= 3:
                continue
            for f in files:
                if f == "manifest.json":
                    return os.path.join(root, f)
    except Exception:
        pass
    return None


def _launch_browser_with_extension(browser: str, ext_dir: str) -> dict:
    """Launch Chrome/Firefox/Edge with --load-extension pointing at ext_dir."""
    try:
        if browser == "firefox":
            manifest = os.path.join(ext_dir, "manifest.json")
            if not os.path.exists(manifest):
                return {"ok": False, "error": "manifest.json not found for Firefox"}
            # Firefox does not support --load-extension for temporary add-ons in a
            # normal launch, so we launch it with the profile's extensions folder.
            # A sideloaded add-on can be installed at runtime via moz-extension,
            # but the reliable, user-visible way is to launch Firefox with the
            # add-on installed in the profile's `extensions` folder.
            profile_dir = os.path.join(ext_dir, "profile")
            os.makedirs(profile_dir, exist_ok=True)
            ff_exe = shutil.which("firefox.exe") or shutil.which("firefox")
            if not ff_exe:
                for cand in (r"C:\Program Files\Mozilla Firefox\firefox.exe",
                             r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe"):
                    if os.path.exists(cand):
                        ff_exe = cand
                        break
            if not ff_exe:
                return {"ok": False, "error": "Firefox executable not found", "staged": ext_dir}
            # Firefox needs the add-on as an unpacked (signed or temporarily
            # signed) XPI/OR. `about:debugging` is the supported manual route;
            # launching with -install-extension (Firefox 100+) is not a flag we
            # rely on here, so we start a normal window and report the exact path.
            subprocess.Popen(
                [ff_exe, "-no-remote", f"--profile={profile_dir}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            return {
                "ok": True,
                "method": "firefox_launch",
                "exe": ff_exe,
                "path": ext_dir,
                "profile": profile_dir,
                "message": "Firefox launched. Install the add-on via about:debugging -> Load Temporary Add-on and point it at the extension folder.",
            }

        exe_candidates = {
            "chrome": [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ],
            "edge": [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ],
        }.get(browser, [])

        exe = next((p for p in exe_candidates if os.path.exists(p)), None)
        if not exe:
            return {"ok": False, "error": f"{browser} executable not found", "staged": ext_dir}

        profile_dir = os.path.join(ext_dir, "profile")
        os.makedirs(profile_dir, exist_ok=True)

        subprocess.Popen(
            [exe, f"--load-extension={ext_dir}", f"--user-data-dir={profile_dir}", "--no-first-run"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        return {"ok": True, "method": f"{browser}_load_extension", "exe": exe, "path": ext_dir}
    except Exception as e:
        return {"ok": False, "error": str(e), "staged": ext_dir}
async def upload_large_sheet(file: UploadFile = File(...)):
    raw_bytes = await file.read()
    size_mb = round(len(raw_bytes) / (1024 * 1024), 2)
    text = raw_bytes.decode("utf-8-sig", errors="ignore")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return {"ok": True, "filename": file.filename, "size_mb": size_mb, "row_count": max(0, len(lines) - 1)}


# ---------------- UNIVERSAL INPUT (any file / text -> classified items) ----------------
try:
    from PIL import Image
    import pytesseract
except Exception:
    Image = None
    pytesseract = None

_ISBN_RE = re.compile(r"(?<![0-9A-Za-z])(97[89][- ]?(?:[0-9][- ]?){9}[0-9]|[0-9]{9}[0-9Xx])(?![0-9A-Za-z])")
_URL_RE = re.compile(r"https?://[^\s\"'<>|]+", re.I)
_HEADER_WORDS = {"title", "book title", "book name", "name", "author", "authors", "isbn", "isbn13", "isbn-13",
                 "isbn10", "isbn-10", "link", "url", "sr", "sr no", "s.no", "no", "sno", "sl no", "#"}


def _isbn_valid(v: str) -> bool:
    d = re.sub(r"[^0-9Xx]", "", v).upper()
    if len(d) == 13 and d.isdigit():
        return (10 - sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(d[:12])) % 10) % 10 == int(d[12])
    if len(d) == 10 and d[:9].isdigit():
        t = sum((10 - i) * int(c) for i, c in enumerate(d[:9]))
        t += 10 if d[9] == "X" else (int(d[9]) if d[9].isdigit() else -99)
        return t % 11 == 0
    return False


def _classify_cells(cells: List[str], src: str) -> List[Dict[str, Any]]:
    """One row of cells -> zero or more items {kind, query, title, author, source}."""
    cells = [clean_str(c) for c in cells if clean_str(c)]
    if not cells or all(c.lower() in _HEADER_WORDS for c in cells):
        return []
    joined = " ".join(cells)
    out: List[Dict[str, Any]] = []
    for u in _URL_RE.findall(joined):
        out.append({"kind": "link", "query": u.rstrip(").,;"), "source": src})
    rest = [c for c in cells if not _URL_RE.search(c)]
    isbns, text_cells = [], []
    for c in rest:
        m = _ISBN_RE.fullmatch(c.replace(" ", "")) or _ISBN_RE.fullmatch(c)
        if m and _isbn_valid(m.group(1)):
            isbns.append(re.sub(r"[^0-9Xx]", "", m.group(1)).upper())
        else:
            text_cells.append(c)
    for i in isbns:
        out.append({"kind": "isbn", "query": i, "source": src})
    if text_cells and not isbns:
        title, author = text_cells[0], (text_cells[1] if len(text_cells) > 1 else "")
        if len(text_cells) == 1:
            ln = text_cells[0]
            if " | " in ln:
                title, author = [clean_str(x) for x in ln.split(" | ", 1)]
            elif re.search(r"\s+by\s+", ln, re.I):
                title, author = [clean_str(x) for x in re.split(r"\s+by\s+", ln, maxsplit=1, flags=re.I)]
            elif " - " in ln:
                title, author = [clean_str(x) for x in ln.rsplit(" - ", 1)]
            else:
                # Free text line containing an embedded ISBN (e.g. "Dune 9780441013593")
                m = _ISBN_RE.search(ln)
                if m and _isbn_valid(m.group(1)):
                    out.append({"kind": "isbn", "query": re.sub(r"[^0-9Xx]", "", m.group(1)).upper(), "source": src})
                    return out
        if len(title) >= 2 and title.lower() not in _HEADER_WORDS:
            out.append({"kind": "title", "query": f"{title} {author}".strip(), "title": title, "author": author, "source": src})
    return out



def _ocr_image(img) -> str:
    """OCR with preprocessing (grayscale, upscale small images, autocontrast, sharpen) and several
    Tesseract page-segmentation modes; keeps the result that yields the most valid ISBNs / longest text."""
    from PIL import ImageOps, ImageFilter
    g = ImageOps.grayscale(img.convert("RGB"))
    if g.width < 1800:
        f = 1800 / max(1, g.width)
        g = g.resize((int(g.width * f), int(g.height * f)))
    g = ImageOps.autocontrast(g).filter(ImageFilter.SHARPEN)
    best, best_score = "", -1
    for cfg in ("--psm 6", "--psm 4", "--psm 11"):
        try:
            txt = pytesseract.image_to_string(g, config=cfg)
        except Exception:
            continue
        isbn_hits = sum(1 for m in _ISBN_RE.finditer(txt) if _isbn_valid(m.group(1)))
        score = isbn_hits * 1000 + len(txt.strip())
        if score > best_score:
            best, best_score = txt, score
    return best


def _rows_from_pdf(content: bytes) -> List[List[str]]:
    rows: List[List[str]] = []
    if pdfplumber is not None:
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for pg in pdf.pages:
                    tbls = pg.extract_tables() or []
                    for t in tbls:
                        for r in t:
                            rows.append([clean_str(c) for c in r])
                    if not tbls:
                        for ln in (pg.extract_text() or "").splitlines():
                            rows.append([ln])
        except Exception:
            rows = []
    if not rows and PdfReader is not None:
        try:
            for pg in PdfReader(io.BytesIO(content)).pages:
                for ln in (pg.extract_text() or "").splitlines():
                    rows.append([ln])
        except Exception:
            pass
    if not rows and pytesseract is not None:  # scanned PDF: try OCR on embedded page images via pdfplumber
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for pg in pdf.pages[:30]:
                    txt = _ocr_image(pg.to_image(resolution=250).original)
                    rows += [[ln] for ln in txt.splitlines()]
        except Exception:
            pass
    return rows


def _rows_from_bytes(name: str, content: bytes) -> List[List[str]]:
    n = (name or "").lower()
    if n.endswith(".pdf"):
        return _rows_from_pdf(content)
    if n.endswith((".xlsx", ".xlsm")):
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        rows = []
        for ws in wb.worksheets:
            for r in ws.iter_rows(values_only=True):
                rows.append(["" if v is None else (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)) for v in r])
        return rows
    if n.endswith(".xls"):
        try:
            import pandas as pd
            return [[str(c) for c in r] for r in pd.read_excel(io.BytesIO(content), header=None, dtype=str).fillna("").values.tolist()]
        except Exception:
            return []
    if n.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")):
        if Image is None or pytesseract is None:
            raise HTTPException(status_code=501, detail="Image OCR needs: pip install pytesseract Pillow + Tesseract installed")
        txt = _ocr_image(Image.open(io.BytesIO(content)))
        return [[ln] for ln in txt.splitlines()]
    text = content.decode("utf-8-sig", errors="ignore")
    head = text[:3000]
    if n.endswith(".csv"):
        delim = "," if "," in head else ("\t" if "\t" in head else None)
    elif n.endswith(".tsv") or "\t" in head:
        delim = "\t"
    else:
        delim = None
    if delim:
        import csv as _csv
        return [r for r in _csv.reader(io.StringIO(text), delimiter=delim)]
    return [[ln] for ln in text.splitlines()]


@app.post("/universal/parse")
async def universal_parse(files: List[UploadFile] = File(default=[]), text: str = Form(default=""), source: str = Form(default="")):
    """Any mix of Excel / CSV / PDF / image / pasted text -> classified items (isbn | link | title)."""
    items: List[Dict[str, Any]] = []
    per_file: List[Dict[str, Any]] = []
    for f in files:
        raw = await f.read()
        try:
            rows = _rows_from_bytes(f.filename or "", raw)
        except HTTPException as e:
            per_file.append({"file": f.filename, "items": 0, "error": e.detail})
            continue
        src = clean_str(source) or (f.filename or "")
        before = len(items)
        for r in rows:
            items += _classify_cells(r, src)
        per_file.append({"file": f.filename, "items": len(items) - before})
    if text.strip():
        src = clean_str(source) or "pasted"
        for ln in text.splitlines():
            cells = ln.split("\t") if "\t" in ln else [ln]
            items += _classify_cells(cells, src)
    seen, uniq = set(), []
    for it in items:
        k = (it["kind"], it["query"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(it)
    counts = {k: sum(1 for i in uniq if i["kind"] == k) for k in ("isbn", "link", "title")}
    return {"count": len(uniq), "counts": counts, "files": per_file, "items": uniq}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
