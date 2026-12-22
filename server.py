import os
import re
import io
import json
import time
import random
import threading
import uuid
from datetime import datetime
from typing import List, Optional, Dict, Any
from urllib.parse import quote_plus, urlparse, urljoin, parse_qs, urlencode, urlunparse

from bs4 import BeautifulSoup
from fastapi.responses import FileResponse
from fastapi import Request, FastAPI, UploadFile, File, Form, HTTPException, Header, Query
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
    allow_parallel: bool = False
    us_zip: str = "10001"
    max_pages: int = 1
    headless: bool = False
    browser: str = "edge"
    selected_fields: Optional[List[str]] = None
    concurrency: int = 1
    turbo: bool = False
    http_first: Optional[bool] = None
    user_id: str = "anon"


class VisibilityRequest(BaseModel):
    headless: bool
    job_id: Optional[str] = None
    user_id: Optional[str] = None


class AdminSettings(BaseModel):
    proxy_enabled: Optional[bool] = None
    proxies: Optional[str] = None
    rotate_every: Optional[int] = None
    rotate_on_fail: Optional[bool] = None
    max_parallel: Optional[int] = None
    max_items_per_job: Optional[int] = None


# ---------------- ADMIN TOKEN + ACTIVITY LOG + JOB MANAGER ----------------
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()      # optional: set in .env to protect /admin/* endpoints
ACTIVITY_FILE = "activity_log.jsonl"
_ACT_LOCK = threading.Lock()
JOB_COND = threading.Condition()
ACTIVE_SLOTS: set = set()


def require_admin(x_admin_token: Optional[str]):
    if ADMIN_TOKEN and (x_admin_token or "") != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Admin token galat/missing (.env ADMIN_TOKEN).")


