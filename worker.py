"""worker.py - scraping logic (ISBN / Link / Title+Author / Top Search) + shared progress state.
Moved out of server.py unchanged; the only addition is the optional HTTP-first path."""
import os
import re
import io
import json
import time
import random
import threading
from datetime import datetime
from typing import List, Optional, Dict, Any
from urllib.parse import quote_plus, urlparse, urljoin, parse_qs, urlencode, urlunparse

from bs4 import BeautifulSoup
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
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


CHECKPOINT_FILE = "progress_checkpoint.json"
PROFILE_BASE_DIR = os.path.abspath("bot_profile_v33")

# Folders inside a Chromium profile that are pure cache (safe to delete). Cookies / Local Storage /
# Login Data are NOT touched, so sessions and CAPTCHA clearance survive.
_CACHE_DIR_NAMES = {
    "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache", "DawnCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "Service Worker", "CacheStorage", "ScriptCache", "component_crx_cache", "extensions_crx_cache",
    "Crashpad", "BrowserMetrics", "optimization_guide_model_store", "OptimizationHints", "Safe Browsing",
    "GraphiteDawnCache", "Media Cache", "blob_storage", "File System",
}


def _dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def profile_dirs() -> List[str]:
    parent = os.path.dirname(PROFILE_BASE_DIR) or "."
    prefix = os.path.basename(PROFILE_BASE_DIR)
    try:
        return [os.path.join(parent, d) for d in os.listdir(parent)
                if d.startswith(prefix) and os.path.isdir(os.path.join(parent, d))]
    except OSError:
        return []


def clean_profile_cache() -> Dict[str, Any]:
    """Delete cache-only folders from every bot profile.

    IMPORTANT: Cookies, Local Storage, Login Data aur session files ko chuya nahi jata —
    CAPTCHA-clearance / login state reuse ho sake. Sirf pure-cache folders hataayi jaati hain,
    jo browser abhi khula ho to locked rahenge aur skip ho jaayengein."""
    import shutil
    freed = 0
    removed = 0
    for prof in profile_dirs():
        for root, dirs, _files in os.walk(prof):
            for d in list(dirs):
                if d in _CACHE_DIR_NAMES:
                    full = os.path.join(root, d)
                    sz = _dir_size(full)
                    try:
                        shutil.rmtree(full)
                        freed += sz
                        removed += 1
                    except Exception:
                        pass
                    dirs.remove(d)
    return {"freed_mb": round(freed / 1048576, 1), "folders_removed": removed}


def disk_report() -> Dict[str, Any]:
    prof = sum(_dir_size(d) for d in profile_dirs())
    return {"profiles_mb": round(prof / 1048576, 1), "profile_dirs": [os.path.basename(d) for d in profile_dirs()]}

PRIORITY_BINDINGS = ("hardcover", "paperback", "board book")
FALLBACK_KINDLE_BINDINGS = ("kindle edition", "kindle")

BLOCKED_KEYWORDS = {
    "large print",
    "audiobook",
    "audio cd",
    "mp3 cd",
    "cd-rom",
    "spiral-bound",
}

BOX_SET_PATTERNS = [
    r"\bbox\s*set\b",
    r"\bboxed\s*set\b",
    r"\bset\s+of\s+\d+\s+books?\b",
    r"\b\d+\s*books?\s+set\b",
    r"\bcomplete\s+collection\b",
    r"\bbook\s+collection\b",
    r"\bomnibus\b",
]

PROGRESS_STATE: Dict[str, Any] = {
    "running": False,
    "section": "",
    "total": 0,
    "completed": 0,
    "extracted_rows": 0,
    "current_item": "Idle",
    "status_msg": "Idle — Ready to start",
    "captcha_paused": False,
    "captcha_confirmed_resume": False,
    "last_error": "",
    "headless": False,
    "visibility_toggle_requested": False,
    "rows": [],
    "failed_items": [],
}
PROGRESS_LOCK = threading.Lock()

# Fast mode: 1.0 = original pacing (default). Lower value shortens non-critical waits only.
# Rahte hain human-like waits (3-6s item-beech, har 5 item pe 7-12s break) taaki Amazon
# ke bot-detection triggers kam hon aur CAPTCHA aane ki frequency gire.
SPEED_FACTOR = 1.0


def spd(x: float) -> float:
    return x * SPEED_FACTOR


# ---------------- OPTIONAL .env CONFIG + HTTP-FIRST PATH ----------------
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

try:
    import httpx
except Exception:
    httpx = None


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# HTTP_FIRST=1 in .env makes HTTP-first the default; the UI checkbox / request flag overrides it per run.
HTTP_FIRST_DEFAULT = _env_bool("HTTP_FIRST", False)
HTTP_FIRST = HTTP_FIRST_DEFAULT
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))
# ---------------- USER AGENT ROTATION ----------------
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36 Edg/122.0",
]


def random_user_agent() -> str:
    """Ek random browser User-Agent return karta hai har call par."""
    return random.choice(USER_AGENTS)


def _http_headers() -> Dict[str, str]:
    """HTTP request headers with rotated User-Agent."""
    return {
        "User-Agent": os.getenv("HTTP_USER_AGENT") or random_user_agent(),
        "Accept-Language": "en-US,en;q=0.9",
    }


HTTP_STATS = {"hit": 0, "fallback": 0}


# ---------------- PROXY ROTATION ----------------
# Proxy strings look like:  host:port   or   user:pass@host:port   or   http://user:pass@host:port
_PROXY_LIST: List[str] = []
_PROXY_ROTATE = False
_PROXY_INDEX = 0
_PROXY_INDEX_LOCK = threading.Lock()
_CURRENT_PROXY: Optional[str] = None


def parse_proxy(proxy_str: str) -> Optional[Dict[str, Any]]:
    """Parse 'user:pass@host:port' or 'host:port' (optionally with scheme://) into a proxy dict
    usable by Playwright (server/username/password) and httpx (server URL).
    Returns None for empty/None input."""
    if not proxy_str:
        return None
    s = proxy_str.strip()
    if not s:
        return None

    has_scheme = "://" in s
    if not has_scheme:
        s = "http://" + s
    parsed = urlparse(s)

    out: Dict[str, Any] = {"server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port or 80}"}
    if parsed.username:
        out["username"] = parsed.username
    if parsed.password:
        out["password"] = parsed.password

    # When no scheme was given, credentials may be in 'user:pass@host:port' form — parse them manually.
    if not has_scheme and "@" in proxy_str.strip():
        auth_part = proxy_str.strip().split("@", 1)[0]
        if ":" in auth_part:
            user, pwd = auth_part.split(":", 1)
            out["username"] = user
            out["password"] = pwd
    return out


def proxy_server_url(proxy_str: Optional[str]) -> Optional[str]:
    """Return just the 'scheme://host:port' URL for httpx, or None."""
    p = parse_proxy(proxy_str) if proxy_str else None
    return p["server"] if p else None


def _next_proxy() -> Optional[str]:
    """Round-robin the next proxy from _PROXY_LIST, or None if list empty."""
    global _PROXY_INDEX
    with _PROXY_INDEX_LOCK:
        if not _PROXY_LIST:
            return None
        p = _PROXY_LIST[_PROXY_INDEX % len(_PROXY_LIST)]
        _PROXY_INDEX += 1
        return p


def http_fetch_html(url: str, proxy: Optional[str] = None) -> Optional[str]:
    """Plain HTTP GET. Returns HTML only for a clean 200 page; returns None for ANY block/redirect/captcha
    so the caller falls back to the normal browser flow (which has the CAPTCHA pause/resume)."""
    if httpx is None:
        return None
    try:
        with httpx.Client(headers=_http_headers(), timeout=HTTP_TIMEOUT, follow_redirects=True,
                          proxy=proxy_server_url(proxy)) as c:
            r = c.get(url)
        if r.status_code != 200:
            return None
        low = r.text.lower()
        if ("enter the characters you see below" in low or "i am human" in low or "validatecaptcha" in low
                or "robot check" in low or "sorry! something went wrong" in low):
            return None
        return r.text
    except Exception:
        return None


def _http_row_ok(row) -> bool:
    """A 200 page can still be a degraded/partial page. Accept only rows with real book data;
    otherwise the caller falls back to the browser."""
    if not row or not clean_str(row.get("title", "")):
        return False
    return bool(row.get("isbn13") or row.get("publisher") or row.get("pub_date") or row.get("pages"))


def http_extract_bindings(url: str, base_domain: str, marketplace: str, src: str, selected_fields, proxy: Optional[str] = None):
    """HTTP twin of extract_all_visible_bindings_from_current_page for the COMMON case only:
    product page with Hardcover/Paperback/Board Book (+ other priority bindings via swatches).
    Returns a list of rows, or None whenever anything is unusual (blocked page, Kindle-only, box set,
    missing data) so the caller runs the normal browser flow instead."""
    html = http_fetch_html(url, proxy=proxy)
    if not html:
        return None
    start_url = url.split("?")[0]
    try:
        first = parse_product_page_dom(html, start_url, marketplace, src)
    except Exception:
        return None
    if not _http_row_ok(first) or is_box_set_product(first.get("title", ""), html):
        return None
    cls = classify_binding_priority(first.get("binding", ""))
    if cls == "kindle":
        return None
    rows = [apply_selected_fields_to_row(first, selected_fields)] if cls == "priority" else []
    seen = {start_url}
    prio_urls = []
    for sw in BeautifulSoup(html, "lxml").select("#tmmSwatches .swatchElement, #tmmSwatches li"):
        txt = clean_str(sw.get_text(" ", strip=True))
        if not txt or "see all formats" in txt.lower() or "editions" in txt.lower():
            continue
        if classify_binding_priority(txt) != "priority":
            continue
        a = sw.find("a", href=True)
        if a and ("/dp/" in a["href"] or "/gp/product/" in a["href"]):
            full = urljoin(base_domain, a["href"]).split("?")[0]
            if full not in seen and full not in prio_urls:
                prio_urls.append(full)
    for u in prio_urls:
        time.sleep(spd(random.uniform(0.4, 0.9)))
        h2 = http_fetch_html(u)
        if not h2:
            return None
        try:
            parsed = parse_product_page_dom(h2, u, marketplace, src)
        except Exception:
            return None
        if not _http_row_ok(parsed):
            return None
        rows.append(apply_selected_fields_to_row(parsed, selected_fields))
    return rows or None


