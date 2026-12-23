"""worker.py - scraping logic (ISBN / Link / Title+Author / Top Search) + shared progress state.
Moved out of server.py unchanged; the only addition is the optional HTTP-first path."""
import os
import subprocess
import sys
import re
import io
import json
import time
import random
import threading
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from urllib.parse import quote_plus, urlparse, urljoin, parse_qs, urlencode, urlunparse

from bs4 import BeautifulSoup
from link_sources import find_source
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


def clean_profile_cache(suffix: str = "") -> Dict[str, Any]:
    """Delete cache-only folders from every bot profile. Skips anything locked (browser still open)."""
    import shutil
    freed = 0
    removed = 0
    for prof in profile_dirs():
        if suffix and not str(prof).endswith("_" + suffix):
            continue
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

def _new_state() -> Dict[str, Any]:
    return {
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
        "stop_requested": False,
        "rows": [],
        "failed_items": [],
        "proxy": "",
    }


# ---- multi-user jobs: every run has its own state dict; worker threads see "their" state via PROGRESS_STATE ----
import collections.abc as _abc
_tl = threading.local()            # per-thread: job_id, speed, http_first, proxy, user
JOBS: Dict[str, Dict[str, Any]] = {}   # job_id -> {"id","user","state","created","started","finished","slot","queued"}
_DEFAULT_STATE: Dict[str, Any] = _new_state()


def _cur_state() -> Dict[str, Any]:
    jid = getattr(_tl, "job_id", None)
    if jid and jid in JOBS:
        return JOBS[jid]["state"]
    return _DEFAULT_STATE


class _StateProxy(_abc.MutableMapping):
    def __getitem__(self, k): return _cur_state()[k]
    def __setitem__(self, k, v): _cur_state()[k] = v
    def __delitem__(self, k): del _cur_state()[k]
    def __iter__(self): return iter(_cur_state())
    def __len__(self): return len(_cur_state())
    def update(self, *a, **kw): _cur_state().update(*a, **kw)


PROGRESS_STATE = _StateProxy()
PROGRESS_LOCK = threading.Lock()

# Fast mode: 1.0 = original pacing (default). Lower value shortens non-critical waits only.
SPEED_FACTOR = 1.0



# ---------------- ADMIN SETTINGS (settings.json) + PROXY ROTATION ----------------
SETTINGS_FILE = "settings.json"
_SETTINGS_LOCK = threading.Lock()
_DEFAULT_SETTINGS: Dict[str, Any] = {
    "proxy_enabled": False,
    "proxies": [],            # lines: http://user:pass@host:port | host:port | host:port:user:pass | socks5://host:port
    "rotate_every": 10,       # relaunch browser with next proxy after N items (0 = only on failure)
    "rotate_on_fail": True,
    "max_parallel": 2,        # simultaneous browser jobs (others wait in queue)
    "max_items_per_job": 0,   # 0 = unlimited
}


def load_settings() -> Dict[str, Any]:
    with _SETTINGS_LOCK:
        cfg = dict(_DEFAULT_SETTINGS)
        try:
            if os.path.exists(SETTINGS_FILE):
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    cfg.update(json.load(f))
        except Exception:
            pass
        return cfg


def save_settings(new: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_settings()
    for k in _DEFAULT_SETTINGS:
        if k in new and new[k] is not None:
            cfg[k] = new[k]
    cfg["proxy_enabled"] = bool(cfg["proxy_enabled"])
    cfg["rotate_on_fail"] = bool(cfg["rotate_on_fail"])
    for k, lo, hi in (("rotate_every", 0, 1000), ("max_parallel", 1, 8), ("max_items_per_job", 0, 100000)):
        try:
            cfg[k] = max(lo, min(hi, int(cfg[k])))
        except Exception:
            cfg[k] = _DEFAULT_SETTINGS[k]
    if isinstance(cfg["proxies"], str):
        cfg["proxies"] = cfg["proxies"].splitlines()
    cfg["proxies"] = [clean_str(x) for x in cfg["proxies"] if clean_str(x) and not clean_str(x).startswith("#")]
    with _SETTINGS_LOCK:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def parse_proxy(line: str) -> Optional[Dict[str, str]]:
    """-> {'server','username','password'} (Playwright format) or None."""
    line = clean_str(line)
    if not line:
        return None
    scheme = "http"
    m = re.match(r"^(https?|socks5|socks4)://(.+)$", line, re.I)
    if m:
        scheme, line = m.group(1).lower(), m.group(2)
    user = pwd = ""
    if "@" in line:
        cred, hostport = line.rsplit("@", 1)
        user, _, pwd = cred.partition(":")
    else:
        parts = line.split(":")
        if len(parts) == 4:
            hostport, user, pwd = f"{parts[0]}:{parts[1]}", parts[2], parts[3]
        else:
            hostport = line
    if not re.match(r"^[\w.\-]+:\d{2,5}$", hostport):
        return None
    out = {"server": f"{scheme}://{hostport}"}
    if user:
        out["username"], out["password"] = user, pwd
    return out


def proxy_label(px: Optional[Dict[str, str]]) -> str:
    return "" if not px else px["server"].split("://", 1)[-1]


def proxy_url(px: Optional[Dict[str, str]]) -> str:
    if not px:
        return ""
    sch, hp = px["server"].split("://", 1)
    cred = f"{px['username']}:{px.get('password','')}@" if px.get("username") else ""
    return f"{sch}://{cred}{hp}"


_PROXY_STATE = {"idx": 0, "bad": {}}      # bad: server -> unix time until which it is skipped
_PROXY_LOCK = threading.Lock()


def next_proxy() -> Optional[Dict[str, str]]:
    cfg = load_settings()
    if not cfg["proxy_enabled"]:
        return None
    pool = [pp for pp in (parse_proxy(x) for x in cfg["proxies"]) if pp]
    if not pool:
        return None
    with _PROXY_LOCK:
        now = time.time()
        for _ in range(len(pool)):
            px = pool[_PROXY_STATE["idx"] % len(pool)]
            _PROXY_STATE["idx"] += 1
            if _PROXY_STATE["bad"].get(px["server"], 0) <= now:
                return px
        return pool[_PROXY_STATE["idx"] % len(pool)]   # all marked bad -> just rotate


def mark_proxy_bad(px: Optional[Dict[str, str]], seconds: int = 600):
    if px:
        with _PROXY_LOCK:
            _PROXY_STATE["bad"][px["server"]] = time.time() + seconds


def _speed() -> float:
    v = getattr(_tl, "speed", None)
    return SPEED_FACTOR if v is None else v


def spd(x: float) -> float:
    return x * _speed()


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


def _http_first_on() -> bool:
    return False   # v50: HTTP fast mode band
    v = getattr(_tl, "http_first", None)
    return HTTP_FIRST if v is None else bool(v)
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))
_HTTP_HEADERS = {
    "User-Agent": os.getenv("HTTP_USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
HTTP_STATS = {"hit": 0, "fallback": 0}


def http_fetch_html(url: str) -> Optional[str]:
    """Plain HTTP GET. Returns HTML only for a clean 200 page; returns None for ANY block/redirect/captcha
    so the caller falls back to the normal browser flow (which has the CAPTCHA pause/resume)."""
    if httpx is None:
        return None
    if "amazon.com" in url:      # US price/availability depends on Deliver-to ZIP -> browser flow only
        return None
    try:
        _pu = proxy_url(getattr(_tl, "proxy", None))
        try:
            _client = httpx.Client(headers=_HTTP_HEADERS, timeout=HTTP_TIMEOUT, follow_redirects=True, proxy=_pu or None)
        except TypeError:   # older httpx
            _client = httpx.Client(headers=_HTTP_HEADERS, timeout=HTTP_TIMEOUT, follow_redirects=True, proxies=_pu or None)
        with _client as c:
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



# ---------------------------------------------------------------------------
# Binding discovery that also works with the NEW slider/carousel format selector
# (old #tmmSwatches layout is still supported) + organic-only search result picking
# ---------------------------------------------------------------------------
_BINDING_ITEM_SELECTORS = (
    "#tmmSwatches .swatchElement, #tmmSwatches li, "
    "[id^='tmm-grid-swatch'], .tmm-swatch, "
    "#twister-plus-inline-twister [role='radio'], #twister-plus-inline-twister li, "
    "#twister-plus-inline-twister .a-carousel-card, "
    "#formats .a-carousel-card, [id*='tmm'] .a-carousel-card, [id*='twister'] .a-carousel-card, "
    "#mediaTabs_tabSet li, #bookformats li, [id*='tmm'] [role='radio'], [id*='tmm'] [role='tab']"
)
_ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})")


def _twister_binding_map(html: str) -> Dict[str, str]:
    """asin -> 'Hardcover' etc. from the page's embedded twister JSON (independent of slider layout)."""
    out: Dict[str, str] = {}
    for m in re.finditer(r'"dimensionValuesDisplayData"\s*:\s*(\{[^{}]*\})', html or ""):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        for asin, labels in data.items():
            if re.fullmatch(r"[A-Z0-9]{10}", str(asin)):
                txt = ", ".join(str(x) for x in labels) if isinstance(labels, list) else str(labels)
                out.setdefault(asin, txt)
    return out