def log_activity(user: str, action: str, detail: str = ""):
    try:
        with _ACT_LOCK:
            with open(ACTIVITY_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "user": user, "action": action, "detail": detail}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _find_job(job_id: Optional[str] = None, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if job_id and job_id in W.JOBS:
        return W.JOBS[job_id]
    cands = [j for j in W.JOBS.values() if (not user_id or j["user"] == user_id)]
    return max(cands, key=lambda j: j["created"]) if cands else None


def _job_summary(j: Dict[str, Any]) -> Dict[str, Any]:
    st = j["state"]
    return {
        "job_id": j["id"], "user": j["user"], "mode": j.get("mode", ""), "marketplace": j.get("marketplace", ""),
        "running": bool(st.get("running")), "queued": bool(st.get("queued")),
        "completed": st.get("completed", 0), "total": st.get("total", 0), "rows": st.get("extracted_rows", 0),
        "status": st.get("status_msg", ""), "captcha_paused": bool(st.get("captcha_paused")),
        "proxy": st.get("proxy", ""), "slot": j.get("slot"),
        "created": j["created"], "finished": j.get("finished"),
    }


def _prune_jobs(keep_finished: int = 15):
    done = sorted([j for j in W.JOBS.values() if j.get("finished")], key=lambda j: j["finished"])
    for j in done[:-keep_finished] if len(done) > keep_finished else []:
        W.JOBS.pop(j["id"], None)


def _job_thread(job_id: str, req: "ExtractRequest"):
    job = W.JOBS[job_id]
    st = job["state"]
    W._tl.job_id = job_id
    W._tl.working_source = f"{req.mode} | {req.browser} | {req.marketplace}"
    W._tl.stop_event = job.setdefault("stop_event", threading.Event())
    W._tl.us_zip = req.us_zip
    W._tl.user = job["user"]
    W._tl.speed = 0.35 if req.turbo else 1.0
    W._tl.http_first = bool(req.http_first) if req.http_first is not None else W.HTTP_FIRST_DEFAULT
    slot = None
    try:
        with JOB_COND:
            while True:
                if st.get("stop_requested"):
                    st.update(running=False, queued=False, status_msg="⏹ Queue me hi stop kiya gaya.")
                    return
                max_par = int(W.load_settings().get("max_parallel") or 1)
                if len(ACTIVE_SLOTS) < max_par:
                    slot = next(i for i in range(max_par + len(ACTIVE_SLOTS) + 1) if i not in ACTIVE_SLOTS)
                    ACTIVE_SLOTS.add(slot)
                    break
                ahead = sum(1 for j in W.JOBS.values() if j["state"].get("queued") and j["created"] < job["created"])
                st.update(status_msg=f"⏳ Queue me hain (aapse pehle {ahead} job, {len(ACTIVE_SLOTS)} chal rahe hain)...")
                JOB_COND.wait(2)
        W._tl.slot = slot
        job["slot"] = slot
        job["started"] = time.time()
        st.update(queued=False)
        log_activity(job["user"], "job_start", f"{req.mode} {req.marketplace} items={len(req.items)} slot={slot}")
        run_extraction_worker(req.mode, req.items, req.marketplace, req.max_pages, req.headless, req.browser, req.selected_fields)
    except Exception as e:
        st.update(last_error=str(e), status_msg=f"Error: {e}")
    finally:
        with JOB_COND:
            if slot is not None:
                ACTIVE_SLOTS.discard(slot)
            JOB_COND.notify_all()
        st.update(running=False, queued=False)
        job["finished"] = time.time()
        log_activity(job["user"], "job_end", f"rows={st.get('extracted_rows', 0)} done={st.get('completed', 0)}/{st.get('total', 0)}")
        _prune_jobs()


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
    if any(j["state"].get("running") for j in W.JOBS.values()):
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


@app.post("/browser/visibility")
def set_browser_visibility(req: VisibilityRequest):
    j = _find_job(req.job_id, req.user_id)
    st = j["state"] if j else W._DEFAULT_STATE
    with PROGRESS_LOCK:
        st["headless"] = bool(req.headless)
        st["visibility_toggle_requested"] = True
    return {"ok": True, "headless": bool(req.headless)}


@app.post("/extract/resume-captcha")
def resume_after_captcha(job_id: Optional[str] = None, user_id: Optional[str] = None):
    j = _find_job(job_id, user_id)
    st = j["state"] if j else W._DEFAULT_STATE
    with PROGRESS_LOCK:
        for target in {id(st): st, id(W._DEFAULT_STATE): W._DEFAULT_STATE}.values():   # default = Top-1-100 worker thread
            target["captcha_confirmed_resume"] = True
            target["captcha_paused"] = False
            target["status_msg"] = "✅ OK clicked — resuming working..."
    return {"ok": True, "resumed": True}


@app.post("/extract/start")
def start_extraction(req: ExtractRequest):
    if req.marketplace not in ("amazon.in", "amazon.com"):
        raise HTTPException(status_code=400, detail="Marketplace must be amazon.in or amazon.com")
    user = re.sub(r"[^A-Za-z0-9_-]", "", req.user_id or "") or "anon"
    with JOB_COND:
        for j in ([] if req.allow_parallel else W.JOBS.values()):
            if j["user"] == user and not j.get("finished") and not j["state"].get("stop_requested"):
                raise HTTPException(status_code=409, detail=f"'{user}' ka ek job already chal raha/queue me hai. Pehle usse khatam ya stop karein.")
    job_id = uuid.uuid4().hex[:8]
    st = W._new_state()
    st.update(running=True, queued=True, total=len(req.items), status_msg="⏳ Job queue me add hua...", headless=bool(req.headless))
    W.JOBS[job_id] = {"id": job_id, "user": user, "state": st, "created": time.time(), "mode": req.mode, "marketplace": req.marketplace}
    threading.Thread(target=_job_thread, args=(job_id, req), daemon=True).start()
    log_activity(user, "job_queued", f"{req.mode} {req.marketplace} items={len(req.items)}")
    return {"started": True, "job_id": job_id, "marketplace": req.marketplace, "total": len(req.items)}


@app.get("/extract/progress")
def get_progress(job_id: Optional[str] = None, user_id: Optional[str] = None):
    j = _find_job(job_id, user_id)
    with PROGRESS_LOCK:
        if not j:
            return dict(W._DEFAULT_STATE)
        return {**j["state"], "job_id": j["id"]}


def _set_paused(job_id, user_id, value):
    j = _find_job(job_id, user_id)
    if not j or j.get("finished"):
        return {"ok": False, "detail": "Koi active job nahi."}
    j["state"].update(paused=value, status_msg="⏸ Paused" if value else "▶ Resume ho gaya")
    return {"ok": True}


@app.post("/extract/pause")
def pause_job(job_id: Optional[str] = None, user_id: Optional[str] = None):
    return _set_paused(job_id, user_id, True)


@app.post("/extract/resume")
def resume_job(job_id: Optional[str] = None, user_id: Optional[str] = None):
    return _set_paused(job_id, user_id, False)


@app.post("/shutdown")
def shutdown_server(request: Request):
    origin = urlparse(request.headers.get("origin") or "").hostname
    local = ("127.0.0.1", "localhost", "::1")
    if not request.client or request.client.host not in local or (request.headers.get("origin") and origin not in local):
        raise HTTPException(status_code=403, detail="Server sirf isi laptop se band ho sakta hai.")
    for j in list(W.JOBS.values()):
        if not j.get("finished"):
            j["state"]["stop_requested"] = True
            j.setdefault("stop_event", threading.Event()).set()

    def _exit():
        end = time.time() + 15
        while time.time() < end and any(not j.get("finished") for j in list(W.JOBS.values())):
            time.sleep(0.5)
        os._exit(0)

    threading.Timer(1.0, _exit).start()
    return {"ok": True}


@app.post("/extract/stop")
def stop_my_job(job_id: Optional[str] = None, user_id: Optional[str] = None):
    j = _find_job(job_id, user_id)
    if not j or j.get("finished"):
        return {"ok": False, "detail": "Koi active job nahi."}
    j["state"]["stop_requested"] = True
    j.setdefault("stop_event", threading.Event()).set()
    log_activity(j["user"], "job_stop_by_user", j["id"])
    with JOB_COND:
        JOB_COND.notify_all()
    return {"ok": True}


@app.get("/checkpoint")
def get_checkpoint(user: str = ""):
    path = W.checkpoint_path(user)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return {"rows": json.load(f)}
    return {"rows": []}


@app.delete("/checkpoint")
def clear_checkpoint(user: str = ""):
    path = W.checkpoint_path(user)
    if os.path.exists(path):
        os.remove(path)
    return {"cleared": True}


# ---------------- ADMIN API ----------------
def _mask_proxy(line: str) -> str:
    return re.sub(r"(://[^:/@]+:)[^@]+(@)", r"\1***\2", line) if "@" in line else (
        re.sub(r"^([^:]+:\d+:[^:]+):.+$", r"\1:***", line))


@app.get("/admin/settings")
def admin_get_settings(x_admin_token: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    cfg = W.load_settings()
    return {**cfg, "proxies": "\n".join(_mask_proxy(x) for x in cfg["proxies"]), "proxy_count": len(cfg["proxies"]),
            "token_required": bool(ADMIN_TOKEN), "active_slots": sorted(ACTIVE_SLOTS)}


@app.post("/admin/settings")
def admin_set_settings(body: AdminSettings, x_admin_token: Optional[str] = Header(None), x_user: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    cur = W.load_settings()
    data = body.dict(exclude_none=True)
    if "proxies" in data:
        masked_to_orig = {_mask_proxy(x): x for x in cur["proxies"]}
        lines = [ln.strip() for ln in data["proxies"].splitlines()]
        data["proxies"] = [masked_to_orig.get(ln, ln) for ln in lines if ln]
    cfg = W.save_settings(data)
    with JOB_COND:
        JOB_COND.notify_all()
    log_activity(x_user or "admin", "settings_changed", f"proxy={cfg['proxy_enabled']} n={len(cfg['proxies'])} parallel={cfg['max_parallel']} rotate={cfg['rotate_every']}")
    return {"ok": True, "proxy_count": len(cfg["proxies"])}


@app.post("/admin/proxy/test")
def admin_test_proxies(x_admin_token: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    import concurrent.futures as cf
    cfg = W.load_settings()
    pool = [(raw, W.parse_proxy(raw)) for raw in cfg["proxies"]]

    def _t(item):
        raw, px = item
        lab = _mask_proxy(raw)
        if not px:
            return {"proxy": lab, "ok": False, "detail": "format galat"}
        t0 = time.time()
        try:
            r = W.httpx.get("https://api.ipify.org", proxy=W.proxy_url(px), timeout=12) if W.httpx else None
            if r is not None and r.status_code == 200:
                return {"proxy": lab, "ok": True, "ip": r.text.strip(), "ms": int((time.time() - t0) * 1000)}
            W.mark_proxy_bad(px)
            return {"proxy": lab, "ok": False, "detail": f"HTTP {getattr(r, 'status_code', '?')}"}
        except Exception as e:
            W.mark_proxy_bad(px)
            return {"proxy": lab, "ok": False, "detail": str(e)[:120]}

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        return {"results": list(ex.map(_t, pool))}


@app.get("/admin/jobs")
def admin_jobs(x_admin_token: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    jobs = sorted((_job_summary(j) for j in W.JOBS.values()), key=lambda x: x["created"], reverse=True)
    return {"jobs": jobs, "active_slots": sorted(ACTIVE_SLOTS), "max_parallel": W.load_settings()["max_parallel"]}


@app.post("/admin/jobs/{job_id}/stop")
def admin_stop_job(job_id: str, x_admin_token: Optional[str] = Header(None), x_user: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    j = W.JOBS.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="Job nahi mila")
    j["state"]["stop_requested"] = True
    j.setdefault("stop_event", threading.Event()).set()
    with JOB_COND:
        JOB_COND.notify_all()
    log_activity(x_user or "admin", "job_stop_by_admin", f"{job_id} ({j['user']})")
    return {"ok": True}


@app.post("/admin/jobs/stop-all")
def admin_stop_all(x_admin_token: Optional[str] = Header(None), x_user: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    n = 0
    for j in W.JOBS.values():
        if not j.get("finished"):
            j["state"]["stop_requested"] = True
            j.setdefault("stop_event", threading.Event()).set()
            n += 1
    with JOB_COND:
        JOB_COND.notify_all()
    log_activity(x_user or "admin", "stop_all_jobs", str(n))
    return {"ok": True, "stopped": n}


@app.get("/admin/activity")
def admin_activity(limit: int = 200, x_admin_token: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    rows: List[Dict[str, Any]] = []
    if os.path.exists(ACTIVITY_FILE):
        with open(ACTIVITY_FILE, "r", encoding="utf-8") as f:
            for ln in f.readlines()[-max(1, min(2000, limit)):]:
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    pass
    return {"rows": rows[::-1]}


@app.delete("/admin/activity")
def admin_clear_activity(x_admin_token: Optional[str] = Header(None)):
    require_admin(x_admin_token)
    if os.path.exists(ACTIVITY_FILE):
        os.remove(ACTIVITY_FILE)
    return {"ok": True}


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
    us_zip: str = "10001"


def scrape_bestseller_books_for_site(page, marketplace: str, limit: int = 100) -> List[Dict[str, Any]]:
    base_domain = f"https://www.{marketplace}"
    bestseller_urls = [
        f"{base_domain}/gp/bestsellers/books",
        f"{base_domain}/gp/bestsellers/books/ref=zg_bs_pg_1?ie=UTF8&pg=1",
        f"{base_domain}/gp/bestsellers/books/ref=zg_bs_pg_2?ie=UTF8&pg=2",
    ]
    book_urls: List[str] = []
    if marketplace == "amazon.com" and safe_goto_url(page, base_domain):
        W.ensure_us_location(page, marketplace)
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
        if parsed and not is_english(parsed):
            continue
        cls = classify_binding_priority(parsed.get("binding", "")) if parsed else "skip"
        found = parsed if cls == "priority" else None
        cands = [] if found else discover_binding_candidates(html_now, base_domain)
        for want in ("priority", "kindle"):   # pehle Paperback/Hardcover, warna Kindle
            if found:
                break
            if cls == want:
                found = parsed
                break
            for txt, alt in cands:
                if classify_binding_priority(txt) != want or not safe_goto_url(page, alt.split("?")[0]):
                    continue
                p2 = parse_product_page_dom(page.content(), alt.split("?")[0], marketplace, f"Top-{limit}")
                if p2 and is_english(p2) and classify_binding_priority(p2.get("binding", "")) == want:
                    found = p2
                    break
        if found:
            if not found.get("sales_rank"):
                found["sales_rank"] = str(idx)
            collected.append(found)
    return collected


def run_top100_worker(browser_name: str = "edge", headless: bool = False, limit: int = 100, us_zip: str = "10001"):
    W._tl.us_zip = us_zip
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
        args=(req.browser, req.headless, max(1, min(100, req.limit)), req.us_zip),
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


@app.post("/files/large-upload")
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