def http_search_top_urls(search_url: str, base_domain: str, n: int = 2, proxy: Optional[str] = None) -> List[str]:
    """First n search-result cards in DOM order (same cards the browser flow clicks). [] => use browser."""
    html = http_fetch_html(search_url, proxy=proxy)
    if not html:
        return []
    out: List[str] = []
    for card in BeautifulSoup(html, "lxml").select("div[data-component-type='s-search-result'][data-asin]"):
        a = card.select_one("h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], a.a-link-normal[href*='/dp/']")
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", (a.get("href", "") if a else ""))
        asin = m.group(1) if m else (card.get("data-asin", "") or "").strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", asin):
            u = f"{base_domain}/dp/{asin}"
            if u not in out:
                out.append(u)
        if len(out) >= n:
            break
    return out


def http_try_isbn(target_isbn: str, base_domain: str, marketplace: str, src: str, selected_fields, proxy: Optional[str] = None):
    """HTTP-first ISBN lookup: /dp/<isbn10>. Accepts only a Hardcover/Paperback/Board Book page whose ISBN matches
    (so the binding-priority rules stay identical). Anything else -> None -> normal browser flow."""
    i10 = target_isbn if len(target_isbn) == 10 else isbn13_to_10(target_isbn)
    if not i10:
        return None
    url = f"{base_domain}/dp/{i10}"
    html = http_fetch_html(url, proxy=proxy)
    if not html:
        return None
    try:
        parsed = parse_product_page_dom(html, url, marketplace, src)
    except Exception:
        return None
    if not _http_row_ok(parsed) or classify_binding_priority(parsed.get("binding", "")) != "priority":
        return None
    if not isbns_match(target_isbn, parsed.get("isbn10", ""), parsed.get("isbn13", ""), parsed.get("isbn10", "")):
        return None
    return apply_selected_fields_to_row(parsed, selected_fields)


def update_progress(**kwargs):
    with PROGRESS_LOCK:
        PROGRESS_STATE.update(kwargs)


def clean_str(val: Optional[str]) -> str:
    if not val:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def clean_isbn(val: Optional[str]) -> str:
    if not val:
        return ""
    return re.sub(r"[^0-9Xx]", "", str(val)).upper()


def isbn13_to_10(isbn13: str) -> str:
    s = re.sub(r"[^0-9]", "", isbn13)
    if len(s) != 13 or not s.startswith("978"):
        return ""
    core = s[3:12]
    total = sum((10 - i) * int(ch) for i, ch in enumerate(core))
    rem = (11 - (total % 11)) % 11
    check = "X" if rem == 10 else str(rem)
    return core + check


def isbn10_to_13(isbn10: str) -> str:
    s = clean_isbn(isbn10)
    if len(s) != 10:
        return ""
    core = "978" + s[:9]
    total = sum((1 if i % 2 == 0 else 3) * int(ch) for i, ch in enumerate(core))
    check = (10 - (total % 10)) % 10
    return core + str(check)


def isbns_match(target_isbn: str, page_isbn10: str, page_isbn13: str, page_asin: str) -> bool:
    t = clean_isbn(target_isbn)
    if not t:
        return False
    candidates = {
        clean_isbn(page_isbn10),
        clean_isbn(page_isbn13),
        clean_isbn(page_asin),
    }
    if len(t) == 13:
        c10 = isbn13_to_10(t)
        if c10:
            candidates.add(c10)
    elif len(t) == 10:
        c13 = isbn10_to_13(t)
        if c13:
            candidates.add(c13)
    candidates.discard("")
    return t in candidates


def make_not_found_row(target_isbn: str, marketplace: str, source_tag: str = "", search_url: str = "") -> Dict[str, Any]:
    t = clean_isbn(target_isbn)
    isbn13 = t if len(t) == 13 else (isbn10_to_13(t) if len(t) == 10 else "")
    isbn10 = t if len(t) == 10 else (isbn13_to_10(t) if len(t) == 13 else t)
    currency = "INR" if marketplace == "amazon.in" else "USD"
    return {
        "isbn13": isbn13,
        "isbn10": isbn10,
        "title": "Not Found",
        "author": "Not Found",
        "publisher": "",
        "pub_date": "",
        "binding": "Not Found",
        "language": "",
        "sales_rank": "",
        "currency": currency,
        "price": "",
        "pages": "",
        "weight": "",
        "marketplace": marketplace,
        "url": search_url,
        "source": clean_str(source_tag),
        "asin": "",
        "collection_url": "",
        "collection_count": "",
        "mrp": "",
    }


def normalize_sales_rank(raw: Optional[str]) -> str:
    if not raw:
        return ""
    m = re.search(r"#\s*([0-9][0-9,]*)", str(raw))
    if not m:
        m = re.search(r"\b([0-9][0-9,]*)\b", str(raw))
    if not m:
        return ""
    return re.sub(r"[^0-9]", "", m.group(1))


def normalize_weight(raw: Optional[str]) -> str:
    if not raw:
        return ""
    s = re.sub(r"[\u200e\u200f]", "", clean_str(raw))

    m_comp = re.search(
        r"([0-9]+(?:[.,][0-9]+)?)\s*kg\s*(?:and\s*)?([0-9]+(?:[.,][0-9]+)?)\s*g\b",
        s,
        re.I,
    )
    if m_comp:
        kg_val = float(m_comp.group(1).replace(",", ""))
        g_val = float(m_comp.group(2).replace(",", ""))
        total_g = kg_val * 1000.0 + g_val
        return f"{total_g / 1000.0:.3f}"

    m = re.search(
        r"([0-9]+(?:[.,][0-9]+)?)\s*(kg|kgs|kilograms?|g|gm|gms|grams?|lbs?|pounds?|oz|ounces?)",
        s,
        re.I,
    )
    if m:
        val = float(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        if unit.startswith("kg"):
            grams = val * 1000.0
        elif unit in {"g", "gm", "gms"} or unit.startswith("gram"):
            grams = val
        elif unit.startswith("lb") or unit.startswith("pound"):
            grams = val * 453.59237
        else:
            grams = val * 28.349523125
        return f"{grams / 1000.0:.3f}"

    m_num = re.search(r"\b([0-9]+(?:\.[0-9]+)?)\b", s)
    if m_num:
        val = float(m_num.group(1))
        return f"{val:.3f}" if "." in m_num.group(1) else f"{val / 1000.0:.3f}"
    return ""


def normalize_date_ddmmyyyy(raw: Optional[str]) -> str:
    if not raw:
        return ""
    s = re.sub(r"[\(\)]", "", clean_str(raw)).strip()

    m_dmy = re.match(r"^(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{4})$", s)
    if m_dmy:
        d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if 1 <= d <= 31 and 1 <= m <= 12:
            return f"{d:02d}-{m:02d}-{y:04d}"

    m_ymd = re.match(r"^(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})$", s)
    if m_ymd:
        y, m, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        if 1 <= d <= 31 and 1 <= m <= 12:
            return f"{d:02d}-{m:02d}-{y:04d}"

    for fmt in [
        "%d %B %Y", "%d %b %Y",
        "%B %d, %Y", "%b %d, %Y",
        "%B %d %Y", "%b %d %Y",
        "%d-%b-%Y", "%d-%B-%Y",
        "%Y/%m/%d", "%m/%d/%Y",
    ]:
        try:
            return datetime.strptime(s, fmt).strftime("%d-%m-%Y")
        except ValueError:
            pass

    for fmt in ["%B %Y", "%b %Y"]:
        try:
            dt = datetime.strptime(s, fmt)
            return f"01-{dt.month:02d}-{dt.year:04d}"
        except ValueError:
            pass

    return s


def parse_price_and_currency(raw_price: Optional[str], marketplace: str) -> Dict[str, str]:
    default_currency = "INR" if marketplace == "amazon.in" else "USD"
    if not raw_price:
        return {"currency": default_currency, "price": ""}
    txt = clean_str(raw_price)
    currency = default_currency
    if "₹" in txt or "INR" in txt.upper():
        currency = "INR"
    elif "$" in txt or "USD" in txt.upper():
        currency = "USD"
    elif "£" in txt or "GBP" in txt.upper():
        currency = "GBP"
    elif "€" in txt or "EUR" in txt.upper():
        currency = "EUR"

    m = re.search(r"([0-9][0-9,]*\.?[0-9]*)", txt)
    price_num = m.group(1).replace(",", "") if m else ""
    return {"currency": currency, "price": price_num}


def strip_amount_from_binding(binding_raw: str) -> str:
    if not binding_raw:
        return ""
    s = clean_str(binding_raw)
    s = re.sub(r"(?:₹|\$|£|€|INR|USD|GBP|EUR)\s*[0-9][0-9,]*\.?[0-9]*.*$", "", s, flags=re.I)
    s = re.sub(r"\s+(?:or\s+)?(?:₹|\$|£|€|INR|USD|GBP|EUR)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+[0-9][0-9,]*\.[0-9]{1,2}\s*$", "", s)
    s = re.sub(r"\s*[\—\–\-|:]+\s*$", "", s)
    return clean_str(s)


def is_large_print_or_blocked(text: str) -> bool:
    low = clean_str(text).lower()
    return any(bad in low for bad in BLOCKED_KEYWORDS)


def classify_binding_priority(binding_text: str) -> str:
    low = strip_amount_from_binding(binding_text).lower()
    if not low or is_large_print_or_blocked(low):
        return "skip"
    if any(p in low for p in PRIORITY_BINDINGS):
        return "priority"
    if any(k in low for k in FALLBACK_KINDLE_BINDINGS):
        return "kindle"
    return "skip"


def is_box_set_product(title: str, html: str = "") -> bool:
    t_low = clean_str(title).lower()
    if any(re.search(pat, t_low, re.I) for pat in BOX_SET_PATTERNS):
        return True
    if html:
        s = BeautifulSoup(html, "lxml")
        for sec in s.select("#booksInThisSeries_feature_div, #collections_feature_div, #bundleV2_feature_div, #sims-consolidated-3_feature_div"):
            sec_txt = clean_str(sec.get_text(" ", strip=True)).lower()
            if "books in this" in sec_txt or "included in this" in sec_txt or "box set" in sec_txt:
                return True
    return False


def extract_box_set_individual_book_urls(html: str, base_domain: str, current_url: str) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    cur_clean = current_url.split("?")[0]
    found: List[str] = []

    selectors = [
        "#booksInThisSeries_feature_div a[href*='/dp/']",
        "#collections_feature_div a[href*='/dp/']",
        "#bundleV2_feature_div a[href*='/dp/']",
        "[id*='series'] a[href*='/dp/']",
        "[id*='box'] a[href*='/dp/']",
        ".a-carousel a[href*='/dp/']",
    ]
    for sel in selectors:
        for a in soup.select(sel):
            href = a.get("href", "")
            if any(skip in href for skip in ["#customerReviews", "#productDetails", "offer-listing", "/ap/"]):
                continue
            m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href)
            if m:
                full = f"{base_domain}/dp/{m.group(1)}"
                if full != cur_clean and full not in found:
                    found.append(full)
    return found