def discover_binding_candidates(html: str, base_domain: str) -> List[Tuple[str, str]]:
    """[(binding_text, product_url)] from swatches, slider cards and twister JSON. Caller classifies."""
    soup = BeautifulSoup(html or "", "lxml")
    found: List[Tuple[str, str]] = []
    seen_pairs = set()

    def add(txt: str, asin_or_href: str):
        txt = clean_str(txt)
        if not txt or not asin_or_href:
            return
        m = _ASIN_RE.search(asin_or_href)
        asin = m.group(1) if m else (asin_or_href if re.fullmatch(r"[A-Z0-9]{10}", asin_or_href) else "")
        if not asin:
            return
        url = f"{base_domain}/dp/{asin}"
        if (txt, url) not in seen_pairs:
            seen_pairs.add((txt, url))
            found.append((txt, url))

    for item in soup.select(_BINDING_ITEM_SELECTORS):
        txt = clean_str(item.get_text(" ", strip=True))
        low = txt.lower()
        if not txt or "see all formats" in low or "editions" in low:
            continue
        if item.select(_BINDING_ITEM_SELECTORS):   # wrapper/container, its children are the real items
            continue
        a = item.find("a", href=True) if item.name != "a" else item
        if a is None and item.name == "a":
            a = item
        href = a.get("href", "") if a else ""
        if _ASIN_RE.search(href):
            add(txt, href)
            continue
        for attr in ("data-asin", "data-defaultasin", "data-csa-c-item-id", "data-dp-url"):
            v = (item.get(attr) or "").strip()
            if v:
                add(txt, v if _ASIN_RE.search(v) else v.upper())
                break
        else:
            inner = item.select_one("[data-asin], [data-defaultasin]")
            if inner:
                add(txt, (inner.get("data-asin") or inner.get("data-defaultasin") or "").upper())

    if not found and not getattr(_tl, "strict_english", False):
        for asin, label in _twister_binding_map(html).items():
            if not is_non_english_text(label):
                add(label, asin)
    return found


def reveal_binding_slider(page):
    """Format selector is now a horizontal slider: scroll/click it so every binding is rendered."""
    try:
        box = page.locator("#tmmSwatches, [id^='tmm-grid-swatch'], #twister-plus-inline-twister, #formats, #mediaTabs_tabSet").first
        if box.count() > 0:
            box.scroll_into_view_if_needed(timeout=1500)
    except Exception:
        pass
    for _ in range(6):
        clicked = False
        try:
            nxt = page.locator(
                "[id*='tmm'] .a-carousel-goto-nextpage:not(.a-carousel-disabled), "
                "[id*='twister'] .a-carousel-goto-nextpage:not(.a-carousel-disabled), "
                "#formats .a-carousel-goto-nextpage:not(.a-carousel-disabled), "
                "[id*='tmm'] button[aria-label*='Next' i], [id*='twister'] button[aria-label*='Next' i], "
                "[id*='tmm'] [class*='arrow-right' i], [id*='tmm'] [class*='next' i]"
            )
            for i in range(min(4, nxt.count())):
                b = nxt.nth(i)
                try:
                    if b.is_visible() and b.is_enabled():
                        b.click(timeout=1200)
                        clicked = True
                except Exception:
                    pass
        except Exception:
            pass
        if not clicked:
            break
        try:
            page.wait_for_timeout(int(spd(350)))
        except Exception:
            pass
    try:
        page.evaluate(
            "document.querySelectorAll('[id*=tmm],[id*=twister],#formats').forEach(e=>{"
            "if(e.scrollWidth>e.clientWidth){e.scrollLeft=e.scrollWidth;}})"
        )
        page.wait_for_timeout(int(spd(250)))
    except Exception:
        pass


_SPONSORED_SEL = (
    ".puis-sponsored-label-text, .s-sponsored-label-info-icon, [aria-label*='Sponsored' i], "
    "[data-component-type='sp-sponsored-result'], .AdHolder, .s-sponsored-label-text"
)


def is_sponsored_or_carousel_card(card, skip_shelves: bool = True) -> bool:
    """True for sponsored cards and for cards that live inside a horizontal carousel/widget."""
    try:
        if card.select_one(_SPONSORED_SEL):
            return True
        cls = " ".join(card.get("class", [])).lower()
        if "adholder" in cls or "sponsored" in cls:
            return True
        for sp in card.select("span, div"):
            if sp.find(True):
                continue
            if clean_str(sp.get_text()).lower() in ("sponsored", "ad", "sponsored ad"):
                return True
        for a in card.select("a[href]"):
            h = a.get("href", "")
            if "/sspa/click" in h or "sp_csd=" in h or "sp_atk=" in h:
                return True
        for par in (card.parents if skip_shelves else []):
            pc = " ".join(par.get("class", [])).lower() if hasattr(par, "get") else ""
            pt = (par.get("data-component-type") or "").lower() if hasattr(par, "get") else ""
            if "carousel" in pc or "carousel" in pt or "s-widget" in pc or "sbv" in pt:
                return True
            if par.name == "body":
                break
    except Exception:
        return False
    return False


def is_box_set_query(q: str) -> bool:
    return bool(re.search(r"\b(box(ed)?[\s\-]*set|collection|bundle|omnibus|books?\s+set|set\s+of\s+\d+)\b", q or "", re.I))


_BOOK_FORMAT_RE = re.compile(
    r"(Paperback|Mass Market Paperback|Hardcover|Board book|Kindle( Edition)?|Library Binding|Spiral[- ]bound)", re.I)


def is_book_card(card) -> bool:
    """Search card par book format (Paperback/Hardcover/...) likha ho tabhi book. DVD/saman nahi."""
    return any(_BOOK_FORMAT_RE.fullmatch(clean_str(e.get_text(" ", strip=True))) for e in card.select("a, span"))


def organic_search_urls(html: str, base_domain: str, n: int, skip_shelves: bool = False,
                        books_only: bool = False, skip_foreign: bool = True) -> List[str]:
    """Top-n non-sponsored product URLs, page order me. skip_shelves=True (box set / collection title):
    horizontal shelves chhod kar ginti aage; warna horizontal + vertical dono."""
    soup = BeautifulSoup(html or "", "lxml")
    root = soup.select_one("div.s-main-slot") or soup
    sel = "div[data-component-type='s-search-result'][data-asin]"
    if not skip_shelves:
        sel += ", .a-carousel-card"
    if not root.select_one("div[data-component-type='s-search-result']"):
        sel = "div[data-asin]:has(h2), .a-carousel-card"   # layout badla ho to
    out: List[str] = []
    foreign = set()
    for card in root.select(sel):
        if books_only and not is_book_card(card):
            continue   # book nahi: ginti me bhi nahi
        if is_sponsored_or_carousel_card(card, skip_shelves):
            continue
        a = card.select_one("h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], a[href*='/dp/']")
        m = _ASIN_RE.search(a.get("href", "") if a else "")
        holder = card if card.get("data-asin") else card.select_one("[data-asin]")
        asin = m.group(1) if m else ((holder.get("data-asin") if holder else "") or "").strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", asin):
            u = f"{base_domain}/dp/{asin}"
            if u not in out:
                out.append(u)
                _h = " ".join(h.get_text(" ", strip=True) for h in card.select("h2"))
                if skip_foreign and (is_foreign_edition(_h) or re.search(r"large[\s\-]*(print|type)", _h, re.I)):
                    foreign.add(u)
        if len(out) - len(foreign) >= n:   # foreign edition ginti me nahi
            break
    return [u for u in out if u not in foreign]


def http_extract_bindings(url: str, base_domain: str, marketplace: str, src: str, selected_fields):
    """HTTP twin of extract_all_visible_bindings_from_current_page for the COMMON case only:
    product page with Hardcover/Paperback/Board Book (+ other priority bindings via swatches).
    Returns a list of rows, or None whenever anything is unusual (blocked page, Kindle-only, box set,
    missing data) so the caller runs the normal browser flow instead."""
    html = http_fetch_html(url)
    if not html:
        return None
    start_url = url.split("?")[0]
    rows = []
    first_skipped = skip_non_english(html)
    if not first_skipped:
        try:
            first = parse_product_page_dom(html, start_url, marketplace, src)
        except Exception:
            return None
        if not _http_row_ok(first) or is_box_set_product(first.get("title", ""), html):
            return None
        cls = classify_binding_priority(first.get("binding", ""))
        if cls == "kindle":
            return None
        if cls == "priority":
            rows = [apply_selected_fields_to_row(first, selected_fields)]
    seen = {start_url}
    prio_urls = []
    for txt, full in sorted(discover_binding_candidates(html, base_domain), key=lambda c: _binding_rank(c[0])):
        full = full.split("?")[0]
        if classify_binding_priority(txt) != "priority":
            continue
        if full not in seen and full not in prio_urls:
            prio_urls.append(full)
    for u in prio_urls:
        time.sleep(spd(random.uniform(0.4, 0.9)))
        h2 = http_fetch_html(u)
        if not h2:
            return None
        if skip_non_english(h2):
            continue
        try:
            parsed = parse_product_page_dom(h2, u, marketplace, src)
        except Exception:
            return None
        if not _http_row_ok(parsed):
            return None
        rows.append(apply_selected_fields_to_row(parsed, selected_fields))
    if not rows and first_skipped and not prio_urls:
        return None   # koi aur binding HTTP page me nahi dikhi -> browser se dekho
    return rows   # [] = saari binding non-English -> book skip


