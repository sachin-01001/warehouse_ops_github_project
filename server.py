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
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.responses import HTMLResponse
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

app = FastAPI(title="Warehouse Ops & Universal Book Extractor Studio Backend v33")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CHECKPOINT_FILE = "progress_checkpoint.json"
PROFILE_BASE_DIR = os.path.abspath("bot_profile_v33")
USPS_TRACKING_URL = "https://tools.usps.com/tracking/"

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
    "last_error": "",
    "headless": False,
    "visibility_toggle_requested": False,
    "rows": [],
}
PROGRESS_LOCK = threading.Lock()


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


def launch_browser_session(p, browser_name: str = "edge", profile_suffix: str = "main", headless: bool = False):
    b_name = (browser_name or "edge").lower()
    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
        "--disable-dev-shm-usage",
    ]
    if not headless:
        args.append("--start-maximized")

    if b_name == "firefox":
        browser = p.firefox.launch(headless=headless)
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


def close_browser_session(session_obj):
    try:
        session_obj.close()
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
            status_msg="⏸️ CAPTCHA detected — toggle Background Browser OFF to view/solve, waiting...",
        )
        for _ in range(180):
            time.sleep(2.0)
            with PROGRESS_LOCK:
                if PROGRESS_STATE.get("visibility_toggle_requested"):
                    break
            try:
                cur_html = page.content()
                if not has_human_captcha_challenge(page, cur_html):
                    update_progress(captcha_paused=False, status_msg="✅ Challenge cleared — resuming...")
                    time.sleep(random.uniform(2.5, 4.5))
                    return
            except Exception:
                pass
        update_progress(captcha_paused=False)


def human_pace_pause(reason: str = "Pacing between searches"):
    delay = random.uniform(3.0, 6.0)
    update_progress(status_msg=f"⏳ {reason} ({delay:.1f}s)...")
    time.sleep(delay)


def safe_goto_url(page, url: str, max_retries: int = 4) -> bool:
    force_single_tab(page)
    for attempt in range(max_retries):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            status = resp.status if resp else 200
            html = page.content()

            if status == 503 or "503 - Service Unavailable" in html or "Sorry! Something went wrong!" in html:
                wait_s = random.uniform(4.0, 8.0) * (attempt + 1)
                update_progress(status_msg=f"503 Service Busy — waiting {wait_s:.1f}s ({attempt+1}/{max_retries})...")
                time.sleep(wait_s)
                continue

            wait_if_captcha_present(page)
            force_single_tab(page)
            page.wait_for_timeout(int(random.uniform(1000, 1800)))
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
    }