def detect_binding_label(binding_raw: str, title: str = "") -> str:
    if is_large_print_or_blocked(binding_raw) or is_large_print_or_blocked(title):
        return ""
    b = strip_amount_from_binding(binding_raw)
    if not b:
        return "Paperback"
    return b


def apply_selected_fields_to_row(row: Dict[str, Any], selected_fields: Optional[List[str]]) -> Dict[str, Any]:
    if not selected_fields or "*" in selected_fields:
        return row
    allowed = set(selected_fields)
    always_keep = {"isbn13", "isbn10", "marketplace", "source", "url"}
    out: Dict[str, Any] = {}
    for k, v in row.items():
        out[k] = v if (k in always_keep or k in allowed) else ""
    return out


def _launch_browser_session_raw(p, browser_name: str = "edge", profile_suffix: str = "main", headless: bool = False):
    b_name = (browser_name or "edge").lower()

    # Proxy for this context (round-robin when rotation is on, else a single proxy).
    # The worker sets _CURRENT_PROXY before each launch; here we just consume it.
    proxy_conf = None
    if _PROXY_ROTATE or _CURRENT_PROXY:
        proxy_conf = parse_proxy(_CURRENT_PROXY) if _CURRENT_PROXY else None
    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        # keep the persistent profile small (cookies/sessions are kept, disk cache is not)
        "--disk-cache-size=1",
        "--media-cache-size=1",
        "--disable-gpu-shader-disk-cache",
        "--disable-background-networking",
    ]
    if not headless:
        args.append("--start-maximized")

    # ---- Persistent profile support -----------------------------------------
    # Edge/Chromium ke saath persistent user-data-dir chalta tha; Firefox ko abhi
    # fresh context milta tha (har run session/cookies/CAPTCHA-clearance khatam).
    # Firefox ko bhi persistent profile dete hain taaki login/CAPTCHA-solved state
    # reuse ho sake aur kam CAPTCHA trigger ho.
    FIREFOX_PROFILE_BASE = os.path.abspath("bot_profile_v33_firefox")

    if b_name == "firefox":
        ff_dir = f"{FIREFOX_PROFILE_BASE}_{profile_suffix}"
        os.makedirs(ff_dir, exist_ok=True)
        ff_kwargs = dict(
            user_data_dir=ff_dir,
            headless=headless,
            proxy=proxy_conf,
            viewport={"width": 1366, "height": 840},
        )
        browser = p.firefox.launch_persistent_context(**ff_kwargs)
        pg = browser.pages[0] if browser.pages else browser.new_page()
        try:
            pg.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        except Exception:
            pass
        return browser, pg, True

    if b_name == "chromium":
        user_dir = f"{PROFILE_BASE_DIR}_chromium_{profile_suffix}"
        os.makedirs(user_dir, exist_ok=True)
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=user_dir,
            headless=headless,
            proxy=proxy_conf,
            args=args,
            viewport={"width": 1366, "height": 840},
        )
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            pg.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        except Exception:
            pass
        return ctx, pg, True

    user_dir = f"{PROFILE_BASE_DIR}_edge_{profile_suffix}"
    os.makedirs(user_dir, exist_ok=True)
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    executable_path = next((pth for pth in edge_paths if os.path.exists(pth)), None)
    try:
        kwargs = dict(
            user_data_dir=user_dir,
            channel="msedge",
            headless=headless,
            proxy=proxy_conf,
            args=args,
            viewport={"width": 1366, "height": 840},
        )
        if executable_path:
            kwargs["executable_path"] = executable_path
        ctx = p.chromium.launch_persistent_context(**kwargs)
    except Exception:
        fallback_kwargs = dict(
            user_data_dir=user_dir,
            headless=headless,
            proxy=proxy_conf,
            args=args,
            viewport={"width": 1366, "height": 840},
        )
        if executable_path:
            fallback_kwargs["executable_path"] = executable_path
        ctx = p.chromium.launch_persistent_context(**fallback_kwargs)
    pg = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        pg.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    except Exception:
        pass
    return ctx, pg, True


def launch_browser_session(p, browser_name: str = "edge", profile_suffix: str = "main", headless: bool = False):
    """Original launcher + (Turbo only) block images/fonts/media so pages load faster."""
    session, pg, flag = _launch_browser_session_raw(p, browser_name, profile_suffix, headless)
    if SPEED_FACTOR < 1.0:
        try:
            def _blk(route):
                try:
                    if route.request.resource_type in ("image", "font", "media"):
                        route.abort()
                    else:
                        route.continue_()
                except Exception:
                    pass
            pg.context.route("**/*", _blk)
        except Exception:
            pass
    return session, pg, flag


def close_browser_session(session_obj):
    try:
        session_obj.close()
    except Exception:
        pass




def set_amazon_com_pincode(page, pincode: str = "10001"):
    """Open Amazon.com Deliver-To modal and set US ZIP code (10001) before top_search."""
    results = []
    try:
        loc_btn = page.locator("#nav-global-location-popover-link, #glow-ingress-block").first
        if loc_btn.count() == 0:
            return False
        cur_txt = clean_str(loc_btn.inner_text(timeout=2000))
        if pincode in cur_txt:
            results.append({"step": "already_set", "pincode": pincode, "text": cur_txt})
            return True
        click_result = loc_btn.click(timeout=3000)
        results.append({"step": "clicked_location_btn", "result": bool(click_result)})
        page.wait_for_timeout(800)
        zip_inp = page.locator("#GLUXZipUpdateInput, input[aria-label*='zip code' i]").first
        zip_ok = False
        if zip_inp.count() > 0 and zip_inp.is_visible(timeout=2500):
            zip_inp.fill(pincode)
            results.append({"step": "filled_zip", "value": pincode})
            page.wait_for_timeout(250)
            apply_btn = page.locator("#GLUXZipUpdate input[type='submit'], #GLUXZipUpdate button, span#GLUXZipUpdate").first
            if apply_btn.count() > 0:
                apply_result = apply_btn.click(timeout=2500)
                results.append({"step": "clicked_apply", "result": bool(apply_result)})
                page.wait_for_timeout(1200)
            done_btn = page.locator("#GLUXConfirmClose, button[name='glowDoneButton'], .a-popover-footer button").first
            if done_btn.count() > 0 and done_btn.is_visible(timeout=1500):
                done_result = done_btn.click(timeout=2000)
                results.append({"step": "clicked_done", "result": bool(done_result)})
                page.wait_for_timeout(800)
                zip_ok = True
        else:
            results.append({"step": "zip_input_not_visible_or_missing"})
    except Exception as e:
        results.append({"step": "error", "error": str(e)})
    # Log results to console so user can see what happened
    if results:
        console.log('[set_amazon_com_pincode]', results)
    return any(r.get("result") for r in results if "result" in r) or False


def dismiss_location_modal(page):
    """Dismiss Amazon 'Choose your location' / delivery popover if visible."""
    selectors = [
        "#glow-ingress-close",
        "button[data-action='glow-modal-close']",
        ".a-popover-modal button[aria-label='Close']",
        ".a-modal-scroller button.a-button-close",
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=400):
                loc.click(timeout=1000)
                page.wait_for_timeout(250)
                return
        except Exception:
            pass


def force_single_tab(page):
    """Close any extra tabs so only 1 working tab remains open."""
    try:
        pages = page.context.pages
        if len(pages) > 1:
            for extra in pages[1:]:
                try:
                    extra.close()
                except Exception:
                    pass
    except Exception:
        pass


def has_human_captcha_challenge(page, html: str) -> bool:
    low = html.lower()
    if (
        "enter the characters you see below" in low
        or "i am human" in low
        or "verify you are human" in low
        or "press and hold" in low
        or "slide to verify" in low
        or page.locator("form[action*='validateCaptcha']").count() > 0
        or page.locator("iframe[src*='captcha'], iframe[title*='captcha' i], iframe[src*='hcaptcha'], iframe[src*='recaptcha']").count() > 0
    ):
        return True
    return False


def wait_if_captcha_present(page):
    html = page.content()
    if has_human_captcha_challenge(page, html):
        update_progress(
            captcha_paused=True,
            captcha_confirmed_resume=False,
            status_msg="⏸️ CAPTCHA / I am human detected — tick 'I am human' in the browser; working will resume automatically once solved (no OK button needed)...",
        )
        while True:
            time.sleep(1.5)
            with PROGRESS_LOCK:
                if PROGRESS_STATE.get("visibility_toggle_requested"):
                    PROGRESS_STATE["visibility_toggle_requested"] = False
                    # Visibility changed during pause — stop waiting so browser can relaunch
                    return
            try:
                cur_html = page.content()
                cleared = not has_human_captcha_challenge(page, cur_html)
                if cleared:
                    # User manually solved the CAPTCHA — auto resume, no OK button needed
                    update_progress(
                        captcha_paused=False,
                        captcha_confirmed_resume=False,
                        status_msg="✅ CAPTCHA solved — resuming working...",
                    )
                    time.sleep(random.uniform(2.0, 3.5))
                    return
            except Exception:
                # Page may be reloading after manual solve — keep polling briefly
                continue