def http_search_top_urls(search_url: str, base_domain: str, n: int = 2) -> List[str]:
    """First n search-result cards in DOM order (same cards the browser flow clicks). [] => use browser."""
    html = http_fetch_html(search_url)
    if not html:
        return []
    return organic_search_urls(html, base_domain, n)


def http_try_isbn(target_isbn: str, base_domain: str, marketplace: str, src: str, selected_fields):
    """HTTP-first ISBN lookup: /dp/<isbn10>. Accepts only a Hardcover/Paperback/Board Book page whose ISBN matches
    (so the binding-priority rules stay identical). Anything else -> None -> normal browser flow."""
    i10 = target_isbn if len(target_isbn) == 10 else isbn13_to_10(target_isbn)
    if not i10:
        return None
    url = f"{base_domain}/dp/{i10}"
    html = http_fetch_html(url)
    if not html:
        return None
    if skip_non_english(html):
        _tl.isbn_lang_skip = True   # ye ISBN hi non-English hai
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
    return bool(re.search(r"large[\s\-]*(print|type)", low)) or any(bad in low for bad in BLOCKED_KEYWORDS)


def is_large_print_row(row) -> bool:
    return any(re.search(r"large[\s\-]*(print|type)", clean_str(row.get(k)).lower())
               for k in ("title", "binding", "publisher"))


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


def is_english(row) -> bool:
    """Sirf English books. Language page par na mile to row rakhi jati hai."""
    lang = clean_str(row.get("language")).lower()
    if row.get("_any_lang"):   # ISBN section: language filter nahi
        return not is_large_print_row(row)
    if row.get("_skip_lang") or is_large_print_row(row):
        return False
    if is_non_english_text(row.get("title", "")) or is_non_english_text(row.get("binding", "")):
        return False
    if not lang:
        return not bool(row.get("_strict_lang") or getattr(_tl, "strict_english", False))
    return lang.startswith("english")


_FOREIGN_EDITION_RE = re.compile(
    r"\b(Spanish|German|French|Italian|Portuguese|Dutch|Japanese|Chinese|Korean|Arabic|Russian|Hindi|Polish|Turkish|Swedish)"
    r"\s+Edition\b", re.I)



_NON_ENGLISH_MARKERS_RE = re.compile(
    r"\b(german|deutsch|korean|한국어|spanish|español|french|français|chinese|中文|简体|繁体|italian|italiano|"
    r"portuguese|português|japanese|日本語|arabic|russian|hindi|polish|turkish|dutch|swedish|edition\s+française|"
    r"edición|ausgabe|edizione)\b",
    re.I,
)

def is_non_english_text(text: str) -> bool:
    t = clean_str(text)
    if not t:
        return False
    return bool(_FOREIGN_EDITION_RE.search(t) or _NON_ENGLISH_MARKERS_RE.search(t))

def is_foreign_edition(text: str) -> bool:
    """Title par hi "Spanish Edition" jaisa likha ho to page kholne/padhne ki zarurat nahi."""
    return bool(_FOREIGN_EDITION_RE.search(text or ""))


def quick_page_language(html: str) -> str:
    """Sirf page ki Language padho (poora parse karne se pehle). "" = page par nahi mili."""
    soup = BeautifulSoup(html or "", "lxml")
    el = soup.select_one("#rpi-attribute-language .rpi-attribute-value")
    if el:
        return clean_str(el.get_text(" ", strip=True))
    for row in soup.select("#detailBullets_feature_div li, [id^='productDetails'] tr, #prodDetails tr"):
        txt = clean_str(re.sub("[\u200e\u200f]", "", row.get_text(" ", strip=True)))
        m = re.match(r"Language\s*:?\s*(.+)$", txt, re.I)
        if m:
            return clean_str(m.group(1))
    return ""


def skip_non_english(html: str) -> bool:
    """True = is binding ko turant chhodo (language mili aur English nahi hai)."""
    soup = BeautifulSoup(html or "", "lxml")
    head = " ".join(e.get_text(" ", strip=True) for e in soup.select("#productTitle, #productSubtitle, #bylineInfo"))
    if is_non_english_text(head):
        _tl.skipped_lang = True
        update_progress(status_msg="Skip binding (non-English edition)")
        return True
    lang = quick_page_language(html)
    if lang and not lang.lower().startswith("english"):
        _tl.skipped_lang = True
        update_progress(status_msg=f"Skip binding (language: {lang})")
        return True
    if not lang and getattr(_tl, "strict_english", False):
        _tl.skipped_lang = True
        update_progress(status_msg="Skip binding (missing language in strict mode)")
        return True
    return False
    _tl.skipped_lang = True
    update_progress(status_msg=f"Skip binding (language: {lang})")
    return True


def _binding_rank(text: str) -> int:
    low = strip_amount_from_binding(text).lower()
    return next((i for i, p in enumerate(PRIORITY_BINDINGS) if p in low), len(PRIORITY_BINDINGS))


class _EnglishRows(list):
    def append(self, r):
        if is_english(r):
            r["working_source"] = r.get("working_source") or getattr(_tl, "working_source", "")
            super().append(r)

    def extend(self, rows):
        for r in rows:
            self.append(r)


def _stop_flag() -> bool:
    ev = getattr(_tl, "stop_event", None)   # STOP_EVENT (per job)
    return bool(ev and ev.is_set()) or bool(PROGRESS_STATE.get("stop_requested"))


def _stopped() -> bool:
    """Har step se pehle: Pause ho to yahin ruko, phir batao stop hua ya nahi."""
    while PROGRESS_STATE.get("paused") and not _stop_flag():
        time.sleep(0.5)
    return _stop_flag()


def nap(seconds: float):
    ev = getattr(_tl, "stop_event", None)
    ev.wait(seconds) if ev else time.sleep(seconds)


def _asin(url: str) -> str:
    m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", url or "")
    return m.group(1) if m else url


def apply_selected_fields_to_row(row, selected_fields):
    out = _select_fields(row, selected_fields)
    if not is_english(row):
        out["_skip_lang"] = True   # language column OFF ho tab bhi filter chale
    return out