def extract_all_visible_bindings_from_current_page(
    page,
    base_domain: str,
    marketplace: str,
    source_tag: str,
    selected_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    force_single_tab(page)
    priority_rows: List[Dict[str, Any]] = []
    kindle_rows: List[Dict[str, Any]] = []
    seen_urls = set()

    try:
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(500)
        page.mouse.wheel(0, -1200)
        page.wait_for_timeout(300)
    except Exception:
        pass

    start_url = page.url.split("?")[0]
    html_start = page.content()
    first_parsed = parse_product_page_dom(html_start, start_url, marketplace, source_tag)
    if first_parsed:
        cls = classify_binding_priority(first_parsed.get("binding", ""))
        row_clean = apply_selected_fields_to_row(first_parsed, selected_fields)
        if cls == "priority":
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
        if cls == "skip":
            continue
        a = swatch.find("a", href=True)
        if a and ("/dp/" in a["href"] or "/gp/product/" in a["href"]):
            full = urljoin(base_domain, a["href"]).split("?")[0]
            if full in seen_urls:
                continue
            if cls == "priority" and full not in priority_urls:
                priority_urls.append(full)
            elif cls == "kindle" and full not in kindle_urls:
                kindle_urls.append(full)

    for idx_b, b_url in enumerate(priority_urls):
        seen_urls.add(b_url)
        update_progress(status_msg=f"Priority binding {idx_b+1}/{len(priority_urls)}...")
        if not safe_goto_url(page, b_url):
            continue
        parsed = parse_product_page_dom(page.content(), b_url, marketplace, source_tag)
        if parsed and classify_binding_priority(parsed.get("binding", "")) == "priority":
            priority_rows.append(apply_selected_fields_to_row(parsed, selected_fields))

    if not priority_rows and not kindle_rows and kindle_urls:
        k_url = kindle_urls[0]
        seen_urls.add(k_url)
        update_progress(status_msg="No Hardcover/Paperback/Board Book found — picking Kindle fallback...")
        if safe_goto_url(page, k_url):
            parsed = parse_product_page_dom(page.content(), k_url, marketplace, source_tag)
            if parsed and classify_binding_priority(parsed.get("binding", "")) == "kindle":
                kindle_rows.append(apply_selected_fields_to_row(parsed, selected_fields))

    final_rows = priority_rows if priority_rows else kindle_rows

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
                page, base_domain, marketplace, source_tag, selected_fields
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

    for a in soup.select(
        "h2 a[href*='/dp/'], h2 a[href*='/gp/product/'], a.a-link-normal[href*='/dp/'], a.a-link-normal[href*='/gp/product/'], a[href*='/dp/'], a[href*='/gp/product/'], a[href*='/gp/aw/d/']"
    ):
        href = a.get("href", "")
        if any(skip in href for skip in ["#customerReviews", "#productDetails", "offer-listing", "/ap/"]):
            continue
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", href)
        if m:
            asin = m.group(1)
            full = f"{base_domain}/dp/{asin}"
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
):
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
    )

    if sync_playwright is None:
        update_progress(running=False, status_msg="Playwright not installed.")
        return

    try:
        with sync_playwright() as p:
            session, page, _ = launch_browser_session(p, b_name, "extractor", headless=cur_headless)
            force_single_tab(page)

            for idx, entry in enumerate(items):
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
                    human_pace_pause(f"Pacing before item {idx+1}/{len(items)}")
                    if idx % 5 == 0:
                        brk = random.uniform(7.0, 12.0)
                        update_progress(status_msg=f"☕ Random break ({brk:.1f}s)...")
                        time.sleep(brk)

                update_progress(
                    completed=idx,
                    current_item=q,
                    status_msg=f"[{idx+1}/{len(items)}] ({item_mode}) Processing '{q}' in {b_name}...",
                )

                if item_mode == "isbn":
                    target_isbn = clean_isbn(q)
                    search_url = f"{base_domain}/s?k={quote_plus(target_isbn)}&i=stripbooks"
                    matched_item = None

                    if safe_goto_url(page, search_url):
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

                    for pg_num in range(1, pages_to_crawl + 1):
                        if not safe_goto_url(page, current_page_url):
                            break

                        for _ in range(6):
                            page.mouse.wheel(0, 1500)
                            page.wait_for_timeout(600)

                        html_now = page.content()
                        soup = BeautifulSoup(html_now, "lxml")

                        if soup.select_one("#productTitle") or soup.select_one("#ebooksProductTitle"):
                            binding_rows = extract_all_visible_bindings_from_current_page(
                                page, link_domain, link_host, src, selected_fields
                            )
                            if binding_rows:
                                extracted_all.extend(binding_rows)
                                save_checkpoint_rows(binding_rows)
                                update_progress(extracted_rows=len(extracted_all), rows=list(extracted_all))
                            break

                        book_urls = extract_book_urls_from_listing_html(html_now, link_domain)
                        book_urls = slide_and_harvest_carousel_books(page, link_domain, book_urls)

                        for b_idx, book_url in enumerate(book_urls):
                            if b_idx > 0:
                                time.sleep(random.uniform(2.0, 4.5))
                            if not safe_goto_url(page, book_url):
                                continue
                            binding_rows = extract_all_visible_bindings_from_current_page(
                                page, link_domain, link_host, src, selected_fields
                            )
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
                    if not safe_goto_url(page, search_url):
                        update_progress(completed=idx + 1)
                        continue

                    result_cards = page.locator("div[data-component-type='s-search-result']")
                    card_count = min(2, result_cards.count())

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

                update_progress(completed=idx + 1)

            close_browser_session(session)
    except Exception as e:
        update_progress(last_error=str(e), status_msg=f"Error: {e}")

    update_progress(
        running=False,
        current_item="Done",
        status_msg=f"✅ Completed in {b_name} — {len(extracted_all)} rows extracted.",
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


class VisibilityRequest(BaseModel):
    headless: bool

@app.get("/")
def root():
    w
    +ith open("index.html", "r", encoding="utf-8") as f:
     return HTMLResponse(content=f.read(), status_code=200)
@app.get("/health")
def health():
    return {"status": "ok", "version": "v33", "browser": "edge/firefox/chromium", "chrome_ready": sync_playwright is not None}


@app.post("/browser/visibility")
def set_browser_visibility(req: VisibilityRequest):
    with PROGRESS_LOCK:
        PROGRESS_STATE["headless"] = bool(req.headless)
        PROGRESS_STATE["visibility_toggle_requested"] = True
    with USPS_LOCK:
        USPS_PROGRESS["headless"] = bool(req.headless)
        USPS_PROGRESS["visibility_toggle_requested"] = True
    return {"ok": True, "headless": bool(req.headless)}


@app.post("/extract/start")
def start_extraction(req: ExtractRequest):
    if req.marketplace not in ("amazon.in", "amazon.com"):
        raise HTTPException(status_code=400, detail="Marketplace must be amazon.in or amazon.com")
    with PROGRESS_LOCK:
        if PROGRESS_STATE["running"]:
            raise HTTPException(status_code=409, detail="Extraction already running")
    t = threading.Thread(
        target=run_extraction_worker,
        args=(req.mode, req.items, req.marketplace, req.max_pages, req.headless, req.browser, req.selected_fields),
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


# ---------------- USPS SINGLE-TAB 35-ID BATCH TRACKING ENGINE ----------------
USPS_PROGRESS: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "completed": 0,
    "tabs_opened": 0,
    "status_msg": "Idle",
    "headless": False,
    "visibility_toggle_requested": False,
    "results": [],
}
USPS_LOCK = threading.Lock()


class UspsRequest(BaseModel):
    tracking_ids: List[str]
    batch_size: int = 35
    chrome_windows: int = 1
    headless: bool = False
    browser: str = "firefox"


KNOWN_USPS_STATUS_PHRASES = [
    "Delivered",
    "Held at Post Office, At Customer Request",
    "Held at Post Office",
    "Processing at USPS Facility",
    "Arrived at USPS Facility",
    "Departed USPS Facility",
    "Out for Delivery",
    "In Transit to Next Facility",
    "In Transit",
    "Accepted at USPS Origin Facility",
    "USPS in Possession of Item",
    "Shipping Label Created, USPS Awaiting Item",
    "On the Way",
    "Delivery Attempted",
    "Return to Sender",
]


def is_usps_blocked_or_challenge(html: str) -> bool:
    low = html.lower()
    return (
        "access denied" in low
        or "your request has been blocked" in low
        or "unable to process your request" in low
        or "verify you are human" in low
        or "i am human" in low
        or "captcha" in low
    )


def clear_browser_cookies_and_cache(page):
    try:
        page.context.clear_cookies()
    except Exception:
        pass
    try:
        page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    except Exception:
        pass


def extract_exact_usps_status_date_and_remarks(block_text: str) -> Dict[str, str]:
    txt = clean_str(block_text)
    if not txt:
        return {"status": "", "delivery_date": "", "remarks": ""}

    if re.search(r"\bDelivered\b", txt, re.I):
        delivery_date = ""
        m_dt = re.search(
            r"(?:Delivered[^\d]{0,45})((?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},?\s+\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
            txt,
            re.I,
        )
        if not m_dt:
            m_dt = re.search(
                r"((?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},?\s+\d{4})",
                txt,
                re.I,
            )
        if m_dt:
            delivery_date = normalize_date_ddmmyyyy(m_dt.group(1))
        return {"status": "Delivered", "delivery_date": delivery_date, "remarks": ""}

    for phrase in KNOWN_USPS_STATUS_PHRASES:
        if phrase.lower() == "delivered":
            continue
        m = re.search(rf"\b({re.escape(phrase)})\b(.*)$", txt, re.I)
        if m:
            st_label = clean_str(m.group(1))
            tail = clean_str(m.group(2))
            tail = re.sub(r"^[,\-:;]+\s*", "", tail)
            return {"status": st_label, "delivery_date": "", "remarks": tail[:220].strip()}

    return {"status": "", "delivery_date": "", "remarks": ""}


def parse_usps_html_results(html: str, batch_ids: List[str]) -> List[Dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    card_map: Dict[str, str] = {}
    for card in soup.select(".track-bar-container, .tracking-number-details, .results-wrapper, .track-container, [data-tracking-number], .col-sm-12.col-md-10"):
        c_txt = clean_str(card.get_text(" ", strip=True))
        hi_el = card.select_one(".tb-status-detail, .status-selected, .active-status, .latest-update .status, .event-status, .delivery_status")
        hi_txt = clean_str(hi_el.get_text(" ", strip=True)) if hi_el else ""
        combined_card = f"{hi_txt} | {c_txt}" if hi_txt else c_txt
        for tid in batch_ids:
            if tid in combined_card:
                card_map[tid] = combined_card

    full_text = soup.get_text(" ", strip=True)
    results: List[Dict[str, str]] = []

    for tid in batch_ids:
        block = card_map.get(tid, "")
        if not block:
            pos = full_text.find(tid)
            if pos != -1:
                block = full_text[pos : pos + 650]

        parsed = extract_exact_usps_status_date_and_remarks(block)
        results.append({
            "tracking_id": tid,
            "status": parsed["status"],
            "delivery_date": parsed["delivery_date"],
            "remarks": parsed["remarks"],
        })
    return results


def submit_usps_35_batch_in_single_tab(page, batch: List[str], url: str, clear_first: bool = False):
    force_single_tab(page)
    joined_ids = "\n".join(batch)
    if clear_first:
        clear_browser_cookies_and_cache(page)
    try:
        page.goto(USPS_TRACKING_URL, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1500)
        textarea_loc = page.locator("textarea#tLabels, textarea[name='tLabels'], textarea#tracking-input, textarea").first
        if textarea_loc.count() > 0:
            textarea_loc.click(timeout=3000)
            textarea_loc.fill(joined_ids)
            track_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Track'), a:has-text('Track')").first
            if track_btn.count() > 0:
                track_btn.click(timeout=4000)
                page.wait_for_timeout(1800)
                return
    except Exception:
        pass
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception:
        pass


def track_single_tab_35_batch(page, batch: List[str], batch_label: str, browser_name: str) -> List[Dict[str, str]]:
    url = f"https://tools.usps.com/go/TrackConfirmAction?tLabels={','.join(batch)}"
    max_refresh_attempts = 5
    max_repeat_searches = 2
    latest_parsed: List[Dict[str, str]] = []

    for rep_idx in range(max_repeat_searches + 1):
        submit_usps_35_batch_in_single_tab(page, batch, url, clear_first=(rep_idx > 0))

        for attempt in range(max_refresh_attempts):
            wait_s = random.uniform(10.0, 15.0)
            with USPS_LOCK:
                USPS_PROGRESS["status_msg"] = (
                    f"{batch_label} ({browser_name}, search {rep_idx+1}/{max_repeat_searches+1}): "
                    f"Waiting {wait_s:.1f}s & refresh {attempt+1}/{max_refresh_attempts}..."
                )
            time.sleep(wait_s)

            if attempt > 0:
                try:
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                except Exception:
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    except Exception:
                        pass

            try:
                html = page.content()
            except Exception:
                html = ""

            if is_usps_blocked_or_challenge(html):
                with USPS_LOCK:
                    USPS_PROGRESS["status_msg"] = f"⚠️ {batch_label}: USPS block/challenge — toggle Background OFF to inspect (12s)..."
                time.sleep(12.0)
                try:
                    html = page.content()
                except Exception:
                    pass

            parsed = parse_usps_html_results(html, batch)
            non_empty = sum(1 for r in parsed if r["status"])
            latest_parsed = parsed

            if non_empty == len(batch) and len(batch) > 0:
                return parsed
            if non_empty >= max(1, int(len(batch) * 0.7)) and attempt >= 1:
                return parsed

        if rep_idx < max_repeat_searches:
            with USPS_LOCK:
                USPS_PROGRESS["status_msg"] = f"↻ {batch_label}: Clearing cookies/cache & repeating search ({rep_idx+1}/{max_repeat_searches})..."
            time.sleep(random.uniform(3.0, 5.0))

    for r in latest_parsed:
        if not r["status"]:
            r["status"] = "Pending / Check Browser"
    return latest_parsed


def run_usps_single_tab_worker(ids: List[str], batch_size: int, headless: bool = False, browser_name: str = "firefox"):
    effective_batch = max(1, min(35, int(batch_size or 35)))
    chunks = [ids[i : i + effective_batch] for i in range(0, len(ids), effective_batch)]
    cur_headless = bool(headless)
    b_name = (browser_name or "firefox").lower()

    with USPS_LOCK:
        USPS_PROGRESS.update({
            "running": True,
            "total": len(ids),
            "completed": 0,
            "tabs_opened": 1,
            "headless": cur_headless,
            "visibility_toggle_requested": False,
            "status_msg": f"Launching {b_name} (1 tab, {effective_batch} IDs/batch)...",
            "results": [],
        })

    if sync_playwright is None:
        with USPS_LOCK:
            USPS_PROGRESS.update({"running": False, "status_msg": "Playwright not installed."})
        return

    all_res: List[Dict[str, str]] = []
    try:
        with sync_playwright() as p:
            session, page, _ = launch_browser_session(p, b_name, "usps", headless=cur_headless)
            force_single_tab(page)
            for b_idx, batch in enumerate(chunks):
                with USPS_LOCK:
                    if USPS_PROGRESS.get("visibility_toggle_requested"):
                        USPS_PROGRESS["visibility_toggle_requested"] = False
                        new_h = bool(USPS_PROGRESS.get("headless", cur_headless))
                        if new_h != cur_headless:
                            cur_headless = new_h
                            close_browser_session(session)
                            session, page, _ = launch_browser_session(p, b_name, "usps", headless=cur_headless)
                            force_single_tab(page)

                batch_label = f"Batch {b_idx + 1}/{len(chunks)} ({len(batch)} IDs)"
                parsed_batch = track_single_tab_35_batch(page, batch, batch_label, b_name)
                all_res.extend(parsed_batch)
                with USPS_LOCK:
                    USPS_PROGRESS.update({
                        "completed": len(all_res),
                        "tabs_opened": 1,
                        "results": list(all_res),
                        "status_msg": f"Tracked {len(all_res)} / {len(ids)} IDs in {b_name} (1 tab)...",
                    })
                if b_idx < len(chunks) - 1:
                    time.sleep(random.uniform(3.0, 6.0))
            close_browser_session(session)
    except Exception as e:
        with USPS_LOCK:
            USPS_PROGRESS.update({"status_msg": f"USPS error: {e}"})

    with USPS_LOCK:
        USPS_PROGRESS.update({
            "running": False,
            "status_msg": f"✅ Completed USPS tracking for {len(all_res)} IDs in {b_name} (1 tab).",
        })


@app.post("/usps/start")
def start_usps(req: UspsRequest):
    ids = [clean_isbn(x) for x in req.tracking_ids if clean_isbn(x)]
    if not ids:
        raise HTTPException(status_code=400, detail="No valid tracking IDs")
    with USPS_LOCK:
        if USPS_PROGRESS["running"]:
            raise HTTPException(status_code=409, detail="USPS job already running")
    t = threading.Thread(
        target=run_usps_single_tab_worker,
        args=(ids, max(1, min(35, req.batch_size)), req.headless, req.browser),
        daemon=True,
    )
    t.start()
    return {"started": True, "total": len(ids)}


@app.get("/usps/progress")
def get_usps_progress():
    with USPS_LOCK:
        return dict(USPS_PROGRESS)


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


@app.post("/files/large-upload")
async def upload_large_sheet(file: UploadFile = File(...)):
    raw_bytes = await file.read()
    size_mb = round(len(raw_bytes) / (1024 * 1024), 2)
    text = raw_bytes.decode("utf-8-sig", errors="ignore")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return {"ok": True, "filename": file.filename, "size_mb": size_mb, "row_count": max(0, len(lines) - 1)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