def human_pace_pause(reason: str = "Pacing between searches"):
    delay = spd(random.uniform(3.0, 6.0))
    update_progress(status_msg=f"⏳ {reason} ({delay:.1f}s)...")
    time.sleep(delay)


def safe_goto_url(page, url: str, max_retries: int = 4, allow_multi_tab: bool = False) -> bool:
    if not allow_multi_tab:
        force_single_tab(page)
    for attempt in range(max_retries):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            status = resp.status if resp else 200
            html = page.content()

            if status == 503 or "503 - Service Unavailable" in html or "Sorry! Something went wrong!" in html:
                wait_s = random.uniform(3.5, 6.5) * (attempt + 1)
                update_progress(status_msg=f"503 Service Busy — waiting {wait_s:.1f}s ({attempt+1}/{max_retries})...")
                time.sleep(wait_s)
                continue

            dismiss_location_modal(page)
            if "amazon.com" in url:
                set_amazon_com_pincode(page, "10001")
            wait_if_captcha_present(page)
            if not allow_multi_tab:
                force_single_tab(page)
            page.wait_for_timeout(int(spd(random.uniform(700, 1300))))
            return True
        except Exception as e:
            update_progress(last_error=str(e), status_msg=f"Retry {attempt+1}/{max_retries}...")
            time.sleep(random.uniform(3.0, 6.0))
    return False