def _select_fields(row: Dict[str, Any], selected_fields: Optional[List[str]]) -> Dict[str, Any]:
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
    args = [
        "--disable-blink-features=AutomationControlled",
        *([] if os.name == "nt" else ["--no-sandbox"]),
        "--disable-dev-shm-usage",
        # keep the persistent profile small (cookies/sessions are kept, disk cache is not)
        "--disk-cache-size=1",
        "--media-cache-size=1",
        "--disable-gpu-shader-disk-cache",
        "--disable-background-networking",
    ]
    if not headless:
        args.append("--start-maximized")
    _px = getattr(_tl, "proxy", None)
    _pxk = {"proxy": _px} if _px else {}

    if b_name == "firefox":
        browser = p.firefox.launch(headless=headless, **_pxk)
        ctx = browser.new_context(viewport={"width": 1366, "height": 840})
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            pg.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        except Exception:
            pass
        return browser, pg, False

    if b_name == "chromium":
        user_dir = f"{PROFILE_BASE_DIR}_chromium_{profile_suffix}"
        os.makedirs(user_dir, exist_ok=True)
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=user_dir,
            headless=headless,
            args=args,
            viewport={"width": 1366, "height": 840},
            **_pxk,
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
            args=args,
            viewport={"width": 1366, "height": 840},
            **_pxk,
        )
        if executable_path:
            kwargs["executable_path"] = executable_path
        ctx = p.chromium.launch_persistent_context(**kwargs)
    except Exception:
        fallback_kwargs = dict(
            user_data_dir=user_dir,
            headless=headless,
            args=args,
            viewport={"width": 1366, "height": 840},
            **_pxk,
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


def _launch_with_recovery(p, browser_name, profile_suffix, headless):
    """Browser missing -> install; profile lock -> lock hatao, phir nayi profile."""
    b = (browser_name or "edge").lower()
    for attempt in range(3):
        suffix = profile_suffix if attempt < 2 else f"{profile_suffix}_r{int(time.time())}"
        try:
            return _launch_browser_session_raw(p, b, suffix, headless)
        except Exception as e:
            msg = str(e)
            update_progress(last_error=msg, status_msg=f"{b} launch retry {attempt+1}/3...")
            if attempt == 2:
                raise RuntimeError(f"{b} launch fail: {msg.splitlines()[0][:200] if msg else e}")
            if "Executable doesn't exist" in msg:
                target = "firefox" if b == "firefox" else "chromium"
                update_progress(status_msg=f"{target} install ho raha hai (kuch minute)...")
                subprocess.run([sys.executable, "-m", "playwright", "install", target], timeout=900)
            elif b != "firefox":
                folder = f"{PROFILE_BASE_DIR}_{b if b == 'chromium' else 'edge'}_{suffix}"
                for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
                    try:
                        os.remove(os.path.join(folder, name))
                    except OSError:
                        pass


def launch_browser_session(p, browser_name: str = "edge", profile_suffix: str = "main", headless: bool = False):
    """Original launcher + (Turbo only) block images/fonts/media so pages load faster."""
    session, pg, flag = _launch_with_recovery(p, browser_name, profile_suffix, headless)
    if _speed() < 1.0:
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




US_DELIVERY_ZIP = "10001"   # hard-coded default Deliver-to ZIP for amazon.com (price/availability depend on it)


def us_zip() -> str:
    z = str(getattr(_tl, "us_zip", "") or "").strip()
    return z if re.fullmatch(r"\d{5}", z) else US_DELIVERY_ZIP


def _deliver_to(page) -> str:
    try:
        return clean_str(page.locator("#glow-ingress-block, #nav-global-location-popover-link").first.inner_text(timeout=4000))
    except Exception:
        return ""


def ensure_us_location(page, domain_or_url: str = "") -> bool:
    """amazon.com par Deliver-to = us_zip(). Set na ho to status me warning."""
    if "amazon.com" not in (domain_or_url or ""):
        return False
    zip_code = us_zip()
    try:
        if "amazon.com" not in (page.url or ""):
            safe_goto_url(page, "https://www.amazon.com")
        for _ in range(3):
            if zip_code in _deliver_to(page):
                return True
            if _stopped():
                return False
            set_amazon_com_pincode(page, zip_code)
            page.reload(wait_until="domcontentloaded", timeout=30000)
            if zip_code in _deliver_to(page):
                return True
    except Exception as e:
        update_progress(last_error=str(e))
    update_progress(status_msg=f"⚠ US ZIP {zip_code} set nahi hua — price/currency check karein")
    return False


def set_amazon_com_pincode(page, pincode: str):
    try:
        page.locator("#nav-global-location-popover-link, #glow-ingress-block").first.click(timeout=5000)
        box = page.locator("#GLUXZipUpdateInput").first
        box.wait_for(state="visible", timeout=8000)
        box.fill(pincode)
        page.locator("#GLUXZipUpdate input[type='submit'], #GLUXZipUpdate button, #GLUXZipUpdate").first.click(timeout=4000)
        page.wait_for_timeout(2000)
    except Exception:
        pass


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
        _tl.deadline = None   # aap solve kar rahe ho: time limit nahi
        update_progress(
            captcha_paused=True,
            captcha_confirmed_resume=False,
            status_msg="⏸️ CAPTCHA / I am human detected — solve CAPTCHA and click 'OK — Resume Working' to continue...",
        )
        while True:
            time.sleep(1.5)
            with PROGRESS_LOCK:
                user_ok = bool(PROGRESS_STATE.get("captcha_confirmed_resume"))
                if PROGRESS_STATE.get("stop_requested"):
                    PROGRESS_STATE["captcha_paused"] = False
                    return
                if PROGRESS_STATE.get("visibility_toggle_requested"):
                    # Keep captcha_paused True so user can solve in visible browser
                    break
            try:
                cur_html = page.content()
                cleared = not has_human_captcha_challenge(page, cur_html)
                if user_ok or cleared:
                    # Wait briefly if user clicked OK but page is still reloading
                    update_progress(
                        captcha_paused=False,
                        captcha_confirmed_resume=False,
                        status_msg="✅ CAPTCHA solved / OK confirmed — resuming working...",
                    )
                    time.sleep(random.uniform(2.0, 3.5))
                    return
            except Exception:
                if user_ok:
                    update_progress(
                        captcha_paused=False,
                        captcha_confirmed_resume=False,
                        status_msg="✅ OK confirmed — resuming working...",
                    )
                    return


def human_pace_pause(reason: str = "Pacing between searches"):
    delay = spd(random.uniform(3.0, 6.0))
    update_progress(status_msg=f"⏳ {reason} ({delay:.1f}s)...")
    nap(delay)


def _book_timer(on: bool = True):
    _tl.deadline = time.time() + BOOK_LIMIT if on else None


def safe_goto_url(page, url: str, max_retries: int = 2, allow_multi_tab: bool = False) -> bool:
    if page.is_closed():
        raise RuntimeError("Browser band ho gaya")
    if getattr(_tl, "deadline", None) and time.time() > _tl.deadline:
        update_progress(status_msg=f"Book par {BOOK_LIMIT} sec ho gaye, aage badh raha hoon")
        return False
    if not allow_multi_tab:
        force_single_tab(page)
    for attempt in range(max_retries):
        if _stopped():
            return False
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            status = resp.status if resp else 200
            html = page.content()

            if status == 503 or "503 - Service Unavailable" in html or "Sorry! Something went wrong!" in html:
                wait_s = random.uniform(3.5, 6.5) * (attempt + 1)
                update_progress(status_msg=f"503 Service Busy — waiting {wait_s:.1f}s ({attempt+1}/{max_retries})...")
                nap(wait_s)
                continue

            dismiss_location_modal(page)
            wait_if_captcha_present(page)
            if not allow_multi_tab:
                force_single_tab(page)
            page.wait_for_timeout(int(spd(random.uniform(700, 1300))))
            return True
        except Exception as e:
            update_progress(last_error=str(e), status_msg=f"Retry {attempt+1}/{max_retries} — page load fail: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
            nap(random.uniform(3.0, 6.0))
    return False



# ---------------------------------------------------------------------------
# Fallbacks for pages WITHOUT a normal buy box (no price block / "Currently unavailable"):
#  - binding is read from "Format ... <binding>", detail bullets ("Paperback : 320 pages"), subtitle, <title>
#  - price is read from the format card / slider card, "other sellers"/"from" lines, embedded JSON, MRP
# ---------------------------------------------------------------------------
_BIND_WORD_RE = (r"(Mass Market Paperback|Perfect Paperback|Hardcover|Paperback|Board book|Spiral-bound|"
                 r"Library Binding|Flexibound|Leather Bound|Loose Leaf|Kindle Edition|Kindle)")
_PRICE_TOKEN_RE = re.compile(r"(?:₹|Rs\.?|\$|£|€)\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?")


def _norm_binding_word(w: str) -> str:
    w = clean_str(w)
    if w.lower() == "board book":
        return "Board Book"
    if w.lower() == "kindle":
        return "Kindle Edition"
    return w.title() if w.islower() else w


def binding_fallback(soup: BeautifulSoup, url: str = "") -> str:
    """Binding word for pages where the usual format widgets are missing."""
    m_cur = _ASIN_RE.search(url or "")
    cur_asin = m_cur.group(1) if m_cur else ""
    # 1) selected / current-asin format card (old swatch or new slider)
    for sel in ("#tmmSwatches .swatchElement.selected", "[id^='tmm-grid-swatch'].a-button-selected",
                "[id*='tmm'] .a-button-selected", "[id*='tmm'] [aria-checked='true']",
                "[id*='twister'] [aria-checked='true']", "[id*='tmm'] [aria-selected='true']"):
        el = soup.select_one(sel)
        if el:
            m = re.search(_BIND_WORD_RE, el.get_text(" ", strip=True), re.I)
            if m:
                return _norm_binding_word(m.group(1))
    # 2) "Format: Paperback" / "Format Paperback" text near the title
    scope = soup.select_one("#ppd") or soup.select_one("#centerCol") or soup.select_one("#dp-container") or soup
    txt = clean_str(scope.get_text(" ", strip=True))[:30000]
    m = re.search(r"\bFormat\b\s*[:\-–]?\s*" + _BIND_WORD_RE, txt, re.I)
    if m:
        return _norm_binding_word(m.group(1))
    # 3) detail bullets: "Paperback : 320 pages"
    for li in soup.select("#detailBullets_feature_div li, #productDetailsTable li, #detailBulletsWrapper_feature_div li"):
        t = re.sub(r"[\u200e\u200f\u200b]", "", clean_str(li.get_text(" ", strip=True)))
        m = re.match(r"^" + _BIND_WORD_RE + r"\s*:\s*[0-9]", t, re.I)
        if m:
            return _norm_binding_word(m.group(1))
    for tr in soup.select("#productDetails_detailBullets_sections1 tr, #productDetails_techSpec_section_1 tr"):
        th = tr.find("th")
        if th:
            k = re.sub(r"[\u200e\u200f\u200b]", "", clean_str(th.get_text()))
            m = re.fullmatch(_BIND_WORD_RE, k, re.I)
            if m:
                return _norm_binding_word(m.group(1))
    # 4) subtitle / byline / page <title>
    for sel in ("#productSubtitle", "#bylineInfo", "title"):
        el = soup.select_one(sel)
        if el:
            m = re.search(_BIND_WORD_RE, el.get_text(" ", strip=True), re.I)
            if m:
                return _norm_binding_word(m.group(1))
    # 5) embedded twister JSON for the current ASIN
    if cur_asin:
        lab = _twister_binding_map(str(soup)).get(cur_asin, "")
        m = re.search(_BIND_WORD_RE, lab, re.I)
        if m:
            return _norm_binding_word(m.group(1))
    return ""


def price_fallback(soup: BeautifulSoup, html: str, url: str, binding_label: str, marketplace: str, mrp: str = "") -> str:
    """Raw price text (with currency symbol when known) when #corePrice / buy-box price is missing."""
    def tok(t: str) -> str:
        m = _PRICE_TOKEN_RE.search(t or "")
        return m.group(0) if m else ""

    m_cur = _ASIN_RE.search(url or "")
    cur_asin = m_cur.group(1) if m_cur else ""
    blabel = (binding_label or "").lower()

    # a) selected format card, b) card of current ASIN, c) card whose text names this binding
    for sel in ("#tmmSwatches .swatchElement.selected", "[id^='tmm-grid-swatch'].a-button-selected",
                "[id*='tmm'] .a-button-selected", "[id*='tmm'] [aria-checked='true']", "[id*='twister'] [aria-checked='true']"):
        el = soup.select_one(sel)
        if el and tok(el.get_text(" ", strip=True)):
            return tok(el.get_text(" ", strip=True))
    base = "https://www." + (urlparse(url).netloc.replace("www.", "") or marketplace)
    cands = discover_binding_candidates(html, base)
    for txt, u in cands:
        if cur_asin and cur_asin in u and tok(txt):
            return tok(txt)
    if blabel:
        for txt, u in cands:
            if blabel in txt.lower() and tok(txt):
                return tok(txt)

    scope = soup.select_one("#ppd") or soup.select_one("#centerCol") or soup
    # d) "other sellers" / used+new accordions / offer widgets / old price ids
    for sel in ("#aod-price-0 .a-offscreen", "#newAccordionRow .a-offscreen", "#newAccordionRow_0 .a-offscreen",
                "#usedAccordionRow .a-offscreen", "#olpLinkWidget_feature_div", "#mbc .a-color-price",
                "#price_inside_buybox", "#price", "#priceblock_dealprice", "#priceblock_saleprice",
                "#buyNew_noncbb", "#sellerProfileTriggerId"):
        for el in (soup.select(sel) if sel != "#sellerProfileTriggerId" else []):
            t = tok(el.get_text(" ", strip=True))
            if t:
                return t
    # e) text such as "New from ₹299.00" / "from $12.99" / "Other sellers on Amazon ₹299"
    body = clean_str(scope.get_text(" ", strip=True))
    m = re.search(r"(?:New\s+from|Buy\s+new|from|Other\s+sellers?[^₹$£€]{0,40})\s*((?:₹|Rs\.?|\$|£|€)\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?)", body, re.I)
    if m:
        return clean_str(m.group(1))
    # f) any visible current-price (not struck-through list price) inside the product block
    for el in scope.select(".a-price:not(.a-text-price) .a-offscreen"):
        t = tok(el.get_text())
        if t:
            return t
    # g) embedded JSON
    m = re.search(r'"displayPrice"\s*:\s*"([^"]*[0-9][^"]*)"', html or "")
    if m and tok(m.group(1)):
        return tok(m.group(1))
    m = re.search(r'"priceAmount"\s*:\s*([0-9]+(?:\.[0-9]+)?)', html or "")
    if m:
        return m.group(1)
    # h) last resort: MRP / list price
    if mrp:
        return str(mrp)
    for el in scope.select(".a-text-price .a-offscreen, #listPrice, .basisPrice .a-offscreen"):
        t = tok(el.get_text())
        if t:
            return t
    return ""


def buy_box_price_el(soup: BeautifulSoup):
    """Buy box ka current price. Naye layout me .a-offscreen khali hota hai, tab whole+fraction jodo."""
    for box in ("#corePriceDisplay_desktop_feature_div .priceToPay", "#corePrice_feature_div .a-price:not(.a-text-price)",
                "#apex_desktop .apexPriceToPay", "#apex_desktop .priceToPay", "#newAccordionRow_0 .a-price:not(.a-text-price)",
                "#buybox .a-price:not(.a-text-price)"):
        el = soup.select_one(box)
        if not el:
            continue
        off = el.select_one(".a-offscreen")
        if off and re.search(r"\d", off.get_text()):
            return off
        whole, frac = el.select_one(".a-price-whole"), el.select_one(".a-price-fraction")
        if whole:
            sym = el.select_one(".a-price-symbol")
            num = re.sub(r"[^\d,]", "", whole.get_text()) + ("." + frac.get_text().strip() if frac else "")
            tag = soup.new_tag("span")
            tag.string = (sym.get_text().strip() if sym else "") + num
            return tag
    return None


def parse_product_page_dom(html: str, url: str, marketplace: str, source_tag: str = "") -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "lxml")

    title_el = soup.select_one("#productTitle") or soup.select_one("#ebooksProductTitle")
    title = clean_str(title_el.get_text()) if title_el else ""
    if not title and soup.select_one("#dp, #dp-container, #centerCol, #bylineInfo, #detailBullets_feature_div"):
        el = soup.select_one("#title span, #title, [data-hook='product-title'], meta[property='og:title'], meta[name='title']")
        title = clean_str(el.get("content") or el.get_text()) if el else ""
    if not title:
        return None

    authors = []
    for a in soup.select("#bylineInfo .author a.a-link-normal, #bylineInfo a.contributorNameID, #bylineInfo .contributorNameID"):
        name = clean_str(a.get_text())
        if name and name.lower() not in {"visit amazon's", "search results", "follow the author"} and name not in authors:
            authors.append(name)
    if not authors:
        authors = list(dict.fromkeys(clean_str(a.get_text()) for a in soup.select("#centerCol .author a, span.author a") if clean_str(a.get_text())))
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
        sel2 = soup.select_one(
            "[id^='tmm-grid-swatch'].a-button-selected, [id*='tmm'] .a-button-selected, "
            "[id*='tmm'] [aria-checked='true'], [id*='twister'] [aria-checked='true'], "
            "[id*='tmm'] [aria-selected='true'], .swatchElement.selected"
        )
        if sel2:
            binding_raw = clean_str(sel2.get_text(" ", strip=True))
    if not binding_raw:
        m_cur = _ASIN_RE.search(url or "")
        if m_cur:
            binding_raw = _twister_binding_map(html).get(m_cur.group(1), "")
    if not binding_raw:
        subtitle_el = soup.select_one("#productSubtitle")
        binding_raw = clean_str(subtitle_el.get_text(" ", strip=True)) if subtitle_el else ""

    if not binding_raw:
        binding_raw = binding_fallback(soup, url)      # no buy box / no format widget -> read "Format ... <binding>"

    if is_large_print_or_blocked(binding_raw) or is_large_print_or_blocked(title):
        _tl.skipped_lang = True   # jaan-boojh kar skip: retry / partial row nahi
        return None

    binding_clean = detect_binding_label(binding_raw, title)
    if not binding_clean:
        return None

    price_el = buy_box_price_el(soup) or (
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

    if not price_info["price"]:
        _raw_fb = price_fallback(soup, html, url, binding_clean, marketplace, mrp)
        if _raw_fb:
            _pi = parse_price_and_currency(_raw_fb, marketplace)
            if _pi["price"]:
                price_info = _pi

    if is_large_print_row({"publisher": publisher}):
        _tl.skipped_lang = True
        return None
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
    """Fallback metadata extractor for non-Amazon publisher / vendor book links."""
    soup = BeautifulSoup(html, "lxml")
    title = ""
    og_t = soup.select_one("meta[property='og:title']")
    if og_t and og_t.get("content"):
        title = clean_str(og_t["content"])
    if not title and soup.select_one("h1"):
        title = clean_str(soup.select_one("h1").get_text(" ", strip=True))
    if not title and soup.title:
        title = clean_str(soup.title.get_text(" ", strip=True))
    if not title:
        return None
    full_txt = clean_str(soup.get_text(" ", strip=True))
    m_i13 = re.search(r"\b(97[89][\d\-]{10,16})\b", full_txt)
    isbn13 = re.sub(r"[^0-9]", "", m_i13.group(1))[:13] if m_i13 else ""
    m_dim = re.search(r"Dimensions\s*[:\-]\s*([0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?\s*x\s*[0-9]+(?:\.[0-9]+)?(?:\s*(?:inches|in|cm|mm))?)", full_txt, re.I)
    dimensions = clean_str(m_dim.group(1)) if m_dim else ""
    m_price = re.search(r"(?:₹|\$|£|€|INR|USD)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", full_txt)
    price = m_price.group(1).replace(",", "") if m_price else ""
    host = urlparse(url).netloc.lower()
    currency = "INR" if ("₹" in full_txt[:3000] or ".in" in host) else "USD"
    return {
        "isbn13": isbn13,
        "isbn10": isbn13_to_10(isbn13) if len(isbn13) == 13 else "",
        "title": title,
        "author": "",
        "publisher": host,
        "pub_date": "",
        "binding": "Paperback",
        "language": "",
        "sales_rank": "",
        "currency": currency,
        "price": price,
        "pages": "",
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
    on_row=None,
    expand_box_set: bool = False,
    allow_kindle: bool = False,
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
    reveal_binding_slider(page)
    html_start = page.content()
    # 1) language pehle: English nahi to is binding ka data nahi, seedha agli binding
    first_skipped = skip_non_english(html_start)
    first_parsed = None if first_skipped else parse_product_page_dom(html_start, start_url, marketplace, source_tag)
    if first_parsed and not is_english(first_parsed):
        _tl.skipped_lang = True
        first_parsed, first_skipped = None, True
    if first_parsed:
        cls = classify_binding_priority(first_parsed.get("binding", ""))
        row_clean = apply_selected_fields_to_row(first_parsed, selected_fields)
        if cls == "priority" or include_all_bindings:
            priority_rows.append(row_clean)
            if on_row:
                on_row(row_clean)
        elif cls == "kindle":
            kindle_rows.append(row_clean)
    seen_urls.add(start_url)

    priority_urls: List[str] = []
    kindle_urls: List[str] = []
    for txt, full in sorted(discover_binding_candidates(html_start, base_domain), key=lambda c: _binding_rank(c[0])):
        full = full.split("?")[0]
        cls = classify_binding_priority(txt)
        if cls == "skip" and not include_all_bindings:
            continue
        if full in seen_urls or _asin(full) == _asin(start_url):
            continue   # current binding dobara mat kholo
        if cls == "priority" and full not in priority_urls:
            priority_urls.append(full)
        elif (cls == "kindle" or include_all_bindings) and full not in kindle_urls:
            kindle_urls.append(full)

    for idx_b, b_url in enumerate(priority_urls):
        if _stopped():
            break
        seen_urls.add(b_url)
        update_progress(status_msg=f"Priority binding {idx_b+1}/{len(priority_urls)}...")
        if not safe_goto_url(page, b_url, allow_multi_tab=allow_multi_tab):
            continue
        html_b = page.content()
        if skip_non_english(html_b):
            continue
        parsed = parse_product_page_dom(html_b, b_url, marketplace, source_tag)
        if parsed and is_english(parsed):
            priority_rows.append(apply_selected_fields_to_row(parsed, selected_fields))
            if on_row:
                on_row(priority_rows[-1])

    if include_all_bindings:
        for k_url in kindle_urls:
            if k_url in seen_urls:
                continue
            seen_urls.add(k_url)
            if safe_goto_url(page, k_url, allow_multi_tab=allow_multi_tab):
                html_k = page.content()
                if skip_non_english(html_k):
                    continue
                parsed = parse_product_page_dom(html_k, k_url, marketplace, source_tag)
                if parsed and is_english(parsed):
                    kindle_rows.append(apply_selected_fields_to_row(parsed, selected_fields))
        final_rows = priority_rows + kindle_rows
    else:
        if not priority_rows and not kindle_rows:
            for k_url in (kindle_urls if allow_kindle else []):
                if _stopped():
                    break
                seen_urls.add(k_url)
                update_progress(status_msg="No Hardcover/Paperback/Board Book found — picking Kindle fallback...")
                if not safe_goto_url(page, k_url, allow_multi_tab=allow_multi_tab):
                    continue
                html_k = page.content()
                if skip_non_english(html_k):
                    continue
                parsed = parse_product_page_dom(html_k, k_url, marketplace, source_tag)
                if parsed and is_english(parsed):
                    kindle_rows.append(apply_selected_fields_to_row(parsed, selected_fields))
                    break
        final_rows = priority_rows if priority_rows else kindle_rows

    box_title = first_parsed["title"] if first_parsed else ""
    if expand_box_set and is_box_set_product(box_title, html_start):
        book_links = extract_box_set_individual_book_urls(html_start, base_domain, start_url)
        for bk_idx, bk_url in enumerate(book_links):
            if _stopped():
                break
            if bk_url in seen_urls:
                continue
            seen_urls.add(bk_url)
            update_progress(status_msg=f"Box set book {bk_idx+1}/{len(book_links)}...")
            _book_timer()
            if not safe_goto_url(page, bk_url):
                continue
            bk_rows = extract_all_visible_bindings_from_current_page(
                page, base_domain, marketplace, source_tag, selected_fields, include_all_bindings=include_all_bindings, allow_multi_tab=allow_multi_tab, on_row=on_row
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


def is_bestseller_url(u: str) -> bool:
    return bool(re.search(r"/(gp/)?(best-?sellers|zgbs)\b|/zgbs/|/gp/bestsellers", u or "", re.I))


def _done_asins_of(entry) -> set:
    return set(a for a in str(entry.get("skip_asins") or "").split(",") if a)


MAX_SLIDES = 5   # ek slider par "Next" zyada se zyada itni baar
_CAROUSEL_SEL = "div.a-carousel-container"
_NEXT_SEL = "a.a-carousel-goto-nextpage, [class*='carousel'] button[aria-label*='Next' i]"


def fixed_page_links(html: str, base_domain: str) -> List[str]:
    """Page/slider ke book links, sponsored aur header/footer/history hata kar. ASIN se unique."""
    soup = BeautifulSoup(html or "", "lxml")
    for el in soup.select("header, #navbar, #nav-belt, #navFooter, footer, #rhf, .AdHolder, "
                          "[data-component-type='sp-sponsored-result'], [class*='sponsored' i]"):
        el.decompose()
    out, seen = [], set()
    for a in soup.select("a[href*='/dp/'], a[href*='/gp/product/']"):
        href = a.get("href", "")
        m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", href)
        if m and "/sspa/" not in href and m.group(1) not in seen:
            seen.add(m.group(1))
            out.append(f"{base_domain}/dp/{m.group(1)}")
    return out


def harvest_sliders(page, base_domain: str, foreign: Optional[set] = None) -> List[str]:
    """Har slider ko max MAX_SLIDES baar aage badhao. Koi nayi book na aaye (loop) to turant agla slider."""
    import link_binding
    found: Dict[str, None] = {}
    try:
        boxes = page.locator(_CAROUSEL_SEL)
        total = min(boxes.count(), 60)
    except Exception:
        return []
    for i in range(total):
        if _stopped():
            break
        try:
            box = boxes.nth(i)
            box.scroll_into_view_if_needed(timeout=3000)
            inner = box.inner_html(timeout=3000)
            mine = set(fixed_page_links(inner, base_domain))
            if foreign is not None:
                foreign.update(link_binding.foreign_hint_asins(inner))
            found.update(dict.fromkeys(sorted(mine)))
            for _ in range(MAX_SLIDES):
                nxt = box.locator(_NEXT_SEL).first
                if not nxt.count() or not nxt.is_visible():
                    break
                nxt.click(timeout=2000)
                page.wait_for_timeout(int(spd(900)))
                inner = box.inner_html(timeout=3000)
                now = fixed_page_links(inner, base_domain)
                if foreign is not None:
                    foreign.update(link_binding.foreign_hint_asins(inner))
                new = [u for u in now if u not in mine]
                if not new:
                    break   # wahi books dobara = slider ghoom gaya
                mine.update(new)
                found.update(dict.fromkeys(new))
        except Exception:
            continue   # kharab slider par atakna nahi
    return list(found)


def scroll_whole_page(page):
    """Neeche tak scroll (lazy load). Height badalna band = ruk jao; max 25 baar."""
    last = -1
    for _ in range(25):
        try:
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(int(spd(500)))
            at = page.evaluate("() => [document.body.scrollHeight, window.scrollY + window.innerHeight]")
        except Exception:
            return
        if at[0] == last and at[1] >= at[0] - 50:
            return
        last = at[0]


def fixed_source_page_url(source: Dict[str, Any], page_no: int) -> str:
    if page_no <= 1:
        return source["url"]
    key = "pg" if source["type"] == "best" else "page"
    return source["url"] + ("&" if "?" in source["url"] else "?") + f"{key}={page_no}"


def run_fixed_link_source(page, source, done_asins, selected_fields, add_rows):
    """Excel wale fixed source: books jama karo (slider pehle, phir baaki), har book ek hi baar."""
    import link_binding
    base, mkt = "https://www.amazon.com", "amazon.com"
    foreign: set = set()   # listing par hi "French Edition" jaisa dikha -> kholna nahi
    seen = set(done_asins)
    number = 0
    for page_no in range(1, source["pages"] + 1):
        _book_timer(False)
        if _stopped() or not safe_goto_url(page, fixed_source_page_url(source, page_no)):
            break
        scroll_whole_page(page)
        foreign.update(link_binding.foreign_hint_asins(page.content()))
        if source["type"] == "search":
            urls = organic_search_urls(page.content(), base, 100, books_only=True)
        elif source["type"] == "best":
            grid = BeautifulSoup(page.content(), "lxml").select("#gridItemRoot")
            urls = fixed_page_links("".join(map(str, grid)), base)
        else:
            urls = harvest_sliders(page, base, foreign)
            urls += [u for u in fixed_page_links(page.content(), base) if u not in urls]
        todo = [u for u in urls if _asin(u) not in seen]
        if not todo:
            break
        for i, book_url in enumerate(todo, start=1):
            if _stopped():
                return number
            if _asin(book_url) in seen:
                continue   # is book ki doosri binding se ho chuki
            seen.add(_asin(book_url))
            if _asin(book_url) in foreign or is_learned_skip(book_url):
                continue
            _tl.skipped_lang = False
            update_progress(current_item=f"{source['name']} [page {page_no}: book {i}/{len(todo)}]")
            _book_timer()
            try:
                if not safe_goto_url(page, book_url):
                    continue
                rows, family = link_binding.extract_link_book(page, book_url, source["name"])
                seen.update(family)   # isi book ki doosri binding listing me ho to dobara nahi
                learn_skip(book_url, rows)
            except Exception as exc:
                if page.is_closed():
                    raise
                update_progress(status_msg=f"Book chhodi (error): {exc}")
                continue
            rows = [r for r in rows if r.get("asin") not in done_asins]   # Hard Refresh: row dobara nahi
            if rows:
                number += 1
                for r in rows:
                    seen.add(r.get("asin") or _asin(r.get("url", "")))
                    r = apply_selected_fields_to_row(r, selected_fields)
                    r.pop("_skip_lang", None)
                    r["_any_lang"] = True
                    r.update(priority=number, search_source=source["name"], marketplace=mkt, currency="USD")
                    add_rows([r])
            time.sleep(spd(random.uniform(1.0, 2.0)))
    return number


def build_page_url(current_url: str, next_page_num: int, soup: BeautifulSoup, base_domain: str) -> Optional[str]:
    next_el = soup.select_one("a.s-pagination-next:not(.s-pagination-disabled), li.a-last:not(.a-disabled) a, a[aria-label*='Next']")
    if next_el and next_el.get("href"):
        href = next_el["href"]
        if href and not href.startswith("javascript"):
            return urljoin(base_domain, href)

    parsed = urlparse(current_url)
    qs = parse_qs(parsed.query)
    if is_bestseller_url(current_url):
        if next_page_num > 2:      # Amazon bestseller list = 2 page (Top 100)
            return None
        qs["pg"] = [str(next_page_num)]   # bestseller "page" nahi, "pg" samajhta hai
    else:
        qs["page"] = [str(next_page_num)]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def checkpoint_path(user: str = "") -> str:
    user = re.sub(r"[^A-Za-z0-9_-]", "", user or getattr(_tl, "user", "") or "")
    return f"progress_checkpoint_{user}.json" if user and user != "main" else CHECKPOINT_FILE


def _own_profile() -> str:
    slot = getattr(_tl, "slot", 0)
    return "extractor" if not slot else f"extractor_{slot}"


BOOK_LIMIT = 90
CACHE_EVERY = 30   # itni books/items ke baad browser restart + cache saaf
_CKPT_LOCK = threading.Lock()


def save_checkpoint_rows(new_rows):
    with _CKPT_LOCK:   # parallel jobs ek hi file likhte hain
        _write_checkpoint(new_rows)


def _write_checkpoint(new_rows: List[Dict[str, Any]]):
    if not new_rows:
        return
    try:
        existing = []
        path = checkpoint_path()
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        existing.extend(r for r in new_rows if is_english(r))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def should_relaunch_for_visibility() -> Optional[bool]:
    with PROGRESS_LOCK:
        if PROGRESS_STATE.get("visibility_toggle_requested"):
            PROGRESS_STATE["visibility_toggle_requested"] = False
            return bool(PROGRESS_STATE.get("headless", False))
    return None


# ---- Auto learning (Link + Top N): jo book non-English nikli use yaad rakho, agli baar mat kholo ----
LEARN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "learned_skips.json")
LEARN_DAYS = 30
_LEARN_LOCK = threading.Lock()


def _learned() -> Dict[str, float]:
    try:
        with open(LEARN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if time.time() - v < LEARN_DAYS * 86400}
    except Exception:
        return {}


def is_learned_skip(url: str) -> bool:
    return _asin(url) in _learned()


def learn_skip(url: str, rows) -> None:
    """Sirf tab yaad rakho jab language ki wajah se kuch nahi mila (load fail / timeout nahi)."""
    deadline = getattr(_tl, "deadline", None)
    if rows or not _asin(url) or not getattr(_tl, "skipped_lang", False) or _stopped() or (deadline and time.time() > deadline):
        return
    with _LEARN_LOCK:
        data = _learned()
        data[_asin(url)] = time.time()
        try:
            with open(LEARN_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception:
            pass


def title_author_match(query: str, page_text: str) -> bool:
    """Query (title + author) ke kam se kam 80% shabd page ke title/author me hone chahiye."""
    skip = {"a", "an", "the", "of", "and", "by"}
    want = set(re.findall(r"\w+", query.lower())) - skip
    have = set(re.findall(r"\w+", page_text.lower()))
    return bool(want) and len(want & have) >= 0.8 * len(want)


def run_extraction_worker(
    mode: str,
    items: List[Dict[str, str]],
    marketplace: str,
    max_pages: int = 1,
    headless: bool = False,
    browser_name: str = "edge",
    selected_fields: Optional[List[str]] = None,
):
    base_domain = f"https://www.{marketplace}"
    extracted_all: List[Dict[str, Any]] = _EnglishRows()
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
        clean_profile_cache(_own_profile())  # start every run from a small profile
    except Exception:
        pass

    _cfg = load_settings()
    _cap = int(_cfg.get("max_items_per_job") or 0)
    if _cap and len(items) > _cap:
        items = items[:_cap]
        update_progress(total=len(items), status_msg=f"Admin limit: sirf pehle {_cap} items chalenge.")
    _tl.proxy = next_proxy()
    update_progress(proxy=proxy_label(_tl.proxy))
    _slot = getattr(_tl, "slot", 0)
    _psuffix = "extractor" if not _slot else f"extractor_{_slot}"
    _since_launch = 0
    _need_rotate = False

    try:
        with sync_playwright() as p:
            session, page, _ = launch_browser_session(p, b_name, _psuffix, headless=cur_headless)
            force_single_tab(page)

            last_http_hit = False
            failed_list: List[Dict[str, Any]] = []
            _pending = {"entry": None, "before": 0}

            def _flush_pending(reason: str = "no rows found"):
                ent = _pending["entry"]
                if ent is not None and len(extracted_all) == _pending["before"] and not getattr(_tl, "skipped_lang", False):
                    failed_list.append({**{k: ent.get(k) for k in ("mode", "query", "source", "top_n", "max_pages") if ent.get(k) is not None}, "reason": reason})
                    update_progress(failed_items=list(failed_list))
                _pending["entry"] = None

            _zip_ready = False
            for idx, entry in enumerate(items):
                _n_fail0 = len(failed_list)
                _flush_pending()
                _tl.skipped_lang = False
                if len(failed_list) > _n_fail0 and _tl.proxy and load_settings().get("rotate_on_fail"):
                    _need_rotate = True     # last item found nothing -> maybe this IP is throttled
                if _stopped():
                    update_progress(status_msg="⏹ Admin/user ne job stop kiya.")
                    break
                toggled_to = should_relaunch_for_visibility()
                _rot_every = int(load_settings().get("rotate_every") or 0)
                _do_rotate = bool(_tl.proxy or load_settings().get("proxy_enabled")) and (
                    (_rot_every and _since_launch >= _rot_every) or _need_rotate)
                _trim = idx > 0 and idx % CACHE_EVERY == 0
                if (toggled_to is not None and toggled_to != cur_headless) or _do_rotate or _trim:
                    if toggled_to is not None:
                        cur_headless = toggled_to
                    if _do_rotate:
                        if _need_rotate:
                            mark_proxy_bad(_tl.proxy)
                        _tl.proxy = next_proxy()
                        update_progress(proxy=proxy_label(_tl.proxy), status_msg=f"🔁 Proxy rotate: {proxy_label(_tl.proxy) or 'direct'}")
                    close_browser_session(session)
                    clean_profile_cache(_own_profile())
                    session, page, _ = launch_browser_session(p, b_name, _psuffix, headless=cur_headless)
                    force_single_tab(page)
                    _zip_ready = False
                    _since_launch = 0
                    _need_rotate = False
                _since_launch += 1

                item_mode = clean_str(entry.get("mode", "")) or mode
                q = clean_str(entry.get("query", ""))
                src = clean_str(entry.get("source", ""))
                item_pages = int(entry.get("max_pages") or max_pages or 1)
                if not q:
                    update_progress(completed=idx + 1)
                    continue
                _dom = urlparse(q).netloc.lower() if q.lower().startswith(("http://", "https://")) else marketplace
                if "amazon.com" in _dom and not _zip_ready:
                    update_progress(status_msg=f"Amazon.com Deliver-to ZIP {us_zip()} set ho raha hai...")
                    _zip_ready = ensure_us_location(page, _dom)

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

                try:
                    if item_mode == "isbn":
                        _tl.strict_english = False
                        target_isbn = clean_isbn(q)
                        search_url = f"{base_domain}/s?k={quote_plus(target_isbn)}&i=stripbooks"
                        matched_item = None
                        _book_timer()
                        if safe_goto_url(page, search_url):
                            top = organic_search_urls(page.content(), base_domain, 1, True, skip_foreign=False)
                            if top and safe_goto_url(page, top[0]):
                                reveal_binding_slider(page)
                                html0 = page.content()
                                others = [u for t, u in discover_binding_candidates(html0, base_domain)
                                          if not is_large_print_or_blocked(t) and "kindle" not in t.lower()]
                                for u in dict.fromkeys([top[0]] + [x.split("?")[0] for x in others]):
                                    if u != top[0] and (_stopped() or _asin(u) == _asin(top[0]) or not safe_goto_url(page, u)):
                                        continue
                                    got = parse_product_page_dom(page.content(), u, marketplace, src)
                                    if got and not is_large_print_row(got) and isbns_match(target_isbn, got["isbn10"], got["isbn13"], got["isbn10"]):
                                        matched_item = got
                                        break
                        if not _stopped():
                            row = apply_selected_fields_to_row(
                                matched_item or make_not_found_row(target_isbn, marketplace, src, search_url), selected_fields)
                            row.pop("_skip_lang", None)
                            row["_any_lang"] = True
                            extracted_all.append(row)
                            save_checkpoint_rows([row])
                            update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                    elif item_mode == "link" and find_source(q):
                        _tl.strict_english = True
                        def _add_fixed(rows):
                            for r in rows:
                                r["asin"] = r.get("asin") or _asin(r.get("url", ""))
                                r["sequence_no"] = len(extracted_all) + 1
                                extracted_all.append(r)
                                save_checkpoint_rows([r])
                            update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                        run_fixed_link_source(page, find_source(q), _done_asins_of(entry), selected_fields, _add_fixed)

                    elif item_mode == "link":
                        failed_list.append({"mode": "link", "query": q, "reason": "Sirf dropdown wale fixed sources chalte hain"})
                        update_progress(failed_items=list(failed_list))
                        _pending["entry"] = None

                    elif item_mode == "title_author":
                        _tl.strict_english = True
                        search_url = f"{base_domain}/s?k={quote_plus(q)}&i=stripbooks"
                        rows = []
                        _book_timer()
                        if safe_goto_url(page, search_url):
                            top = organic_search_urls(page.content(), base_domain, 1, True, books_only=True)
                            if top and safe_goto_url(page, top[0]):
                                soup = BeautifulSoup(page.content(), "lxml")
                                seen_text = " ".join(e.get_text(" ", strip=True) for e in soup.select("#productTitle, #bylineInfo"))
                                if title_author_match(q, seen_text):
                                    rows = extract_all_visible_bindings_from_current_page(
                                        page, base_domain, marketplace, src, selected_fields, expand_box_set=True)
                        if not rows and not _stopped():
                            nf = apply_selected_fields_to_row(make_not_found_row("", marketplace, src, search_url), selected_fields)
                            nf["title"] = f"Not Found: {q}"
                            rows = [nf]
                        extracted_all.extend(rows)
                        save_checkpoint_rows(rows)
                        update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                    elif item_mode == "top_search":
                        _tl.strict_english = True
                        top_n = max(1, min(50, int(entry.get("top_n") or 5)))
                        is_link = q.lower().startswith(("http://", "https://"))
                        target_domain = urlparse(q).netloc.lower() if is_link else marketplace
                        target_base = f"https://www.{target_domain}" if not target_domain.startswith("www.") else f"https://{target_domain}"
                        is_amazon_target = "amazon." in target_domain

                        if is_amazon_target and "amazon.com" in target_domain:
                            safe_goto_url(page, target_base)
                            ensure_us_location(page, target_domain)

                        if is_link:
                            prod_urls = [q.split("?")[0]]
                        else:
                            search_url = f"{target_base}/s?k={quote_plus(q)}"   # normal browser jaisa (All category)
                            prod_urls = []
                            if safe_goto_url(page, search_url):
                                try:
                                    for _ in range(3):   # lazy results load on scroll
                                        page.mouse.wheel(0, 1500)
                                        page.wait_for_timeout(int(spd(350)))
                                except Exception:
                                    pass
                                html_s = page.content()
                                # ORGANIC only: sponsored cards + horizontal carousels (3rd-5th position) are skipped,
                                # counting continues until top_n real results are collected
                                prod_urls = organic_search_urls(html_s, target_base, 60, True,
                                                                books_only=is_amazon_target)   # poora page (spare books)
                                if not prod_urls and not is_amazon_target:
                                    prod_urls = extract_book_urls_from_listing_html(html_s, target_base)

                        def _key(x):
                            return (clean_isbn(x.get("asin") or x.get("isbn13") or x.get("isbn10") or ""),
                                    clean_str(x.get("title")).lower(), clean_str(x.get("binding")).lower())
                        seen_keys = {_key(x) for x in extracted_all}

                        start_book = int(entry.get("start_book") or 1)
                        counted = start_book - 1   # sirf English books ginti me
                        done_asins = _done_asins_of(entry) if start_book > 1 else set()
                        update_progress(done_books=counted, book_total=top_n)

                        def _books():   # page ki books khatam ho aur ginti baaki ho to agla search page
                            tried = set()
                            for u in prod_urls:
                                tried.add(u)
                                yield u
                            for page_no in range(2, 6):
                                if is_link or not is_amazon_target or _stopped():
                                    return
                                _book_timer(False)
                                if not safe_goto_url(page, f"{search_url}&page={page_no}"):
                                    return
                                more = organic_search_urls(page.content(), target_base, 60, True, books_only=True)
                                more = [u for u in more if u not in tried]
                                if not more:
                                    return
                                for u in more:
                                    tried.add(u)
                                    yield u

                        opened = 0
                        books = _books()
                        while counted < top_n and not _stopped():
                            p_url = next(books, None)
                            if p_url is None:
                                break
                            if _asin(p_url) and _asin(p_url) in done_asins:
                                continue   # Hard Refresh: ho chuki book dobara nahi
                            if not is_link and is_learned_skip(p_url):
                                continue
                            opened += 1
                            book_rank = counted + 1
                            update_progress(current_item=f"{q} [Book {book_rank}/{top_n}]",
                                            status_msg=f"Book #{book_rank} khol raha hoon...")
                            seq = [0]

                            def _add(r):   # har binding milte hi table + checkpoint me
                                r["marketplace"] = target_domain
                                r["currency"] = "INR" if "amazon.in" in target_domain else "USD"
                                r["asin"] = r.get("asin") or _asin(r.get("url", ""))
                                if not is_english(r) or _key(r) in seen_keys:
                                    return
                                seen_keys.add(_key(r))
                                seq[0] += 1
                                r.update(priority=book_rank, sequence_no=seq[0], search_source=q)
                                extracted_all.append(r)
                                save_checkpoint_rows([r])
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))

                            _tl.skipped_lang = False
                            binding_rows = []
                            for _try in range(2):
                                _book_timer()
                                try:
                                    if safe_goto_url(page, p_url):
                                        if is_amazon_target:
                                            binding_rows = extract_all_visible_bindings_from_current_page(
                                                page, target_base, target_domain, src, selected_fields, on_row=_add,
                                                expand_box_set=False, allow_kindle=False)   # Top N: sirf yahi book + uski bindings
                                        else:
                                            g_row = parse_generic_book_page(page.content(), p_url, src)
                                            binding_rows = [g_row] if g_row else []
                                except Exception as e:
                                    update_progress(last_error=str(e))
                                if binding_rows or seq[0] or _tl.skipped_lang or _stopped():
                                    break
                            if not (binding_rows or seq[0] or _tl.skipped_lang or _stopped()):
                                failed_list.append({"mode": "top_search", "query": p_url, "top_n": 1, "source": src, "reason": "page read nahi hua"})
                                update_progress(failed_items=list(failed_list))
                            for r in binding_rows:
                                _add(r)
                            if not seq[0]:
                                learn_skip(p_url, binding_rows)
                            if seq[0]:   # naya English data mila tabhi ginti; warna agli book yahi number legi
                                counted += 1
                                if not _stopped():
                                    update_progress(done_books=counted)
                            if opened % CACHE_EVERY == 0 and counted < top_n and not _stopped():
                                close_browser_session(session)
                                clean_profile_cache(_own_profile())
                                session, page, _ = launch_browser_session(p, b_name, _psuffix, headless=cur_headless)
                                force_single_tab(page)
                                ensure_us_location(page, target_domain)

                except Exception as e:
                    failed_list.append({**(_pending["entry"] or {}), "reason": f"error: {str(e)[:100]}"})
                    _pending["entry"] = None
                    update_progress(failed_items=list(failed_list), last_error=str(e))
                    try:
                        close_browser_session(session)
                    except Exception:
                        pass
                    session, page, _ = launch_browser_session(p, b_name, _psuffix, headless=cur_headless)
                    force_single_tab(page)
                    _zip_ready = False
                _book_timer(False)

                last_http_hit = HTTP_STATS["hit"] > _hits_before and HTTP_STATS["fallback"] == _fb_before
                if not _stopped():
                    update_progress(completed=idx + 1, done_books=0, book_total=0)

            _flush_pending()
            close_browser_session(session)
    except Exception as e:
        try:
            _flush_pending(f"error: {e}")
        except Exception:
            pass
        update_progress(last_error=str(e), status_msg=f"Error: {e}")

    try:
        clean_profile_cache(_own_profile())  # browser is closed now, so cache folders are no longer locked
    except Exception:
        pass

    update_progress(
        running=False,
        current_item="Done",
        status_msg=f"✅ Completed in {b_name} — {len(extracted_all)} rows extracted.",
    )