def parse_product_page_dom(html: str, url: str, marketplace: str, source_tag: str = "") -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "lxml")

    title_el = soup.select_one("#productTitle") or soup.select_one("#ebooksProductTitle")
    title = clean_str(title_el.get_text()) if title_el else ""
    if not title:
        return None

    authors = []
    for a in soup.select("#bylineInfo .author a.a-link-normal, #bylineInfo a.contributorNameID, #bylineInfo .contributorNameID"):
        name = clean_str(a.get_text())
        if name and name.lower() not in {"visit amazon's", "search results", "follow the author"} and name not in authors:
            authors.append(name)
    author_str = clean_str(", ".join(authors))

    binding_raw = ""
    fmt_el = soup.select_one("#bylineInfo_feature_div #format, #formats .a-button-selected .a-button-text")
    if fmt_el:
        binding_raw = clean_str(fmt_el.get_text(" ", strip=True))
    if not binding_raw:
        byline_txt = clean_str(soup.select_one("#bylineInfo").get_text(" ", strip=True)) if soup.select_one("#bylineInfo") else ""
        m_fmt = re.search(r"Format:\s*([A-Za-z0-9 &\-]+?)(?:\s*\||\s*See all|\s*$)", byline_txt)
        if m_fmt:
            binding_raw = clean_str(m_fmt.group(1))
    if not binding_raw:
        sel = soup.select_one("#tmmSwatches .swatchElement.selected .a-button-text, #tmmSwatches .swatchElement.selected .slot-title")
        binding_raw = clean_str(sel.get_text(" ", strip=True)) if sel else ""
    if not binding_raw:
        subtitle_el = soup.select_one("#productSubtitle")
        binding_raw = clean_str(subtitle_el.get_text(" ", strip=True)) if subtitle_el else ""

    if is_large_print_or_blocked(binding_raw) or is_large_print_or_blocked(title):
        return None

    binding_clean = detect_binding_label(binding_raw, title)
    if not binding_clean:
        return None

    price_el = (
        soup.select_one("#corePrice_feature_div .a-offscreen")
        or soup.select_one("#corePriceDisplay_desktop_feature_div .a-offscreen")
        or soup.select_one("#twister-plus-price-data-price")
        or soup.select_one("#priceblock_ourprice")
        or soup.select_one("#kindle-price")
        or soup.select_one(".swatchElement.selected .a-color-price")
    )
    raw_price = clean_str(price_el.get_text()) if price_el else ""
    price_info = parse_price_and_currency(raw_price, marketplace)
    if not price_info["price"] and binding_raw:
        fallback_price = parse_price_and_currency(binding_raw, marketplace)
        if fallback_price["price"]:
            price_info = fallback_price

    details: Dict[str, str] = {}
    for li in soup.select("#detailBullets_feature_div li, #productDetailsTable .content li"):
        raw_txt = li.get_text(" ", strip=True)
        txt = re.sub(r"[\u200e\u200f\u200b]", "", clean_str(raw_txt))
        if ":" in txt:
            k, v = txt.split(":", 1)
            k_clean = clean_str(k).lower()
            v_clean = clean_str(v)
            if k_clean and v_clean:
                details[k_clean] = v_clean

    for tr in soup.select("#productDetails_detailBullets_sections1 tr, #productDetails_techSpec_section_1 tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            k_clean = re.sub(r"[\u200e\u200f\u200b]", "", clean_str(th.get_text())).lower()
            v_clean = re.sub(r"[\u200e\u200f\u200b]", "", clean_str(td.get_text(" ", strip=True)))
            if k_clean and v_clean:
                details[k_clean] = v_clean

    publisher = ""
    pub_date = ""
    language = ""
    isbn10 = ""
    isbn13 = ""
    pages = ""
    weight = ""
    sales_rank = ""

    for k, v in details.items():
        if "publisher" in k:
            m_pub = re.match(r"^([^\(]+)(?:\(([^\)]+)\))?", v)
            if m_pub:
                publisher = clean_str(m_pub.group(1))
                if m_pub.group(2) and not pub_date:
                    pub_date = normalize_date_ddmmyyyy(m_pub.group(2))
            else:
                publisher = clean_str(v)
        elif "publication date" in k or "release date" in k:
            pub_date = normalize_date_ddmmyyyy(v)
        elif "language" in k:
            language = clean_str(v)
        elif "isbn-10" in k:
            isbn10 = clean_isbn(v)
        elif "isbn-13" in k:
            isbn13 = re.sub(r"[^0-9]", "", v)
        elif "print length" in k or "paperback" in k or "hardcover" in k:
            m_pg = re.search(r"(\d+)\s*pages", v, re.I)
            if m_pg:
                pages = m_pg.group(1)
        elif "weight" in k or "item weight" in k or "shipping weight" in k:
            weight = normalize_weight(v)
        elif "best sellers rank" in k or "bestsellers rank" in k:
            sales_rank = normalize_sales_rank(v)

    if not weight:
        for k, v in details.items():
            if "dimensions" in k:
                w = normalize_weight(v)
                if w:
                    weight = w
                    break

    if not sales_rank:
        rank_el = soup.select_one("#SalesRank")
        if rank_el:
            sales_rank = normalize_sales_rank(rank_el.get_text(" ", strip=True))

    m_asin = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", url)
    asin = m_asin.group(1) if m_asin else isbn10

    mrp = ""
    mrp_el = (
        soup.select_one("#corePriceDisplay_desktop_feature_div .a-text-price .a-offscreen")
        or soup.select_one("#corePrice_feature_div .a-text-price .a-offscreen")
        or soup.select_one(".basisPrice .a-text-price .a-offscreen")
        or soup.select_one("span.a-price.a-text-price .a-offscreen")
        or soup.select_one("span.a-text-strike")
    )
    if mrp_el:
        mrp_info = parse_price_and_currency(clean_str(mrp_el.get_text()), marketplace)
        mrp = mrp_info["price"]
    if not mrp:
        body_txt = soup.get_text(" ", strip=True)
        m_mrp = re.search(r"(?:M\.?R\.?P\.?|List Price)[:\s]*(?:₹|\$|£|€)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", body_txt, re.I)
        if m_mrp:
            mrp = m_mrp.group(1).replace(",", "")

    collection_url = ""
    collection_count = ""
    col_link = soup.select_one(
        "#seriesBulletWidget_feature_div a[href], "
        "#rpi-attribute-book_details-series a[href], "
        "a[href*='/gp/bookseries/'], "
        "a[href*='/box-set']"
    )
    if col_link and col_link.get("href"):
        collection_url = urljoin(f"https://www.{marketplace}", col_link["href"]).split("?")[0]

    combined_col_txt = f"{title} {clean_str(col_link.get_text(' ', strip=True)) if col_link else ''}"
    m_cnt = re.search(
        r"\b(\d+)\s*(?:book|books|volume|volumes|vol\.?|novel|novels|item|items)\s*(?:box\s*set|collection\s*set|collection|set)?\b",
        combined_col_txt,
        re.I,
    )
    if m_cnt:
        collection_count = f"{m_cnt.group(1)} book collection set"

    dimensions = ""
    for k, v in details.items():
        if "dimensions" in k:
            dimensions = clean_str(v)
            break
    if not dimensions:
        m_dim = re.search(r"Dimensions\s*[:\-]\s*([0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?(?:\s*(?:inches|in|cm|mm))?)", soup.get_text(" ", strip=True), re.I)
        if m_dim:
            dimensions = clean_str(m_dim.group(1))

    if not collection_count:
        m_bof = re.search(r"\b(Book\s+\d+\s+of\s+\d+(?:\s*:\s*[^|\n]{1,40})?)", soup.get_text(" ", strip=True), re.I)
        if m_bof:
            collection_count = clean_str(m_bof.group(1))

    shipper = ""
    seller = ""
    merchant_txt = ""
    m_div = soup.select_one("#merchantInfoFeature_feature_div, #tabular-buybox, #buybox-tabular, #merchant-info")
    if m_div:
        merchant_txt = clean_str(m_div.get_text(" ", strip=True))
    if merchant_txt:
        m_both = re.search(r"Shipper\s*/\s*Seller\s*([A-Za-z0-9.,&'\- ]+?)(?:\s*Returns|\s*Payment|\s*Gift|\s*Details|\s*See more|$)", merchant_txt, re.I)
        if m_both:
            both_val = clean_str(m_both.group(1))
            shipper = shipper or both_val
            seller = seller or both_val
        m_ship = re.search(r"Ships from\s*([A-Za-z0-9.,&'\- ]+?)(?:\s*Sold by|\s*Returns|\s*Payment|\s*Details|$)", merchant_txt, re.I)
        if m_ship:
            shipper = clean_str(m_ship.group(1))
        m_sell = re.search(r"Sold by\s*([A-Za-z0-9.,&'\- ]+?)(?:\s*Returns|\s*Payment|\s*Details|\s*Add a|$)", merchant_txt, re.I)
        if m_sell:
            seller = clean_str(m_sell.group(1))
    if not seller:
        s_link = soup.select_one("#sellerProfileTriggerId")
        if s_link:
            seller = clean_str(s_link.get_text())
    if not shipper and soup.select_one("#fulfillerInfoFeature_feature_div .offer-display-feature-text-message"):
        shipper = clean_str(soup.select_one("#fulfillerInfoFeature_feature_div .offer-display-feature-text-message").get_text())

    return {
        "isbn13": isbn13,
        "isbn10": isbn10 or asin,
        "title": clean_str(title),
        "author": clean_str(author_str),
        "publisher": clean_str(publisher),
        "pub_date": pub_date,
        "binding": binding_clean,
        "language": clean_str(language),
        "sales_rank": sales_rank,
        "currency": price_info["currency"],
        "price": price_info["price"],
        "pages": pages,
        "weight": weight,
        "marketplace": marketplace,
        "url": url,
        "source": clean_str(source_tag),
        "asin": asin,
        "collection_url": collection_url,
        "collection_count": collection_count,
        "dimensions": dimensions,
        "shipper": shipper,
        "seller": seller,
        "mrp": mrp,
    }



def parse_generic_book_page(html: str, url: str, source_tag: str = "") -> Optional[Dict[str, Any]]:
    """Fallback metadata extractor for non-Amazon publisher / vendor book links.
    Enhanced to parse JSON‑LD / OpenGraph data for better author, publisher, ISBN, date, etc.
    """
    soup = BeautifulSoup(html, "lxml")
    # --- Title extraction (same as before) ---
    title = ""
    og_t = soup.select_one("meta[property='og:title']")
    if og_t and og_t.get("content"):
        title = clean_str(og_t["content"])
    if not title:
        h1 = soup.select_one("h1")
        if h1:
            title = clean_str(h1.get_text(" ", strip=True))
    if not title and soup.title:
        title = clean_str(soup.title.get_text(" ", strip=True))
    if not title:
        return None

    full_txt = clean_str(soup.get_text(" ", strip=True))
    host = urlparse(url).netloc.lower()
    currency = "INR" if ("₹" in full_txt[:3000] or ".in" in host) else "USD"

    # --- Basic regex extraction (ISBN‑13, dimensions, price) ---
    m_i13 = re.search(r"\b(97[89][\d\-]{10,16})\b", full_txt)
    isbn13 = re.sub(r"[^0-9]", "", m_i13.group(1))[:13] if m_i13 else ""
    # Try ISBN‑10 as well
    isbn10 = ""
    if not isbn13:
        m_i10 = re.search(r"\b(\d{9}[\dXx])\b", full_txt)
        if m_i10:
            isbn10 = clean_isbn(m_i10.group(1))
    else:
        isbn10 = isbn13_to_10(isbn13)

    m_dim = re.search(r"Dimensions\s*[:\-]\s*([0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?(?:\s*(?:inches|in|cm|mm))?)", full_txt, re.I)
    dimensions = clean_str(m_dim.group(1)) if m_dim else ""
    m_price = re.search(r"(?:₹|\$|£|€|INR|USD)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", full_txt)
    price = m_price.group(1).replace(",", "") if m_price else ""

    # --- Enhanced extraction via JSON‑LD (application/ld+json) ---
    author = ""
    publisher = host
    pub_date = ""
    binding = "Paperback"
    pages = ""
    language = ""
    is_product_page = False
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
        except Exception:
            continue
        # JSON‑LD can be a list or a single dict
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            # Look for a Book type
            if item.get("@type") == "Book" or (isinstance(item.get("@type"), list) and "Book" in item.get("@type")):
                is_product_page = True
                # Title
                if not title and item.get("name"):
                    title = clean_str(item.get("name"))
                # Author(s)
                if not author and item.get("author"):
                    if isinstance(item["author"], list):
                        author = ", ".join([clean_str(a.get("name", "")) for a in item["author"] if isinstance(a, dict)])
                    elif isinstance(item["author"], dict):
                        author = clean_str(item["author"].get("name", ""))
                    else:
                        author = clean_str(str(item["author"]))
                # ISBN (may be isbn13 or isbn10)
                if not isbn13 and item.get("isbn"):
                    possible = clean_isbn(item["isbn"])
                    if len(possible) == 13:
                        isbn13 = possible
                        isbn10 = isbn13_to_10(isbn13)
                    elif len(possible) == 10:
                        isbn10 = possible
                # Publisher
                if item.get("publisher"):
                    if isinstance(item["publisher"], dict):
                        publisher = clean_str(item["publisher"].get("name", host))
                    else:
                        publisher = clean_str(str(item["publisher"]))
                # Publication date
                if item.get("datePublished"):
                    pub_date = clean_str(item["datePublished"])
                # Binding / format
                if item.get("bookFormat"):
                    binding = clean_str(item["bookFormat"]).replace("http://schema.org/", "")
                # Number of pages
                if item.get("numberOfPages"):
                    pages = str(item["numberOfPages"])
                # Language
                if item.get("inLanguage"):
                    language = clean_str(item["inLanguage"]) if isinstance(item["inLanguage"], str) else clean_str(item["inLanguage"].get("name", ""))
                # Break after first matching Book block
                break
        # If we already got most fields, stop scanning further scripts
        if author or isbn13 or isbn10:
            break

    # If not a JSON-LD Book page and it's a long list, don't treat as product
    if not is_product_page and len(full_txt) > 20000:
        return None

    # --- Fallback author from meta tags if still missing ---
    if not author:
        og_a = soup.select_one("meta[property='og:author']") or soup.select_one("meta[name='author']")
        if og_a and og_a.get("content"):
            author = clean_str(og_a["content"])

    return {
        "isbn13": isbn13,
        "isbn10": isbn10,
        "title": title,
        "author": author,
        "publisher": publisher,
        "pub_date": pub_date,
        "binding": binding,
        "language": language,
        "sales_rank": "",
        "currency": currency,
        "price": price,
        "pages": pages,
        "weight": "",
        "marketplace": host,
        "url": url,
        "source": clean_str(source_tag),
        "asin": "",
        "collection_url": "",
        "collection_count": "",
        "dimensions": dimensions,
        "shipper": "",
        "seller": host,
        "mrp": "",
    }


def extract_all_visible_bindings_from_current_page(
    page,
    base_domain: str,
    marketplace: str,
    source_tag: str,
    selected_fields: Optional[List[str]] = None,
    include_all_bindings: bool = False,
    allow_multi_tab: bool = False,
) -> List[Dict[str, Any]]:
    priority_rows: List[Dict[str, Any]] = []
    kindle_rows: List[Dict[str, Any]] = []
    seen_urls = set()

    try:
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(int(spd(400)))
        page.mouse.wheel(0, -1200)
        page.wait_for_timeout(int(spd(250)))
    except Exception:
        pass

    start_url = page.url.split("?")[0]
    html_start = page.content()
    first_parsed = parse_product_page_dom(html_start, start_url, marketplace, source_tag)
    if first_parsed:
        cls = classify_binding_priority(first_parsed.get("binding", ""))
        row_clean = apply_selected_fields_to_row(first_parsed, selected_fields)
        if cls == "priority" or include_all_bindings:
            priority_rows.append(row_clean)
        elif cls == "kindle":
            kindle_rows.append(row_clean)
    seen_urls.add(start_url)

    s = BeautifulSoup(html_start, "lxml")
    priority_urls: List[str] = []
    kindle_urls: List[str] = []
    for swatch in s.select("#tmmSwatches .swatchElement, #tmmSwatches li"):
        txt = clean_str(swatch.get_text(" ", strip=True))
        if not txt or "see all formats" in txt.lower() or "editions" in txt.lower():
            continue
        cls = classify_binding_priority(txt)
        if cls == "skip" and not include_all_bindings:
            continue
        a = swatch.find("a", href=True)
        if a and ("/dp/" in a["href"] or "/gp/product/" in a["href"]):
            full = urljoin(base_domain, a["href"]).split("?")[0]
            if full in seen_urls:
                continue
            if cls == "priority" and full not in priority_urls:
                priority_urls.append(full)
            elif (cls == "kindle" or include_all_bindings) and full not in kindle_urls:
                kindle_urls.append(full)

    for idx_b, b_url in enumerate(priority_urls):
        seen_urls.add(b_url)
        update_progress(status_msg=f"Priority binding {idx_b+1}/{len(priority_urls)}...")
        if not safe_goto_url(page, b_url, allow_multi_tab=allow_multi_tab):
            continue
        parsed = parse_product_page_dom(page.content(), b_url, marketplace, source_tag)
        if parsed:
            priority_rows.append(apply_selected_fields_to_row(parsed, selected_fields))

    if include_all_bindings:
        for k_url in kindle_urls:
            if k_url in seen_urls:
                continue
            seen_urls.add(k_url)
            if safe_goto_url(page, k_url, allow_multi_tab=allow_multi_tab):
                parsed = parse_product_page_dom(page.content(), k_url, marketplace, source_tag)
                if parsed:
                    kindle_rows.append(apply_selected_fields_to_row(parsed, selected_fields))
        final_rows = priority_rows + kindle_rows
    else:
        if not priority_rows and not kindle_rows and kindle_urls:
            k_url = kindle_urls[0]
            seen_urls.add(k_url)
            update_progress(status_msg="No Hardcover/Paperback/Board Book found — picking Kindle fallback...")
            if safe_goto_url(page, k_url, allow_multi_tab=allow_multi_tab):
                parsed = parse_product_page_dom(page.content(), k_url, marketplace, source_tag)
                if parsed:
                    kindle_rows.append(apply_selected_fields_to_row(parsed, selected_fields))
        final_rows = priority_rows if priority_rows else kindle_rows
        if not final_rows and first_parsed:
            final_rows = [apply_selected_fields_to_row(first_parsed, selected_fields)]

    box_title = first_parsed["title"] if first_parsed else ""
    if is_box_set_product(box_title, html_start):
        book_links = extract_box_set_individual_book_urls(html_start, base_domain, start_url)
        for bk_idx, bk_url in enumerate(book_links):
            if bk_url in seen_urls:
                continue
            seen_urls.add(bk_url)
            update_progress(status_msg=f"Box set book {bk_idx+1}/{len(book_links)}...")
            if not safe_goto_url(page, bk_url):
                continue
            bk_rows = extract_all_visible_bindings_from_current_page(
                page, base_domain, marketplace, source_tag, selected_fields, include_all_bindings=include_all_bindings, allow_multi_tab=allow_multi_tab
            )
            existing_u = {x.get("url") for x in final_rows}
            for r in bk_rows:
                if r.get("url") not in existing_u:
                    final_rows.append(r)

    return final_rows
def click_title_and_open_product(page, search_result_locator, base_domain: str) -> Optional[str]:
    force_single_tab(page)
    try:
        title_link = search_result_locator.locator(
            "h2 a, a.a-link-normal.s-underline-text, a.a-link-normal[href*='/dp/']"
        ).first
        if title_link.count() > 0:
            href = title_link.get_attribute("href") or ""
            if "/dp/" in href or "/gp/product/" in href:
                full = urljoin(base_domain, href).split("?")[0]
                if safe_goto_url(page, full):
                    force_single_tab(page)
                    return full
            try:
                title_link.evaluate("el => el.removeAttribute('target')")
                title_link.click(timeout=4000)
                page.wait_for_load_state("domcontentloaded", timeout=15000)
                page.wait_for_timeout(1000)
                wait_if_captcha_present(page)
                force_single_tab(page)
                if "/dp/" in page.url or page.locator("#productTitle, #ebooksProductTitle").count() > 0:
                    return page.url.split("?")[0]
            except Exception:
                pass
    except Exception:
        pass
    return None


def extract_book_urls_from_listing_html(html: str, base_domain: str) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    book_urls: List[str] = []

    if soup.select_one("#productTitle") or soup.select_one("#ebooksProductTitle"):
        return book_urls

    # 1) Prioritize main search slot cards in exact top-to-bottom visual order (data-index ascending)
    # This ensures #1 ("Editors' pick" / first book like Rabbit Rabbit) is ALWAYS Priority 1 before #2.
    main_slot = soup.select_one("div.s-main-slot")
    search_root = main_slot if main_slot else soup
    raw_cards = search_root.select("div[data-component-type='s-search-result'][data-asin], div.s-result-item[data-asin]")

    # Preserve exact top-to-bottom visual order (data-index / data-csa-c-pos ascending, with DOM index tie-breaker)
    indexed_cards = []
    for dom_idx, el in enumerate(raw_cards):
        di = el.get("data-index") or el.get("data-csa-c-pos") or ""
        try:
            di_num = int(di)
        except Exception:
            di_num = 999999
        indexed_cards.append((di_num, dom_idx, el))
    indexed_cards.sort(key=lambda t: (t[0], t[1]))
    ordered_cards = [t[2] for t in indexed_cards]
    for card in ordered_cards:
        asin_attr = clean_isbn(card.get("data-asin", ""))
        if not (len(asin_attr) == 10 and re.match(r"^[A-Z0-9]{10}$", asin_attr)):
            continue
        # Require a real book/product link inside the card (skip non-product widgets)
        a = card.select_one(
            "h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], "
            "a.a-link-normal.s-line-clamp-2[href*='/dp/'], "
            "a.a-link-normal[href*='/dp/'], a.a-link-normal[href*='/gp/product/']"
        )
        href = a.get("href", "") if a else ""
        if any(skip in href for skip in ["#customerReviews", "#productDetails", "offer-listing", "/ap/"]):
            continue
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href)
        asin = m.group(1) if m else asin_attr
        full = f"{base_domain}/dp/{asin}"
        if full not in book_urls:
            book_urls.append(full)

    # 2) Fallback selectors for carousels / best-sellers / alternate layouts
    for a in soup.select(
        "h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], a.a-link-normal[href*='/dp/'], a.a-link-normal[href*='/gp/product/'], a[href*='/dp/'], a[href*='/gp/product/'], a[href*='/gp/aw/d/']"
    ):
        href = a.get("href", "")
        if any(skip in href for skip in ["#customerReviews", "#productDetails", "offer-listing", "/ap/"]):
            continue
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href)
        if m:
            full = f"{base_domain}/dp/{m.group(1)}"
            if full not in book_urls:
                book_urls.append(full)

    for card in soup.select("[data-asin], [data-csa-c-item-id]"):
        asin = clean_isbn(card.get("data-asin", "") or card.get("data-csa-c-item-id", ""))
        if len(asin) == 10 and re.match(r"^[A-Z0-9]{10}$", asin):
            full = f"{base_domain}/dp/{asin}"
            if full not in book_urls:
                book_urls.append(full)

    for a in soup.select("#gridItemRoot a[href], .zg-grid-general-faceout a[href], .p13n-sc-uncoverable-faceout a[href]"):
        href = a.get("href", "")
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href)
        if m:
            full = f"{base_domain}/dp/{m.group(1)}"
            if full not in book_urls:
                book_urls.append(full)

    return book_urls


def extract_generic_book_urls(html: str, base_domain: str) -> List[str]:
    """Extract book/product detail URLs from non-Amazon vendor/publisher listing pages.
    Handles common patterns:
      - Goodreads: /book/show/<id>-<slug>
      - Scholastic: /products/<slug> or ?product=<id>
      - Simon & Schuster: book detail pages under /books/ or /product/
    Returns absolute URLs deduplicated, preserving order.
    """
    soup = BeautifulSoup(html, "lxml")
    book_urls: List[str] = []
    seen = set()
    host = urlparse(base_domain).netloc.lower()

    def add_url(href: str):
        if not href:
            return
        # Skip non-content links
        skip = ["#", "mailto:", "tel:", "javascript:", "/cart", "/login", "/signin", "/search",
                "/about", "/contact", "/help", "/faq", "/privacy", "/terms", "/cookie",
                "/mylib", "/list", "/shelves", "/quotes", "/choiceawards", "/book/quotes",
                "/review", "/author/", "/qa", "/groups", "/topic", "/search"]
        low = href.lower()
        if any(s in low for s in skip):
            return
        full = urljoin(base_domain, href).split("?")[0].split("#")[0]
        parsed = urlparse(full)
        if parsed.netloc.lower() != host:
            return
        # Book detail URL patterns
        path = parsed.path.lower()
        book_patterns = ["/book/show/", "/books/", "/products/", "/product/", "/book/", "/title/"]
        if any(p in path for p in book_patterns):
            if full not in seen:
                seen.add(full)
                book_urls.append(full)

    # Collect all anchors that look like book/product detail links
    for a in soup.select("a[href]"):
        add_url(a.get("href", ""))

    # Also handle data-href or data-url attributes
    for el in soup.select("[data-href], [data-url]"):
        add_url(el.get("data-href") or el.get("data-url"))

    # Common product card wrappers for various vendors
    for card in soup.select("article, .product-card, .book-card, .book-item, .item-card, [data-product-id], [data-book-id]"):
        a = card.select_one("a[href]")
        if a:
            add_url(a.get("href", ""))

    # Goodreads-specific: /book/show/ links on h2 or h3 cards
    for sel in ["h2 a[href*='/book/show/']", "h3 a[href*='/book/show/']",
                "a[href*='/book/show/']"]:
        for a in soup.select(sel):
            add_url(a.get("href", ""))

    # Scholastic /products/ links
    for a in soup.select("a[href*='/products/']"):
        add_url(a.get("href", ""))

    # Simon & Schuster book detail links
    for a in soup.select("a[href*='/books/']"):
        add_url(a.get("href", ""))

    return book_urls


def slide_and_harvest_carousel_books(page, base_domain: str, collected: List[str]) -> List[str]:
    for _ in range(8):
        slid = False
        next_btns = page.locator(
            ".a-carousel-goto-nextpage:not(.a-carousel-disabled), "
            "button[aria-label*='Next' i], "
            "a[aria-label*='Next' i], "
            "[class*='carousel'] button[class*='next' i], "
            "[class*='slider'] button[class*='next' i]"
        )
        cnt = min(10, next_btns.count())
        for i in range(cnt):
            btn = next_btns.nth(i)
            try:
                if btn.is_visible() and btn.is_enabled():
                    btn.scroll_into_view_if_needed(timeout=1500)
                    btn.click(timeout=1500)
                    slid = True
            except Exception:
                pass
        if not slid:
            break
        page.wait_for_timeout(800)
        for u in extract_book_urls_from_listing_html(page.content(), base_domain):
            if u not in collected:
                collected.append(u)
    return collected


def build_page_url(current_url: str, next_page_num: int, soup: BeautifulSoup, base_domain: str) -> Optional[str]:
    next_el = soup.select_one("a.s-pagination-next:not(.s-pagination-disabled), li.a-last:not(.a-disabled) a, a[aria-label*='Next']")
    if next_el and next_el.get("href"):
        href = next_el["href"]
        if href and not href.startswith("javascript"):
            return urljoin(base_domain, href)

    parsed = urlparse(current_url)
    qs = parse_qs(parsed.query)
    qs["page"] = [str(next_page_num)]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def save_checkpoint_rows(new_rows: List[Dict[str, Any]]):
    if not new_rows:
        return
    try:
        existing = []
        if os.path.exists(CHECKPOINT_FILE):
            with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                existing = json.load(f)
        existing.extend(new_rows)
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def should_relaunch_for_visibility() -> Optional[bool]:
    with PROGRESS_LOCK:
        if PROGRESS_STATE.get("visibility_toggle_requested"):
            PROGRESS_STATE["visibility_toggle_requested"] = False
            return bool(PROGRESS_STATE.get("headless", False))
    return None


def run_extraction_worker(
    mode: str,
    items: List[Dict[str, str]],
    marketplace: str,
    max_pages: int = 1,
    headless: bool = False,
    browser_name: str = "edge",
    selected_fields: Optional[List[str]] = None,
    proxy: Optional[str] = None,
    proxy_rotate: bool = False,
):
    global _PROXY_ROTATE, _CURRENT_PROXY, _PROXY_LIST
    _PROXY_ROTATE = bool(proxy_rotate)
    _PROXY_LIST = [x.strip() for x in (proxy or "").split(",") if x.strip()] if proxy_rotate else []
    _CURRENT_PROXY = proxy if not proxy_rotate else None
    base_domain = f"https://www.{marketplace}"
    extracted_all: List[Dict[str, Any]] = []
    cur_headless = bool(headless)
    b_name = (browser_name or "edge").lower()

    update_progress(
        running=True,
        section=mode,
        total=len(items),
        completed=0,
        extracted_rows=0,
        current_item=f"Launching {b_name}...",
        status_msg=f"Opening {b_name} ({'Background' if cur_headless else 'Visible'}) on {marketplace}...",
        last_error="",
        headless=cur_headless,
        visibility_toggle_requested=False,
        rows=[],
        failed_items=[],
    )

    if sync_playwright is None:
        update_progress(running=False, status_msg="Playwright not installed.")
        return

    try:
        clean_profile_cache()  # start every run from a small profile
    except Exception:
        pass

    try:
        with sync_playwright() as p:
            session, page, _ = launch_browser_session(p, b_name, "extractor", headless=cur_headless)
            force_single_tab(page)

            last_http_hit = False
            failed_list: List[Dict[str, Any]] = []
            _pending = {"entry": None, "before": 0}

            def _flush_pending(reason: str = "no rows found"):
                ent = _pending["entry"]
                if ent is not None and len(extracted_all) == _pending["before"]:
                    failed_list.append({**{k: ent.get(k) for k in ("mode", "query", "source", "top_n", "max_pages") if ent.get(k) is not None}, "reason": reason})
                    update_progress(failed_items=list(failed_list))
                _pending["entry"] = None

            for idx, entry in enumerate(items):
                _flush_pending()
                # Rotate proxy for each item: set _CURRENT_PROXY then relaunch browser with new proxy
                if _PROXY_ROTATE:
                    new_proxy = _next_proxy()
                    if new_proxy != _CURRENT_PROXY:
                        _CURRENT_PROXY = new_proxy
                        try:
                            close_browser_session(session)
                        except Exception:
                            pass
                        session, page, _ = launch_browser_session(p, b_name, "extractor", headless=cur_headless)
                        force_single_tab(page)
                toggled_to = should_relaunch_for_visibility()
                if toggled_to is not None and toggled_to != cur_headless:
                    cur_headless = toggled_to
                    close_browser_session(session)
                    session, page, _ = launch_browser_session(p, b_name, "extractor", headless=cur_headless)
                    force_single_tab(page)

                item_mode = clean_str(entry.get("mode", "")) or mode
                q = clean_str(entry.get("query", ""))
                src = clean_str(entry.get("source", ""))
                item_pages = int(entry.get("max_pages") or max_pages or 1)
                if not q:
                    update_progress(completed=idx + 1)
                    continue

                if idx > 0:
                    if last_http_hit:
                        time.sleep(random.uniform(0.2, 0.6))
                    else:
                        human_pace_pause(f"Pacing before item {idx+1}/{len(items)}")
                    if idx % 5 == 0 and not last_http_hit:
                        brk = spd(random.uniform(7.0, 12.0))
                        update_progress(status_msg=f"☕ Random break ({brk:.1f}s)...")
                        time.sleep(brk)
                _pending["entry"] = {**entry, "mode": item_mode}
                _pending["before"] = len(extracted_all)
                _hits_before = HTTP_STATS["hit"]
                _fb_before = HTTP_STATS["fallback"]

                update_progress(
                    completed=idx,
                    current_item=q,
                    status_msg=f"[{idx+1}/{len(items)}] ({item_mode}) Processing '{q}' in {b_name}...",
                )

                if item_mode == "isbn":
                    target_isbn = clean_isbn(q)
                    search_url = f"{base_domain}/s?k={quote_plus(target_isbn)}&i=stripbooks"
                    matched_item = None

                    if HTTP_FIRST:
                        matched_item = http_try_isbn(target_isbn, base_domain, marketplace, src, selected_fields)
                        HTTP_STATS["hit" if matched_item else "fallback"] += 1
                        if matched_item:
                            update_progress(status_msg=f"⚡ HTTP hit ({HTTP_STATS['hit']} hit / {HTTP_STATS['fallback']} browser fallback)")

                    if not matched_item and SPEED_FACTOR < 1.0:
                        _i10 = target_isbn if len(target_isbn) == 10 else isbn13_to_10(target_isbn)
                        if _i10 and safe_goto_url(page, f"{base_domain}/dp/{_i10}"):
                            for parsed in extract_all_visible_bindings_from_current_page(
                                page, base_domain, marketplace, src, selected_fields
                            ):
                                if isbns_match(target_isbn, parsed["isbn10"], parsed["isbn13"], parsed["isbn10"]):
                                    matched_item = parsed
                                    break

                    if not matched_item and safe_goto_url(page, search_url):
                        # Always set pincode to 10001 first on amazon.com so currency/location data stays correct
                        if "amazon.com" in base_domain:
                            set_amazon_com_pincode(page, "10001")
                        result_cards = page.locator("div[data-component-type='s-search-result']")
                        card_count = min(5, result_cards.count())

                        for c_idx in range(card_count):
                            if c_idx > 0:
                                if not safe_goto_url(page, search_url):
                                    break
                                result_cards = page.locator("div[data-component-type='s-search-result']")

                            card = result_cards.nth(c_idx)
                            opened_url = click_title_and_open_product(page, card, base_domain)
                            if not opened_url:
                                continue

                            binding_rows = extract_all_visible_bindings_from_current_page(
                                page, base_domain, marketplace, src, selected_fields
                            )
                            for parsed in binding_rows:
                                if isbns_match(target_isbn, parsed["isbn10"], parsed["isbn13"], parsed["isbn10"]):
                                    matched_item = parsed
                                    break
                            if matched_item:
                                break

                    row_to_add = apply_selected_fields_to_row(
                        matched_item or make_not_found_row(target_isbn, marketplace, src, search_url),
                        selected_fields,
                    )
                    extracted_all.append(row_to_add)
                    save_checkpoint_rows([row_to_add])
                    update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                elif item_mode == "link":
                    start_url = q if q.startswith("http") else "https://" + q
                    parsed_u = urlparse(start_url)
                    link_host = parsed_u.netloc.lower() or marketplace
                    link_domain = f"{parsed_u.scheme or 'https'}://{parsed_u.netloc}" if parsed_u.netloc else base_domain

                    pages_to_crawl = max(1, min(25, item_pages))
                    current_page_url = start_url

                    _link_done = False
                    if HTTP_FIRST and re.search(r"/(?:dp|gp/product)/[A-Z0-9]{10}", start_url):
                        _hr = http_extract_bindings(start_url, link_domain, link_host, src, selected_fields)
                        HTTP_STATS["hit" if _hr else "fallback"] += 1
                        if _hr:
                            extracted_all.extend(_hr)
                            save_checkpoint_rows(_hr)
                            update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all),
                                            status_msg=f"⚡ HTTP hit ({HTTP_STATS['hit']} hit / {HTTP_STATS['fallback']} browser fallback)")
                            _link_done = True

                    for pg_num in range(1, pages_to_crawl + 1):
                        if _link_done:
                            break
                        if not safe_goto_url(page, current_page_url):
                            break

                        for _ in range(6 if SPEED_FACTOR >= 1.0 else 3):
                            page.mouse.wheel(0, 1500)
                            page.wait_for_timeout(int(spd(600)))

                        html_now = page.content()
                        soup = BeautifulSoup(html_now, "lxml")

                        # Amazon-specific extraction path
                        if soup.select_one("#productTitle") or soup.select_one("#ebooksProductTitle"):
                            binding_rows = extract_all_visible_bindings_from_current_page(
                                page, link_domain, link_host, src, selected_fields
                            )
                            if binding_rows:
                                extracted_all.extend(binding_rows)
                                save_checkpoint_rows(binding_rows)
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))
                            break

                        # Improved Generic/Vendor Extraction Strategy
                        # 1. Try to find book links first
                        if "amazon." in link_host:
                            book_urls = extract_book_urls_from_listing_html(html_now, link_domain)
                            book_urls = slide_and_harvest_carousel_books(page, link_domain, book_urls)
                        else:
                            book_urls = extract_generic_book_urls(html_now, link_domain)

                        # 2. If no book URLs found, maybe it's a single product page or listing without obvious cards
                        if not book_urls:
                            # Try parsing current page as a product page
                            g_row = parse_generic_book_page(html_now, current_page_url, src)
                            if g_row and g_row.get("title"):
                                extracted_all.append(g_row)
                                save_checkpoint_rows([g_row])
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))
                                _link_done = True
                                break

                        # 3. Process found book URLs
                        _prev_http = False
                        for b_idx, book_url in enumerate(book_urls):
                            if b_idx > 0:
                                time.sleep(random.uniform(0.4, 1.0) if _prev_http else spd(random.uniform(2.0, 4.5)))
                            binding_rows = None
                            if HTTP_FIRST:
                                binding_rows = http_extract_bindings(book_url, link_domain, link_host, src, selected_fields)
                                HTTP_STATS["hit" if binding_rows else "fallback"] += 1
                            _prev_http = bool(binding_rows)
                            if binding_rows is None:
                                if not safe_goto_url(page, book_url):
                                    continue
                                # Use Amazon-specific extractor only for Amazon pages; otherwise generic
                                if "amazon." in link_host:
                                    binding_rows = extract_all_visible_bindings_from_current_page(
                                        page, link_domain, link_host, src, selected_fields
                                    )
                                else:
                                    g_row = parse_generic_book_page(page.content(), book_url, src)
                                    binding_rows = [g_row] if g_row else []
                            if binding_rows:
                                extracted_all.extend(binding_rows)
                                save_checkpoint_rows(binding_rows)
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                        if pg_num < pages_to_crawl:
                            next_u = build_page_url(current_page_url, pg_num + 1, soup, link_domain)
                            if next_u and next_u != current_page_url:
                                current_page_url = next_u
                            else:
                                break

                elif item_mode == "title_author":
                    search_url = f"{base_domain}/s?k={quote_plus(q)}&i=stripbooks"
                    _ta_done = False
                    if HTTP_FIRST:
                        _urls = http_search_top_urls(search_url, base_domain, 2)
                        _got = []
                        for _i, _u in enumerate(_urls):
                            if _i > 0:
                                time.sleep(spd(random.uniform(0.4, 0.9)))
                            _r = http_extract_bindings(_u, base_domain, marketplace, src, selected_fields)
                            HTTP_STATS["hit" if _r else "fallback"] += 1
                            if _r is None:  # this card needs the real browser
                                if safe_goto_url(page, _u):
                                    _r = extract_all_visible_bindings_from_current_page(page, base_domain, marketplace, src, selected_fields)
                            _got += (_r or [])
                        if _urls:
                            _ta_done = True
                            if _got:
                                extracted_all.extend(_got)
                                save_checkpoint_rows(_got)
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all),
                                                status_msg=f"⚡ HTTP hit ({HTTP_STATS['hit']} hit / {HTTP_STATS['fallback']} browser fallback)")

                    if not _ta_done and not safe_goto_url(page, search_url):
                        update_progress(completed=idx + 1)
                        continue
                    if "amazon.com" in base_domain:
                        set_amazon_com_pincode(page, "10001")

                    result_cards = page.locator("div[data-component-type='s-search-result']")
                    card_count = 0 if _ta_done else min(2, result_cards.count())

                    for c_idx in range(card_count):
                        if c_idx > 0:
                            if not safe_goto_url(page, search_url):
                                break
                            result_cards = page.locator("div[data-component-type='s-search-result']")

                        card = result_cards.nth(c_idx)
                        opened_url = click_title_and_open_product(page, card, base_domain)
                        if not opened_url:
                            continue

                        binding_rows = extract_all_visible_bindings_from_current_page(
                            page, base_domain, marketplace, src, selected_fields
                        )
                        if binding_rows:
                            extracted_all.extend(binding_rows)
                            save_checkpoint_rows(binding_rows)
                            update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                elif item_mode == "top_search":
                    top_n = max(1, min(50, int(entry.get("top_n") or 5)))
                    is_link = q.lower().startswith(("http://", "https://"))
                    target_domain = urlparse(q).netloc.lower() if is_link else marketplace
                    target_base = f"https://www.{target_domain}" if not target_domain.startswith("www.") else f"https://{target_domain}"
                    is_amazon_target = "amazon." in target_domain

                    if is_amazon_target and "amazon.com" in target_domain:
                        safe_goto_url(page, target_base)
                        set_amazon_com_pincode(page, "10001")

                    if is_link:
                        prod_urls = [q.split("?")[0]]
                    else:
                        search_url = f"{target_base}/s?k={quote_plus(q)}&i=stripbooks"
                        prod_urls = []
                        if safe_goto_url(page, search_url):
                            dom_ordered_urls = []
                            try:
                                cards = page.locator("div.s-main-slot div[data-component-type='s-search-result'][data-asin]")
                                c_cnt = cards.count()
                                for ci in range(min(c_cnt, top_n * 3)):
                                    card = cards.nth(ci)
                                    asin_attr = clean_isbn(card.get_attribute("data-asin") or "")
                                    link_el = card.locator("h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], a.a-link-normal[href*='/dp/']").first
                                    href_u = ""
                                    if link_el.count() > 0:
                                        href_u = link_el.get_attribute("href") or ""
                                    m_u = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href_u)
                                    asin_u = m_u.group(1) if m_u else asin_attr
                                    if asin_u and len(asin_u) == 10:
                                        full_u = f"{target_base}/dp/{asin_u}"
                                        if full_u not in dom_ordered_urls:
                                            dom_ordered_urls.append(full_u)
                                    if len(dom_ordered_urls) >= top_n:
                                        break
                            except Exception:
                                dom_ordered_urls = []
                            prod_urls = extract_book_urls_from_listing_html(page.content(), target_base)
                            if dom_ordered_urls:
                                merged = list(dom_ordered_urls)
                                for u in prod_urls:
                                    if u not in merged:
                                        merged.append(u)
                                prod_urls = merged[:top_n]
                            else:
                                prod_urls = prod_urls[:top_n]

                    batch_size = 3
                    seen_keys = {
                        (
                            clean_isbn(x.get("asin") or x.get("isbn13") or x.get("isbn10") or ""),
                            clean_str(x.get("title")).lower(),
                            clean_str(x.get("binding")).lower(),
                        )
                        for x in extracted_all
                    }
                    for batch_start in range(0, len(prod_urls), batch_size):
                        batch_urls = prod_urls[batch_start:batch_start + batch_size]
                        batch_tabs = []
                        for offset, p_url in enumerate(batch_urls):
                            book_rank = batch_start + offset + 1
                            update_progress(
                                current_item=f"{q} [Tabs {batch_start+1}-{batch_start+len(batch_urls)}/{len(prod_urls)}]",
                                status_msg=f"Opening tab for Priority #{book_rank}...",
                            )
                            try:
                                tab = page.context.new_page()
                                tab.goto(p_url, wait_until="domcontentloaded", timeout=40000)
                                batch_tabs.append((book_rank, p_url, tab))
                                time.sleep(spd(random.uniform(1.2, 2.2)))
                            except Exception:
                                pass

                        batch_saved_rows: List[Dict[str, Any]] = []
                        for book_rank, p_url, tab in batch_tabs:
                            binding_rows = []
                            try:
                                tab.bring_to_front()
                                tab.wait_for_timeout(int(spd(900)))
                                html_tab = tab.content()
                                if "503 - Service Unavailable" in html_tab or "Sorry! Something went wrong!" in html_tab:
                                    safe_goto_url(tab, p_url, max_retries=3, allow_multi_tab=True)
                                if is_amazon_target:
                                    binding_rows = extract_all_visible_bindings_from_current_page(
                                        tab, target_base, target_domain, src, selected_fields,
                                        include_all_bindings=False, allow_multi_tab=True
                                    )
                                else:
                                    g_row = parse_generic_book_page(tab.content(), p_url, src)
                                    binding_rows = [g_row] if g_row else []
                            except Exception:
                                binding_rows = []
                            finally:
                                try:
                                    tab.close()
                                except Exception:
                                    pass

                            # Strict Top-1 Guarantee: if a tab returned empty, retry directly in the main page
                            if not binding_rows:
                                try:
                                    if safe_goto_url(page, p_url, max_retries=3, allow_multi_tab=False):
                                        if is_amazon_target:
                                            binding_rows = extract_all_visible_bindings_from_current_page(
                                                page, target_base, target_domain, src, selected_fields,
                                                include_all_bindings=False, allow_multi_tab=False
                                            )
                                        else:
                                            g_row = parse_generic_book_page(page.content(), p_url, src)
                                            binding_rows = [g_row] if g_row else []
                                except Exception:
                                    pass

                            if not binding_rows:
                                m_a0 = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", p_url)
                                asin0 = m_a0.group(1) if m_a0 else ""
                                binding_rows = [{
                                    "isbn13": "",
                                    "isbn10": asin0,
                                    "title": f"Book #{book_rank} (Partial/Kindle)",
                                    "author": "",
                                    "publisher": "",
                                    "pub_date": "",
                                    "binding": "Kindle / Available",
                                    "language": "",
                                    "sales_rank": "",
                                    "currency": "INR" if "amazon.in" in target_domain else "USD",
                                    "price": "",
                                    "pages": "",
                                    "weight": "",
                                    "marketplace": target_domain,
                                    "url": p_url,
                                    "source": src,
                                    "asin": asin0,
                                    "collection_url": "",
                                    "collection_count": "",
                                    "dimensions": "",
                                    "shipper": "",
                                    "seller": "",
                                    "mrp": "",
                                }]

                            seq_no = 0
                            for r in binding_rows:
                                seq_no += 1
                                r["priority"] = book_rank
                                r["sequence_no"] = seq_no
                                r["search_source"] = q
                                r["marketplace"] = target_domain
                                r["currency"] = "INR" if "amazon.in" in target_domain else "USD"
                                if not r.get("asin"):
                                    m_a = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", r.get("url", ""))
                                    r["asin"] = m_a.group(1) if m_a else (r.get("isbn10") or "")
                                dedup_k = (
                                    clean_isbn(r.get("asin") or r.get("isbn13") or r.get("isbn10") or ""),
                                    clean_str(r.get("title")).lower(),
                                    clean_str(r.get("binding")).lower(),
                                )
                                if dedup_k not in seen_keys:
                                    seen_keys.add(dedup_k)
                                    extracted_all.append(r)
                                    batch_saved_rows.append(r)

                        if batch_saved_rows:
                            save_checkpoint_rows(batch_saved_rows)
                        update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                last_http_hit = HTTP_STATS["hit"] > _hits_before and HTTP_STATS["fallback"] == _fb_before
                update_progress(completed=idx + 1)

            _flush_pending()
            close_browser_session(session)
    except Exception as e:
        try:
            _flush_pending(f"error: {e}")
        except Exception:
            pass
        update_progress(last_error=str(e), status_msg=f"Error: {e}")

    try:
        clean_profile_cache()  # browser is closed now, so cache folders are no longer locked
    except Exception:
        pass

    update_progress(
        running=False,
        current_item="Done",
        status_msg=f"✅ Completed in {b_name} — {len(extracted_all)} rows extracted.",
    )


