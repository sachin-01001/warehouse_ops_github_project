import os
import re
import json
import time
import random
import asyncio
import base64
from io import BytesIO
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from playwright.async_api import async_playwright, Page, BrowserContext

app = FastAPI(title="Local Amazon Book Extractor Helper (v13)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent
CHECKPOINT_FILE = Path(__file__).resolve().parent / "progress_checkpoint.json"

LIVE_STATE: Dict[str, Any] = {
    "running": False,
    "stage": "Idle",
    "done": 0,
    "total": 0,
    "current_item": "",
    "new_rows": [],
}


def set_live_progress(stage: str, done: int, total: int, current_item: str = "", running: bool = True, extra_rows: Optional[List[Dict[str, Any]]] = None):
    LIVE_STATE["running"] = running
    LIVE_STATE["stage"] = stage
    LIVE_STATE["done"] = done
    LIVE_STATE["total"] = total
    LIVE_STATE["current_item"] = current_item
    if extra_rows:
        LIVE_STATE["new_rows"].extend(extra_rows)


def reset_live_progress(stage: str, total: int, current_item: str = ""):
    LIVE_STATE["running"] = True
    LIVE_STATE["stage"] = stage
    LIVE_STATE["done"] = 0
    LIVE_STATE["total"] = total
    LIVE_STATE["current_item"] = current_item
    LIVE_STATE["new_rows"] = []


def finish_live_progress(stage: str = "Completed"):
    LIVE_STATE["running"] = False
    LIVE_STATE["stage"] = stage
    if LIVE_STATE["total"] > 0:
        LIVE_STATE["done"] = LIVE_STATE["total"]


def load_checkpoint() -> Dict[str, Any]:
    if CHECKPOINT_FILE.exists():
        try:
            data = json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("completed_keys", [])
                data.setdefault("rows", [])
                return data
        except Exception:
            pass
    return {"completed_keys": [], "rows": []}


def save_checkpoint_atomic(cp: Dict[str, Any]):
    tmp_path = CHECKPOINT_FILE.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(cp, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, CHECKPOINT_FILE)


def record_item_in_checkpoint(cp: Dict[str, Any], item_key: str, new_rows: List[Dict[str, Any]]):
    completed = set(cp.get("completed_keys", []))
    if item_key not in completed:
        completed.add(item_key)
        cp["completed_keys"] = list(completed)
    cp.setdefault("rows", []).extend(new_rows)
    save_checkpoint_atomic(cp)


class IsbnRequest(BaseModel):
    isbns: List[str]
    domain: str = "amazon.in"
    browser_channel: str = "chrome"
    max_pages: int = 3
    resume: bool = False


class TitleAuthorEntry(BaseModel):
    title: str
    author: Optional[str] = ""


class TitleAuthorRequest(BaseModel):
    items: List[TitleAuthorEntry]
    domain: str = "amazon.in"
    browser_channel: str = "chrome"
    max_pages: int = 3
    resume: bool = False


class LinkRequest(BaseModel):
    links: List[str]
    domain: str = "amazon.in"
    site_mode: str = "auto"
    browser_channel: str = "chrome"
    max_pages: int = 3
    resume: bool = False


class PdfBookItem(BaseModel):
    source: Optional[str] = ""
    sourceInput: Optional[str] = ""
    isbn: Optional[str] = ""
    title: Optional[str] = ""
    author: Optional[str] = ""
    binding: Optional[str] = ""
    publisher: Optional[str] = ""
    weight: Optional[str] = ""
    pubDate: Optional[str] = ""
    currency: Optional[str] = ""
    price: Optional[str] = ""
    salesRank: Optional[str] = ""
    site: Optional[str] = ""


class EnrichPdfRequest(BaseModel):
    books: List[PdfBookItem]
    domain: str = "amazon.in"
    browser_channel: str = "chrome"
    max_pages: int = 3
    resume: bool = False


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/api/live-progress")
async def live_progress():
    snapshot = dict(LIVE_STATE)
    snapshot["new_rows"] = list(LIVE_STATE.get("new_rows", []))
    LIVE_STATE["new_rows"] = []
    return snapshot


@app.get("/api/checkpoint-status")
async def checkpoint_status():
    cp = load_checkpoint()
    return {
        "exists": CHECKPOINT_FILE.exists(),
        "completed_count": len(cp.get("completed_keys", [])),
        "rows_count": len(cp.get("rows", [])),
    }


@app.post("/api/reset-checkpoint")
async def reset_checkpoint():
    if CHECKPOINT_FILE.exists():
        CHECKPOINT_FILE.unlink()
    return {"status": "reset"}


def clean_isbn(val: str) -> str:
    return re.sub(r"[^0-9Xx]", "", val or "").upper()


def extract_amazon_domain_from_url(url: str, fallback_domain: str = "amazon.in") -> str:
    try:
        host = (urlparse(url).netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if "amazon." in host:
            return host
    except Exception:
        pass
    return fallback_domain


def resolve_target_domain_for_link(url: str, site_mode: str, fallback_domain: str) -> str:
    mode = (site_mode or "auto").lower().strip()
    if mode in ("amazon.in", "amazon.com"):
        return mode
    return extract_amazon_domain_from_url(url, fallback_domain)


def parse_price_and_currency(raw_price: str, domain: str):
    if not raw_price:
        return ("INR" if "amazon.in" in domain else "USD", "")
    text = raw_price.strip()
    currency = "INR" if ("₹" in text or "amazon.in" in domain) else "USD"
    if "$" in text:
        currency = "USD"
    elif "£" in text:
        currency = "GBP"
    elif "€" in text:
        currency = "EUR"
    num_match = re.search(r"[0-9][0-9,]*\.?[0-9]*", text)
    return currency, (num_match.group(0) if num_match else text)


async def human_delay(min_sec: float = 2.0, max_sec: float = 5.5):
    delay = random.uniform(min_sec, max_sec)
    await asyncio.sleep(delay)


async def is_blocked_or_captcha(page: Page) -> bool:
    try:
        title = (await page.title()).lower()
        body_text = (await page.evaluate("() => document.body ? document.body.innerText.slice(0, 2500).toLowerCase() : ''"))
        markers = [
            "enter the characters you see below",
            "sorry! something went wrong",
            "automated access",
            "robot check",
            "captcha",
            "503 - service unavailable",
            "service unavailable",
            "click the button below to continue shopping",
        ]
        if any(m in title or m in body_text for m in markers):
            return True
        captcha_form = await page.query_selector("form[action*='validateCaptcha'], input[name='amzn']")
        return captcha_form is not None
    except Exception:
        return False


async def wait_for_manual_captcha_resolution(page: Page, max_wait_sec: int = 180) -> bool:
    if not await is_blocked_or_captcha(page):
        return True
    print("\n[ACTION REQUIRED] Amazon CAPTCHA / 503 block detected in the browser window!")
    print("[ACTION REQUIRED] Please solve the CAPTCHA or reload/continue in the open browser window. Waiting up to 3 minutes...")
    start = time.monotonic()
    while (time.monotonic() - start) < max_wait_sec:
        await asyncio.sleep(2.5)
        if not await is_blocked_or_captcha(page):
            print("[RESUMED] Block cleared! Continuing extraction after a short human pause...")
            await human_delay(2.5, 5.0)
            return True
    print("[TIMEOUT] CAPTCHA was not solved within timeout.")
    return False


async def safe_goto(page: Page, url: str, retries: int = 4) -> bool:
    for attempt in range(1, retries + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await human_delay(2.0, 5.0)
            if await is_blocked_or_captcha(page):
                resolved = await wait_for_manual_captcha_resolution(page)
                if resolved:
                    return True
                cooldown = random.uniform(5.0, 9.0)
                print(f"[RETRY {attempt}/{retries}] Taking {cooldown:.1f}s cooldown break...")
                await asyncio.sleep(cooldown)
                continue
            return True
        except Exception as e:
            cooldown = random.uniform(3.0, 7.0) * min(attempt, 3)
            print(f"[NETWORK/RETRY {attempt}/{retries}] {str(e)[:80]} -> sleeping {cooldown:.1f}s")
            await asyncio.sleep(cooldown)
    return False


async def open_real_browser(pw, browser_channel: str, domain: str) -> Tuple[Optional[Any], BrowserContext, bool]:
    profile_dir = Path.home() / ".book_extractor_real_profile" / browser_channel
    profile_dir.mkdir(parents=True, exist_ok=True)
    locale = "en-IN" if "amazon.in" in domain else "en-US"

    launch_args = [
        "--disable-blink-features=AutomationControlled",
        "--start-maximized",
    ]

    try:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            channel=browser_channel,
            headless=False,
            locale=locale,
            args=launch_args,
        )
        return None, context, True
    except Exception as e1:
        fallback_channel = "msedge" if browser_channel == "chrome" else "chrome"
        print(f"[INFO] Could not launch channel '{browser_channel}' ({str(e1)[:60]}), trying '{fallback_channel}'...")
        try:
            context = await pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                channel=fallback_channel,
                headless=False,
                locale=locale,
                args=launch_args,
            )
            return None, context, True
        except Exception as e2:
            print(f"[WARN] Persistent real browser fallback to bundled Chromium: {str(e2)[:60]}")
            browser = await pw.chromium.launch(headless=False, args=launch_args)
            context = await browser.new_context(locale=locale)
            return browser, context, False


async def close_real_browser(browser, context, is_persistent: bool):
    try:
        await context.close()
    except Exception:
        pass
    if browser and not is_persistent:
        try:
            await browser.close()
        except Exception:
            pass



def format_weight_number(raw_weight: str) -> str:
    """Return weight as a number only: grams as .290 style, kg as 1.360 style."""
    if not raw_weight:
        return ""
    s = re.sub(r"[\u200e\u200f]", "", str(raw_weight)).strip().lower()
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", s)
    if not m:
        return ""
    val = float(m.group(1))
    if val <= 0:
        return ""

    if re.search(r"\b(?:kg|kgs|kilogram|kilograms)\b", s):
        kg_val = val
    elif re.search(r"\b(?:g|gm|gms|gram|grams)\b", s):
        kg_val = val / 1000.0
    elif re.search(r"\b(?:lb|lbs|pound|pounds)\b", s):
        kg_val = val * 0.45359237
    elif re.search(r"\b(?:oz|ounce|ounces)\b", s):
        kg_val = val * 0.0283495231
    else:
        kg_val = val / 1000.0 if val >= 20 else val

    formatted = f"{kg_val:.3f}"
    if formatted.startswith("0.") and kg_val < 1.0:
        return formatted[1:]
    return formatted


def format_pub_date_ddmmyyyy(raw_date: str) -> str:
    """Format publication date into dd.mm.yyyy."""
    if not raw_date:
        return ""
    s = re.sub(r"[\u200e\u200f]", "", str(raw_date)).strip()
    s = re.sub(r"\b(published|publication date|publisher)\b[:\s-]*", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", s, flags=re.IGNORECASE)

    # Already dd.mm.yyyy or dd/mm/yyyy or dd-mm-yyyy
    m_dmy = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", s)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if 1 <= d <= 31 and 1 <= mo <= 12:
            return f"{d:02d}.{mo:02d}.{y:04d}"

    # yyyy-mm-dd or yyyy/mm/dd
    m_ymd = re.match(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})$", s)
    if m_ymd:
        y, mo, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        if 1 <= d <= 31 and 1 <= mo <= 12:
            return f"{d:02d}.{mo:02d}.{y:04d}"

    # Month name formats (e.g. "15 August 2023", "August 15, 2023", "Aug 15, 2023", "August 2023")
    fmts = [
        "%d %B %Y", "%d %b %Y",
        "%B %d, %Y", "%b %d, %Y",
        "%B %d %Y", "%b %d %Y",
        "%d-%b-%Y", "%d-%B-%Y",
    ]
    clean_s = re.sub(r"[,]+", ",", s).strip(" ,")
    for fmt in fmts:
        try:
            dt = datetime.strptime(clean_s, fmt)
            return dt.strftime("%d.%m.%Y")
        except ValueError:
            continue

    # Month + Year only -> default day 01
    for m_fmt in ["%B %Y", "%b %Y"]:
        try:
            dt = datetime.strptime(clean_s, m_fmt)
            return f"01.{dt.month:02d}.{dt.year:04d}"
        except ValueError:
            continue

    return s


def format_sales_rank_number(raw_rank: str) -> str:
    """Return sales rank digits only (no #, no commas, no text)."""
    if not raw_rank:
        return ""
    s = re.sub(r"[\u200e\u200f]", "", str(raw_rank)).strip()
    s = s.split("(")[0].strip()
    m = re.search(r"#?\s*([0-9][0-9,]*)", s)
    if not m:
        return ""
    return m.group(1).replace(",", "").strip()



ALLOWED_BINDINGS_KEYWORDS = ("kindle", "paperback", "hardcover", "hard cover")
BLOCKED_BINDING_OR_EDITION_KEYWORDS = (
    "large print",
    "large type",
    "audio",
    "audiobook",
    "cd",
    "mp3",
    "dvd",
    "blu-ray",
    "board book",
    "spiral",
    "calendar",
    "sheet music",
    "journal",
    "notebook",
)


def is_large_print_text(text: str) -> bool:
    t = re.sub(r"\s+", " ", (text or "")).strip().lower()
    if not t:
        return False
    return ("large print" in t) or ("large type" in t)


def normalize_and_filter_binding(binding_raw: str, page_context_text: str = "") -> Optional[str]:
    """
    Returns normalized binding ('Kindle', 'Paperback', 'Hardcover') if allowed and NOT Large Print.
    Returns None if binding should be skipped (e.g., Large Print, CD, Audio, etc.).
    """
    b_clean = re.sub(r"\s+", " ", (binding_raw or "")).strip()
    b_lower = b_clean.lower()
    ctx_lower = re.sub(r"\s+", " ", (page_context_text or "")).strip().lower()

    if is_large_print_text(b_lower) or is_large_print_text(ctx_lower):
        return None

    for blk in BLOCKED_BINDING_OR_EDITION_KEYWORDS:
        if blk != "large print" and blk != "large type" and blk in b_lower:
            return None

    if "kindle" in b_lower:
        return "Kindle"
    if "paperback" in b_lower or "paper back" in b_lower:
        return "Paperback"
    if "hardcover" in b_lower or "hard cover" in b_lower:
        return "Hardcover"

    return None


async def extract_sales_rank_from_page(page: Page) -> str:
    try:
        rank_text = await page.evaluate("""() => {
            const detailBullets = document.querySelector('#detailBullets_feature_div');
            if (detailBullets) {
                const items = detailBullets.querySelectorAll('li');
                for (const li of items) {
                    const txt = (li.innerText || '').replace(/\s+/g, ' ').trim();
                    if (/best sellers rank/i.test(txt)) {
                        const afterColon = txt.includes(':') ? txt.split(':').slice(1).join(':').trim() : txt.replace(/best sellers rank/i, '').trim();
                        return afterColon.split('(')[0].trim();
                    }
                }
            }
            const tables = document.querySelectorAll('#productDetails_detailBullets_sections1 tr, #productDetails_techSpec_section_1 tr, table.a-keyvalue tr');
            for (const tr of tables) {
                const txt = (tr.innerText || '').replace(/\s+/g, ' ').trim();
                if (/best sellers rank/i.test(txt)) {
                    const parts = txt.split(/best sellers rank/i);
                    const val = (parts[1] || txt).replace(/^[:\s]+/, '').trim();
                    return val.split('(')[0].trim();
                }
            }
            const body = (document.body && document.body.innerText) ? document.body.innerText : '';
            const m = body.match(/Best Sellers Rank[:\s]+([^\n(]+)/i);
            return m ? m[1].trim() : '';
        }""")
        return (rank_text or "").strip()
    except Exception:
        return ""


async def extract_product_page_details(page: Page, domain: str, source_label: str) -> Dict[str, Any]:
    active_domain = extract_amazon_domain_from_url(page.url, domain)
    data = {
        "source": source_label,
        "isbn": "",
        "title": "",
        "author": "",
        "binding": "",
        "publisher": "",
        "weight": "",
        "pubDate": "",
        "currency": "INR" if "amazon.in" in active_domain else "USD",
        "price": "",
        "salesRank": "",
        "site": active_domain,
    }

    title_el = await page.query_selector("#productTitle")
    if title_el:
        data["title"] = (await title_el.inner_text()).strip()

    author_els = await page.query_selector_all("#bylineInfo .author a.a-link-normal, #bylineInfo a.contributorNameID")
    if author_els:
        authors = []
        for a in author_els:
            txt = (await a.inner_text()).strip()
            if txt and txt not in authors:
                authors.append(txt)
        data["author"] = ", ".join(authors)

    binding_candidates = []
    for b_sel in [
        "#tmmSwatches .swatchElement.selected .slot-title",
        "#tmmSwatches .a-button-selected .a-button-text",
        "#productSubtitle",
        "#bookDescription_feature_div",
    ]:
        el = await page.query_selector(b_sel)
        if el:
            txt_val = re.sub(r"\s+", " ", (await el.inner_text() or "")).strip()
            if txt_val:
                binding_candidates.append(txt_val)

    raw_binding_str = binding_candidates[0] if binding_candidates else ""
    page_edition_hint = " ".join(binding_candidates[:2])
    if is_large_print_text(raw_binding_str) or is_large_print_text(page_edition_hint):
        data["binding"] = "Large Print (Skipped)"
        data["_skip_binding"] = True
    else:
        norm_b = normalize_and_filter_binding(raw_binding_str, page_edition_hint)
        if not norm_b:
            data["binding"] = raw_binding_str.split("–")[0].strip() if raw_binding_str else ""
            data["_skip_binding"] = True
        else:
            data["binding"] = norm_b
            data["_skip_binding"] = False

    price_el = await page.query_selector(
        "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen, "
        "#corePrice_feature_div .a-price .a-offscreen, "
        "#tmmSwatches .swatchElement.selected .slot-price span, "
        "#priceblock_ourprice, #price"
    )
    if price_el:
        raw_p = (await price_el.inner_text()).strip()
        curr, pr = parse_price_and_currency(raw_p, active_domain)
        data["currency"] = curr
        data["price"] = pr

    detail_rows = await page.query_selector_all("#detailBullets_feature_div li, #productDetails_detailBullets_sections1 tr")
    isbn13 = ""
    isbn10 = ""
    for row in detail_rows:
        txt = re.sub(r"\s+", " ", (await row.inner_text())).strip()
        lower = txt.lower()
        if "isbn-13" in lower:
            m = re.search(r"97[89][- ]?[0-9]{10}", txt)
            if m:
                isbn13 = clean_isbn(m.group(0))
        elif "isbn-10" in lower:
            m = re.search(r"\b[0-9]{9}[0-9Xx]\b", txt)
            if m:
                isbn10 = clean_isbn(m.group(0))
        elif "publisher" in lower:
            parts = txt.split(":", 1)
            val = parts[1].strip() if len(parts) > 1 else txt.replace("Publisher", "").strip()
            date_m = re.search(r"\(([^)]+)\)", val)
            if date_m and not data["pubDate"]:
                data["pubDate"] = date_m.group(1).strip()
            data["publisher"] = re.sub(r"\([^)]*\)", "", val).strip()
        elif "publication date" in lower:
            parts = txt.split(":", 1)
            data["pubDate"] = parts[1].strip() if len(parts) > 1 else txt
        elif "item weight" in lower or "weight" in lower:
            parts = txt.split(":", 1)
            data["weight"] = parts[1].strip() if len(parts) > 1 else txt
        elif "best sellers rank" in lower or "bestsellers rank" in lower:
            parts = txt.split(":", 1)
            rank_val = parts[1].strip() if len(parts) > 1 else txt
            data["salesRank"] = rank_val.split("(")[0].strip()

    if not data["salesRank"]:
        data["salesRank"] = await extract_sales_rank_from_page(page)

    data["weight"] = format_weight_number(data["weight"])
    data["pubDate"] = format_pub_date_ddmmyyyy(data["pubDate"])
    data["salesRank"] = format_sales_rank_number(data["salesRank"])
    data["isbn"] = isbn13 or isbn10
    return data


async def collect_all_binding_urls(page: Page, domain: str) -> List[str]:
    active_domain = extract_amazon_domain_from_url(page.url, domain)
    base_url = f"https://www.{active_domain}"
    urls: List[str] = []
    if page.url and page.url not in urls:
        urls.append(page.url)

    selectors = [
        "#tmmSwatches a[href]",
        "#twister a[href]",
        "#mediaTabs_tabSet a[href]",
        "div[id*='tmm'] a[href]",
        "span[data-component-type='s-tmm-swatch'] a[href]"
    ]
    for sel in selectors:
        swatches = await page.query_selector_all(sel)
        for sw in swatches:
            try:
                href = (await sw.get_attribute("href") or "").strip()
                if not href or href == "#" or href.startswith("javascript:"):
                    continue
                if "/dp/" in href or "/gp/product/" in href or href.startswith("/"):
                    full = urljoin(base_url, href)
                    if ("/dp/" in full or "/gp/product/" in full) and full not in urls:
                        urls.append(full)
            except Exception:
                continue
    return urls


async def scrape_all_bindings_for_product(page: Page, product_url: str, domain: str, source_label: str) -> List[Dict[str, Any]]:
    results = []
    ok = await safe_goto(page, product_url)
    if not ok:
        return results

    active_domain = extract_amazon_domain_from_url(page.url, domain)
    binding_urls = await collect_all_binding_urls(page, active_domain)
    seen_keys = set()

    for idx, b_url in enumerate(binding_urls):
        if idx > 0 and b_url != page.url:
            moved = await safe_goto(page, b_url)
            if not moved:
                continue
            await human_delay(1.1, 2.2)
        item = await extract_product_page_details(page, active_domain, source_label)
        if item.get("_skip_binding"):
            continue
        item.pop("_skip_binding", None)
        if not item.get("title") and not item.get("isbn"):
            continue
        key = f"{clean_isbn(item.get('isbn', ''))}|{(item.get('binding') or '').strip().lower()}|{(item.get('title') or '').strip().lower()}"
        if key not in seen_keys:
            seen_keys.add(key)
            results.append(item)

    return results


async def search_amazon_and_get_first_product(page: Page, query: str, domain: str) -> Optional[str]:
    search_url = f"https://www.{domain}/s?k={quote_plus(query)}&i=stripbooks"
    ok = await safe_goto(page, search_url)
    if not ok:
        return None
    await human_delay(1.8, 3.8)

    result_selectors = [
        "div[data-component-type='s-search-result'][data-asin] h2 a[href]",
        "div[data-component-type='s-search-result'] h2 a[href]",
        "div.s-result-item[data-asin] a[href*='/dp/']",
        "div[data-component-type='s-search-result'] a.a-link-normal[href*='/dp/']",
        "div[data-component-type='s-search-result'] a.a-link-normal[href*='/gp/product/']"
    ]
    for sel in result_selectors:
        links = await page.query_selector_all(sel)
        for lnk in links:
            try:
                href = (await lnk.get_attribute("href") or "").strip()
                if href and not href.startswith("javascript:") and ("/dp/" in href or "/gp/product/" in href):
                    return urljoin(f"https://www.{domain}", href)
            except Exception:
                continue

    # Fallback search across all categories if stripbooks had no direct product link
    fallback_url = f"https://www.{domain}/s?k={quote_plus(query)}"
    if await safe_goto(page, fallback_url):
        await human_delay(1.5, 3.0)
        for sel in result_selectors:
            links = await page.query_selector_all(sel)
            for lnk in links:
                try:
                    href = (await lnk.get_attribute("href") or "").strip()
                    if href and not href.startswith("javascript:") and ("/dp/" in href or "/gp/product/" in href):
                        return urljoin(f"https://www.{domain}", href)
                except Exception:
                    continue
    return None


async def harvest_books_from_current_page_and_sliders(page: Page, link: str) -> List[Tuple[str, str]]:
    collected: List[Tuple[str, str]] = []
    seen = set()

    def add_candidate(t: str, a: str = ""):
        t_clean = re.sub(r"\s+", " ", (t or "")).strip()
        a_clean = re.sub(r"\s+", " ", (a or "")).strip()
        if is_large_print_text(t_clean) or is_large_print_text(a_clean):
            return
        if t_clean and 3 <= len(t_clean) <= 130:
            key = f"{t_clean.lower()}|{a_clean.lower()}"
            if key not in seen:
                seen.add(key)
                collected.append((t_clean, a_clean))

    async def scan_dom():
        parsed_host = urlparse(link).netloc.lower()
        if "amazon." in parsed_host:
            cards = await page.query_selector_all(
                "div.zg-grid-general-faceout, "
                "div[data-component-type='s-search-result'], "
                "div.a-carousel-card, "
                "li.a-carousel-card, "
                "div.a-section.a-spacing-none.p13n-asin"
            )
            for c in cards:
                title_el = await c.query_selector(
                    "div._cDEzb_p13n-sc-css-line-clamp-1_1Fn1y, "
                    "div._cDEzb_p13n-sc-css-line-clamp-2_EWgCb, "
                    "h2 a span, "
                    "a.a-link-normal span"
                )
                author_el = await c.query_selector("a.a-size-small.a-link-child, span.a-size-small.a-color-base")
                t_txt = (await title_el.inner_text()).strip() if title_el else ""
                a_txt = (await author_el.inner_text()).strip() if author_el else ""
                add_candidate(t_txt, a_txt)
        else:
            # Supports NY Times Best Sellers sections & structured book items
            nyt_items = await page.query_selector_all("ol li article, section article, div[data-testid='book-item'], .css-1u3p7b1, .book-item, .product-item")
            for item in nyt_items:
                t_el = await item.query_selector("h3, h2, [itemprop='name'], .book-title, .title")
                a_el = await item.query_selector("[itemprop='author'], .author, p[class*='author'], span[class*='author']")
                t_txt = (await t_el.inner_text()).strip() if t_el else ""
                a_txt = (await a_el.inner_text()).strip() if a_el else ""
                a_txt = re.sub(r"^(?:by|BY|By)\s+", "", a_txt).strip()
                if t_txt:
                    add_candidate(t_txt, a_txt)

            els = await page.query_selector_all("h2, h3, h4, .book-title, .title, .product-title")
            for el in els:
                t_txt = (await el.inner_text()).strip()
                if t_txt and len(t_txt) <= 110:
                    add_candidate(t_txt, "")

    for _ in range(6):
        await scan_dom()

        next_buttons = await page.query_selector_all(
            ".a-carousel-goto-nextpage, "
            "button[aria-label*='Next'], "
            "a[aria-label*='Next'], "
            "button[aria-label*='next'], "
            "a[aria-label*='next'], "
            ".carousel-next, "
            ".slick-next, "
            ".swiper-button-next"
        )
        for btn in next_buttons:
            try:
                if await btn.is_visible():
                    for _ in range(5):
                        await btn.click(timeout=2000)
                        await asyncio.sleep(0.65)
                        await scan_dom()
            except Exception:
                pass

        await page.mouse.wheel(0, 1500)
        await human_delay(1.8, 3.8)

    await scan_dom()
    return collected


async def find_next_page_url(page: Page, current_url: str) -> Optional[str]:
    next_el = await page.query_selector(
        "ul.a-pagination li.a-last a, "
        "a.s-pagination-next:not(.s-pagination-disabled), "
        "a[rel='next'], "
        "a.next, "
        "li.next a"
    )
    if next_el:
        href = await next_el.get_attribute("href")
        if href and not href.startswith("javascript:"):
            full = urljoin(current_url, href)
            if full != current_url:
                return full
    return None


@app.post("/api/process-isbns")
async def process_isbns(req: IsbnRequest):
    cp = load_checkpoint()
    completed = set(cp.get("completed_keys", [])) if req.resume else set()
    output_rows: List[Dict[str, Any]] = list(cp.get("rows", [])) if req.resume else []

    pending_isbns = []
    for raw_isbn in req.isbns:
        t_isbn = clean_isbn(raw_isbn)
        if not t_isbn:
            continue
        k = f"isbn:{req.domain}:{t_isbn}"
        if req.resume and k in completed:
            continue
        pending_isbns.append((t_isbn, k))

    total_count = len(pending_isbns)
    reset_live_progress(f"ISBN Queue ({req.domain})", total_count, "Launching browser...")

    if not pending_isbns:
        finish_live_progress("ISBN Queue Completed (Nothing new)")
        return {"results": output_rows}

    async with async_playwright() as pw:
        browser, context, is_persistent = await open_real_browser(pw, req.browser_channel, req.domain)
        page = await context.new_page()

        try:
            for idx, (target_isbn, item_key) in enumerate(pending_isbns):
                set_live_progress(f"ISBN Queue ({req.domain})", idx, total_count, f"ISBN {target_isbn}", True)
                if idx > 0:
                    await human_delay(2.0, 6.0)

                source_label = ""
                item_rows: List[Dict[str, Any]] = []
                try:
                    prod_url = await search_amazon_and_get_first_product(page, target_isbn, req.domain)
                    if not prod_url:
                        item_rows = [{
                            "source": source_label,
                            "isbn": target_isbn,
                            "title": "Not Found on " + req.domain,
                            "site": req.domain,
                        }]
                    else:
                        ok = await safe_goto(page, prod_url)
                        if not ok:
                            item_rows = [{
                                "source": source_label,
                                "isbn": target_isbn,
                                "title": "Blocked / Retry Later",
                                "site": req.domain,
                            }]
                        else:
                            await human_delay(1.2, 2.5)
                            binding_urls = await collect_all_binding_urls(page, req.domain)
                            matched = None
                            allowed_candidates = []
                            for b_idx, b_url in enumerate(binding_urls):
                                if b_idx > 0 and b_url != page.url:
                                    moved = await safe_goto(page, b_url)
                                    if not moved:
                                        continue
                                    await human_delay(1.0, 2.0)
                                details = await extract_product_page_details(page, req.domain, source_label)
                                if details.get("_skip_binding"):
                                    continue
                                details.pop("_skip_binding", None)
                                if details.get("title") or details.get("isbn"):
                                    allowed_candidates.append(details)
                                page_html_has_isbn = False
                                try:
                                    body_txt = await page.inner_text("body")
                                    cleaned_body = re.sub(r"[- ]", "", body_txt or "")
                                    page_html_has_isbn = target_isbn in cleaned_body
                                except Exception:
                                    page_html_has_isbn = False
                                if clean_isbn(details.get("isbn", "")) == target_isbn or page_html_has_isbn:
                                    details["isbn"] = clean_isbn(details.get("isbn", "")) or target_isbn
                                    matched = details
                                    break

                            if matched:
                                item_rows = [matched]
                            elif allowed_candidates:
                                fallback_b = allowed_candidates[0]
                                fallback_b["isbn"] = fallback_b.get("isbn") or target_isbn
                                item_rows = [fallback_b]
                            else:
                                item_rows = [{
                                    "source": source_label,
                                    "isbn": target_isbn,
                                    "title": "No Kindle/Paperback/Hardcover (Non-Large Print)",
                                    "site": req.domain,
                                }]

                    record_item_in_checkpoint(cp, item_key, item_rows)
                    output_rows.extend(item_rows)
                    set_live_progress(f"ISBN Queue ({req.domain})", idx + 1, total_count, f"Done: {target_isbn}", True, item_rows)
                except Exception as e:
                    await human_delay(2.0, 6.0)
                    err_rows = [{"source": source_label, "isbn": target_isbn, "title": f"Error: {str(e)[:60]}", "site": req.domain}]
                    record_item_in_checkpoint(cp, item_key, err_rows)
                    output_rows.extend(err_rows)
                    set_live_progress(f"ISBN Queue ({req.domain})", idx + 1, total_count, f"Error on {target_isbn}", True, err_rows)
        finally:
            await close_real_browser(browser, context, is_persistent)

    finish_live_progress("ISBN Queue Completed")
    return {"results": output_rows}


@app.post("/api/process-title-author")
async def process_title_author(req: TitleAuthorRequest):
    cp = load_checkpoint()
    completed = set(cp.get("completed_keys", [])) if req.resume else set()
    output_rows: List[Dict[str, Any]] = list(cp.get("rows", [])) if req.resume else []

    seen_batch_queries = set()
    pending_items = []
    for entry in req.items:
        t_clean = re.sub(r"\s+", " ", (entry.title or "")).strip()
        a_clean = re.sub(r"\s+", " ", (entry.author or "")).strip()
        if not t_clean:
            continue
        query = f"{t_clean} {a_clean}".strip()
        q_norm = query.lower()
        if q_norm in seen_batch_queries:
            continue
        seen_batch_queries.add(q_norm)
        k = f"ta:{req.domain}:{q_norm}"
        if req.resume and k in completed:
            continue
        pending_items.append((t_clean, a_clean, query, k))

    total_count = len(pending_items)
    reset_live_progress(f"Title + Author Queue ({req.domain})", total_count, "Launching browser...")

    if not pending_items:
        finish_live_progress("Title + Author Queue Completed (Nothing new)")
        return {"results": output_rows}

    async with async_playwright() as pw:
        browser, context, is_persistent = await open_real_browser(pw, req.browser_channel, req.domain)
        page = await context.new_page()

        try:
            for idx, (t_clean, a_clean, query, item_key) in enumerate(pending_items):
                set_live_progress(f"Title + Author Queue ({req.domain})", idx, total_count, query[:70], True)
                if idx > 0:
                    await human_delay(2.0, 6.0)

                source_label = ""
                item_rows: List[Dict[str, Any]] = []
                try:
                    prod_url = await search_amazon_and_get_first_product(page, query, req.domain)
                    if not prod_url:
                        item_rows = [{
                            "source": source_label,
                            "isbn": "",
                            "title": t_clean,
                            "author": a_clean,
                            "binding": "Not Found",
                            "site": req.domain,
                        }]
                    else:
                        scraped = await scrape_all_bindings_for_product(page, prod_url, req.domain, source_label)
                        if scraped:
                            for row in scraped:
                                row["title"] = row["title"] or t_clean
                                row["author"] = row["author"] or a_clean
                            item_rows = scraped
                        else:
                            item_rows = [{
                                "source": source_label,
                                "isbn": "",
                                "title": t_clean,
                                "author": a_clean,
                                "binding": "No Kindle/Paperback/Hardcover (Non-Large Print)",
                                "site": req.domain,
                            }]

                    record_item_in_checkpoint(cp, item_key, item_rows)
                    output_rows.extend(item_rows)
                    set_live_progress(f"Title + Author Queue ({req.domain})", idx + 1, total_count, f"Done: {t_clean[:50]}", True, item_rows)
                except Exception as e:
                    await human_delay(2.0, 6.0)
                    err_rows = [{
                        "source": source_label,
                        "isbn": "",
                        "title": t_clean,
                        "author": a_clean,
                        "binding": f"Timeout/Error: {str(e)[:45]}",
                        "salesRank": "",
                        "site": req.domain,
                    }]
                    record_item_in_checkpoint(cp, item_key, err_rows)
                    output_rows.extend(err_rows)
                    set_live_progress(f"Title + Author Queue ({req.domain})", idx + 1, total_count, f"Error: {t_clean[:50]}", True, err_rows)
        finally:
            await close_real_browser(browser, context, is_persistent)

    finish_live_progress("Title + Author Queue Completed")
    return {"results": output_rows}


@app.post("/api/enrich-pdf-books")
async def enrich_pdf_books(req: EnrichPdfRequest):
    cp = load_checkpoint()
    completed = set(cp.get("completed_keys", [])) if req.resume else set()
    output_rows: List[Dict[str, Any]] = list(cp.get("rows", [])) if req.resume else []

    pending_books = []
    for book in req.books:
        source_label = (book.source or book.sourceInput or "PDF").strip()
        target_isbn = clean_isbn(book.isbn or "")
        query = target_isbn if target_isbn else f"{book.title or ''} {book.author or ''}".strip()
        if not query:
            continue
        k = f"pdf:{req.domain}:{query.lower()}"
        if req.resume and k in completed:
            continue
        base_dict = book.dict()
        base_dict["source"] = source_label
        pending_books.append((base_dict, source_label, target_isbn, query, k))

    total_count = len(pending_books)
    reset_live_progress(f"Enriching PDF Books ({req.domain})", total_count, "Launching browser...")

    if not pending_books:
        finish_live_progress("PDF Enrichment Completed (Nothing new)")
        return {"results": output_rows}

    async with async_playwright() as pw:
        browser, context, is_persistent = await open_real_browser(pw, req.browser_channel, req.domain)
        page = await context.new_page()

        try:
            for idx, (base_dict, source_label, target_isbn, query, item_key) in enumerate(pending_books):
                set_live_progress(f"Enriching PDF Books ({req.domain})", idx, total_count, query[:70], True)
                if idx > 0:
                    await human_delay(2.0, 6.0)

                item_rows: List[Dict[str, Any]] = []
                try:
                    prod_url = await search_amazon_and_get_first_product(page, query, req.domain)
                    if not prod_url:
                        item_rows = [base_dict]
                    elif target_isbn:
                        ok = await safe_goto(page, prod_url)
                        if not ok:
                            item_rows = [base_dict]
                        else:
                            binding_urls = await collect_all_binding_urls(page, req.domain)
                            matched = None
                            for b_idx, b_url in enumerate(binding_urls):
                                if b_idx > 0 and b_url != page.url:
                                    moved = await safe_goto(page, b_url)
                                    if not moved:
                                        continue
                                details = await extract_product_page_details(page, req.domain, source_label)
                                if clean_isbn(details["isbn"]) == target_isbn:
                                    matched = details
                                    break
                            if matched:
                                matched["title"] = matched["title"] or base_dict.get("title", "")
                                matched["author"] = matched["author"] or base_dict.get("author", "")
                                item_rows = [matched]
                            else:
                                item_rows = [base_dict]
                    else:
                        all_bindings = await scrape_all_bindings_for_product(page, prod_url, req.domain, source_label)
                        if all_bindings:
                            for b in all_bindings:
                                b["title"] = b["title"] or base_dict.get("title", "")
                                b["author"] = b["author"] or base_dict.get("author", "")
                            item_rows = all_bindings
                        else:
                            item_rows = [base_dict]

                    record_item_in_checkpoint(cp, item_key, item_rows)
                    output_rows.extend(item_rows)
                    set_live_progress(f"Enriching PDF Books ({req.domain})", idx + 1, total_count, f"Done: {query[:50]}", True, item_rows)
                except Exception:
                    await human_delay(2.0, 6.0)
                    fallback_rows = [base_dict]
                    record_item_in_checkpoint(cp, item_key, fallback_rows)
                    output_rows.extend(fallback_rows)
                    set_live_progress(f"Enriching PDF Books ({req.domain})", idx + 1, total_count, f"Fallback: {query[:50]}", True, fallback_rows)
        finally:
            await close_real_browser(browser, context, is_persistent)

    finish_live_progress("PDF Enrichment Completed")
    return {"results": output_rows}


@app.post("/api/process-links")
async def process_links(req: LinkRequest):
    cp = load_checkpoint()
    completed = set(cp.get("completed_keys", [])) if req.resume else set()
    output_rows: List[Dict[str, Any]] = list(cp.get("rows", [])) if req.resume else []
    pages_limit = max(1, min(10, req.max_pages or 3))

    total_links = len(req.links)
    reset_live_progress("Link Harvesting", total_links, "Launching browser...")

    async with async_playwright() as pw:
        browser, context, is_persistent = await open_real_browser(pw, req.browser_channel, req.domain)
        page = await context.new_page()

        try:
            for l_idx, link in enumerate(req.links):
                source_label = ""
                link_domain = resolve_target_domain_for_link(link, req.site_mode, req.domain)
                set_live_progress(f"Harvesting Link ({link_domain})", l_idx, total_links, link[:70], True)
                try:
                    current_url = link
                    unique_books: List[Tuple[str, str]] = []
                    seen_titles = set()

                    for page_num in range(1, pages_limit + 1):
                        set_live_progress(f"Harvesting Link ({link_domain}) - Page {page_num}/{pages_limit}", l_idx, total_links, link[:70], True)
                        if page_num > 1:
                            await human_delay(2.5, 6.0)
                        ok = await safe_goto(page, current_url)
                        if not ok:
                            break

                        page_books = await harvest_books_from_current_page_and_sliders(page, current_url)
                        for t, a in page_books:
                            k = t.lower()
                            if k not in seen_titles:
                                seen_titles.add(k)
                                unique_books.append((t, a))

                        next_url = await find_next_page_url(page, current_url)
                        if not next_url:
                            break
                        current_url = next_url

                    b_total = len(unique_books)
                    for b_idx, (title_q, author_q) in enumerate(unique_books):
                        set_live_progress(
                            f"Enriching Books From Link ({link_domain}) [{b_idx + 1}/{b_total}]",
                            l_idx,
                            total_links,
                            title_q[:70],
                            True,
                        )
                        book_key = f"linkbook:{link_domain}:{link}:{title_q.lower()}"
                        if req.resume and book_key in completed:
                            continue

                        if b_idx > 0:
                            await human_delay(2.0, 6.0)
                        search_q = f"{title_q} {author_q}".strip()
                        prod_url = await search_amazon_and_get_first_product(page, search_q, link_domain)
                        if not prod_url:
                            record_item_in_checkpoint(cp, book_key, [])
                            continue
                        all_bindings = await scrape_all_bindings_for_product(page, prod_url, link_domain, source_label)
                        record_item_in_checkpoint(cp, book_key, all_bindings)
                        output_rows.extend(all_bindings)
                        if all_bindings:
                            set_live_progress(
                                f"Enriching Books From Link ({link_domain}) [{b_idx + 1}/{b_total}]",
                                l_idx,
                                total_links,
                                f"Done: {title_q[:50]}",
                                True,
                                all_bindings,
                            )

                    set_live_progress(f"Link Harvesting ({link_domain})", l_idx + 1, total_links, f"Finished link {l_idx + 1}/{total_links}", True)

                except Exception as e:
                    await human_delay(2.0, 6.0)
                    err_row = [{"source": source_label, "title": f"Link Error: {str(e)[:60]}", "site": link_domain}]
                    output_rows.extend(err_row)
                    set_live_progress(f"Link Harvesting ({link_domain})", l_idx + 1, total_links, f"Error on link {l_idx + 1}", True, err_row)
        finally:
            await close_real_browser(browser, context, is_persistent)

    finish_live_progress("Link Harvesting Completed")
    return {"results": output_rows}




class AnalyzePdfFormatRequest(BaseModel):
    sample_pages: List[str]
    instruction: Optional[str] = ""
    file_name: Optional[str] = ""


def infer_deterministic_pdf_rule(sample_pages: List[str], instruction: str = "", file_name: str = "") -> Dict[str, Any]:
    combined = "\n".join(sample_pages or [])
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in combined.splitlines() if ln.strip()]
    instr_l = (instruction or "").lower()

    # Detect common structural cues
    has_by = bool(re.search(r"\bby\b", combined, re.IGNORECASE))
    has_dash_sep = sum(1 for ln in lines if re.search(r"\s[-–—|]\s", ln)) >= 2
    has_comma_sep = sum(1 for ln in lines if "," in ln and len(ln) < 120) >= 3
    numbered_ratio = (sum(1 for ln in lines if re.match(r"^(?:\d{1,3}[.)]|book\s+\d+)\s+", ln, re.IGNORECASE)) / max(1, len(lines)))

    # Default smart patterns
    title_pattern = r"^(?:\d{1,3}[.)]\s*)?(.+?)\s+(?:by|BY|By)\s+([A-Z][A-Za-z .\'-]{1,70})$"
    author_pattern = r"^(?:by|BY|By)[:\s]+([A-Z][A-Za-z .\'-]{1,70})$"
    pair_delimiter = "auto"

    if "dash" in instr_l or "-" in instr_l or has_dash_sep:
        pair_delimiter = "dash"
    elif "pipe" in instr_l or "|" in instr_l:
        pair_delimiter = "pipe"
    elif "comma" in instr_l or (has_comma_sep and not has_by):
        pair_delimiter = "comma"
    elif has_by:
        pair_delimiter = "by"

    ignore_desc = any(w in instr_l for w in ["ignore", "skip", "description", "discription", "summary", "blurb"])
    author_first = any(w in instr_l for w in ["author first", "author - title", "author before title"])

    return {
        "rule_version": 1,
        "file_signature": re.sub(r"[^a-z0-9]+", "_", (file_name or "pdf_format").lower()).strip("_")[:40],
        "pair_delimiter": pair_delimiter,
        "author_first": author_first,
        "ignore_description": ignore_desc,
        "numbered_list": numbered_ratio > 0.15,
        "title_author_regex": title_pattern,
        "author_only_regex": author_pattern,
        "isbn_regex": r"(?:97[89][- ]?)?\d{9}[\dX]",
        "learned_from": "ai_assisted" if os.environ.get("OPENAI_API_KEY") or os.environ.get("GEMINI_API_KEY") else "heuristic_ai",
    }


@app.post("/api/analyze-pdf-format")
async def analyze_pdf_format(req: AnalyzePdfFormatRequest):
    rule = infer_deterministic_pdf_rule(req.sample_pages, req.instruction or "", req.file_name or "")
    # Optional LLM refinement if API key is configured in environment
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if api_key and req.sample_pages:
        try:
            import urllib.request
            prompt = (
                "Analyze these PDF catalog sample pages and user instruction. "
                "Return ONLY a JSON object with keys: pair_delimiter (one of 'by', 'dash', 'pipe', 'comma', 'auto'), "
                "author_first (boolean), ignore_description (boolean), summary (short string).\n"
                f"Instruction: {req.instruction}\n"
                f"Sample:\n{chr(10).join(req.sample_pages[:3])[:3500]}"
            )
            payload = json.dumps({
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }).encode("utf-8")
            request_obj = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(request_obj, timeout=12) as resp:
                raw_resp = json.loads(resp.read().decode("utf-8"))
                content = raw_resp["choices"][0]["message"]["content"].strip()
                m = re.search(r"\{[\s\S]*\}", content)
                if m:
                    ai_obj = json.loads(m.group(0))
                    if ai_obj.get("pair_delimiter") in ("by", "dash", "pipe", "comma", "auto"):
                        rule["pair_delimiter"] = ai_obj["pair_delimiter"]
                    if isinstance(ai_obj.get("author_first"), bool):
                        rule["author_first"] = ai_obj["author_first"]
                    if isinstance(ai_obj.get("ignore_description"), bool):
                        rule["ignore_description"] = ai_obj["ignore_description"]
                    if ai_obj.get("summary"):
                        rule["ai_summary"] = str(ai_obj["summary"])[:140]
                    rule["learned_from"] = "llm_ai"
        except Exception:
            pass

    return {"rule": rule}



class OcrPageItem(BaseModel):
    page_num: int
    image_base64: str


class OcrPdfRequest(BaseModel):
    pages: List[OcrPageItem]
    lang: Optional[str] = "eng"
    min_confidence: Optional[float] = 55.0


@app.post("/api/ocr-pdf-pages")
async def ocr_pdf_pages(req: OcrPdfRequest):
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return {
            "ok": False,
            "error": "pytesseract/Pillow installed nahi hai. run_server.bat chalayein ya pip install pytesseract Pillow karein.",
            "pages": [],
        }

    win_tesseract_paths = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for tp in win_tesseract_paths:
        if os.path.exists(tp):
            pytesseract.pytesseract.tesseract_cmd = tp
            break

    results = []
    for item in req.pages:
        try:
            raw_b64 = item.image_base64.split(",", 1)[-1]
            img_bytes = base64.b64decode(raw_b64)
            img = Image.open(BytesIO(img_bytes)).convert("RGB")

            ocr_data = pytesseract.image_to_data(
                img,
                lang=req.lang or "eng",
                output_type=pytesseract.Output.DICT,
            )
            confs = []
            for txt, conf in zip(ocr_data.get("text", []), ocr_data.get("conf", [])):
                t = (txt or "").strip()
                try:
                    c = float(conf)
                except (ValueError, TypeError):
                    c = -1.0
                if t and c >= 0:
                    confs.append(c)

            full_text = pytesseract.image_to_string(img, lang=req.lang or "eng").strip()
            avg_conf = round(sum(confs) / len(confs), 1) if confs else 0.0
            threshold = float(req.min_confidence or 55.0)
            low_conf = avg_conf < threshold or len(full_text) < 8

            results.append({
                "page_num": item.page_num,
                "text": full_text,
                "confidence": avg_conf,
                "low_confidence": low_conf,
                "warning": (
                    f"Page {item.page_num}: Low OCR confidence ({avg_conf}% < {threshold}%) — "
                    f"galat book search rokne ke liye is page ko skip kiya gaya."
                    if low_conf else ""
                ),
            })
        except Exception as e:
            err_msg = str(e)
            if "tesseract is not installed" in err_msg.lower() or "not in your path" in err_msg.lower():
                return {
                    "ok": False,
                    "error": "System par Tesseract-OCR binary installed nahi mila. Windows Tesseract installer + language packs install karein.",
                    "pages": [],
                }
            results.append({
                "page_num": item.page_num,
                "text": "",
                "confidence": 0.0,
                "low_confidence": True,
                "warning": f"Page {item.page_num} OCR error: {err_msg[:140]}",
            })

    return {"ok": True, "pages": results}



class UspsTrackingRequest(BaseModel):
    tracking_numbers: List[str]
    batch_size: int = 35
    max_open_tabs: int = 8
    browser_channel: str = "chrome"
    resume: bool = False


def clean_tracking_number(val: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", (val or "")).strip().upper()


def parse_delivery_date_if_delivered(status_text: str, full_text: str = "") -> str:
    s = re.sub(r"\s+", " ", (status_text or "")).strip()
    combined = re.sub(r"\s+", " ", f"{s} {full_text or ''}").strip()
    if "delivered" not in s.lower() and "your item was delivered" not in combined.lower():
        return ""

    # Look for dates near 'delivered' first, then general dates on the card/page
    date_patterns = [
        r"(?:delivered|on)\s+([A-Za-z]+\s+\d{1,2},\s*\d{4}(?:\s+at\s+\d{1,2}:\d{2}\s*(?:am|pm))?)",
        r"(\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s*\d{4}\b)",
        r"(\b\d{1,2}/\d{1,2}/\d{2,4}\b)",
        r"(\b\d{4}-\d{2}-\d{2}\b)",
    ]
    for pat in date_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return "Delivered (Date not shown)"


async def wait_usps_results_resilient(page: Page, timeout_sec: float = 45.0) -> str:
    """
    Waits patiently for slow USPS tracking pages to finish loading / rendering status.
    Handles slow network, spinners, and temporary delays without failing prematurely.
    """
    deadline = time.monotonic() + timeout_sec
    last_snapshot = ""
    stable_ticks = 0

    while time.monotonic() < deadline:
        try:
            body_txt = await page.evaluate("""() => {
                const spinners = Array.from(document.querySelectorAll('.spinner, .loading, [class*="loader"], [class*="spinner"]'))
                    .filter(el => el.offsetParent !== null);
                const mainEl = document.querySelector('#track-confirm-body, .track-confirm, main, #main, body');
                const txt = mainEl ? (mainEl.innerText || '') : '';
                return JSON.stringify({ spinning: spinners.length > 0, len: txt.trim().length, sample: txt.slice(0, 6000) });
            }""")
            snap = json.loads(body_txt)
            sample_l = (snap.get("sample") or "").lower()
            has_status_signal = any(k in sample_l for k in [
                "delivered", "in transit", "out for delivery", "accepted",
                "status", "tracking number", "delivery date", "alert",
                "available for pickup", "label created", "no information"
            ])
            if not snap.get("spinning") and has_status_signal and snap.get("len", 0) > 120:
                if snap.get("sample") == last_snapshot:
                    stable_ticks += 1
                    if stable_ticks >= 2:
                        return snap.get("sample") or ""
                else:
                    last_snapshot = snap.get("sample") or ""
                    stable_ticks = 0
        except Exception:
            pass
        await asyncio.sleep(1.5)

    try:
        main_el = await page.query_selector("#track-confirm-body, .track-confirm, main, body")
        return (await main_el.inner_text()) if main_el else ""
    except Exception:
        return ""


async def extract_usps_statuses_from_tab(page: Page, chunk_ids: List[str]) -> List[Dict[str, Any]]:
    """
    Opens USPS tracking page in this tab, submits up to 35 tracking numbers,
    waits for slow responses with retry, and parses Tracking ID, Status, and Delivery Date.
    """
    usps_url = "https://tools.usps.com/go/TrackConfirmAction"
    rows: List[Dict[str, Any]] = []

    for attempt in range(3):
        try:
            await page.goto(usps_url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(random.uniform(1.8, 3.2))

            # Locate textarea or input for tracking numbers
            input_el = await page.query_selector(
                "textarea#tLabels, textarea[name='tLabels'], textarea, "
                "input#track-input, input[name='tRef'], input[type='text']"
            )
            if not input_el:
                await asyncio.sleep(2.5)
                input_el = await page.query_selector("textarea, input[type='text']")

            if input_el:
                payload_text = "\n".join(chunk_ids)
                await input_el.click(timeout=15000)
                try:
                    await input_el.fill("")
                except Exception:
                    pass
                await input_el.fill(payload_text)
                await asyncio.sleep(0.8)

                submit_btn = await page.query_selector(
                    "button[type='submit'], button.track-btn, input[type='submit'], "
                    "button:has-text('Track'), a:has-text('Track')"
                )
                if submit_btn:
                    await submit_btn.click(timeout=15000)
                else:
                    await input_el.press("Enter")

            raw_text = await wait_usps_results_resilient(page, timeout_sec=50.0)
            if raw_text and len(raw_text.strip()) > 60:
                break
        except Exception as e:
            if attempt == 2:
                err_msg = f"Slow/Timeout after retries ({str(e)[:60]})"
                return [
                    {
                        "source": "",
                        "trackingId": tid,
                        "status": err_msg,
                        "deliveryDate": "",
                        "site": "tools.usps.com",
                    }
                    for tid in chunk_ids
                ]
            await asyncio.sleep(2.5 * (attempt + 1))

    full_clean = re.sub(r"[ \t]+", " ", raw_text or "")
    lines = [ln.strip() for ln in full_clean.splitlines() if ln.strip()]

    for tid in chunk_ids:
        matched_status = ""
        matched_date = ""
        tid_upper = tid.upper()

        # Find line or surrounding block containing this tracking ID
        for idx, ln in enumerate(lines):
            compact_ln = re.sub(r"[^A-Za-z0-9]", "", ln).upper()
            if tid_upper in compact_ln:
                window = " | ".join(lines[idx : min(len(lines), idx + 8)])
                # Detect primary status keyword
                for st_kw in [
                    "Delivered",
                    "Out for Delivery",
                    "In Transit to Next Facility",
                    "In Transit",
                    "Arrived at Post Office",
                    "Arrived at USPS Regional Facility",
                    "Departed USPS Regional Facility",
                    "Accepted",
                    "Label Created",
                    "Alert",
                    "Available for Pickup",
                    "No information available",
                ]:
                    if st_kw.lower() in window.lower():
                        matched_status = st_kw
                        break

                if not matched_status:
                    # Fallback to next non-empty line after tracking number
                    if idx + 1 < len(lines):
                        matched_status = lines[idx + 1][:120]
                    else:
                        matched_status = "Checked (See USPS page)"

                matched_date = parse_delivery_date_if_delivered(matched_status, window)
                break

        if not matched_status:
            # Check whole page if tracking ID was formatted differently
            for st_kw in ["Delivered", "Out for Delivery", "In Transit", "Accepted", "Alert"]:
                if st_kw.lower() in full_clean.lower() and len(chunk_ids) == 1:
                    matched_status = st_kw
                    matched_date = parse_delivery_date_if_delivered(matched_status, full_clean)
                    break

        if not matched_status:
            matched_status = "Pending / Slow Response"

        rows.append({
            "source": "",
            "trackingId": tid,
            "status": matched_status,
            "deliveryDate": matched_date,
            "site": "tools.usps.com",
        })

    return rows


@app.post("/api/process-usps")
async def process_usps(req: UspsTrackingRequest):
    cp = load_checkpoint()
    completed = set(cp.get("completed_keys", [])) if req.resume else set()
    output_rows: List[Dict[str, Any]] = list(cp.get("rows", [])) if req.resume else []

    cleaned_ids: List[str] = []
    seen_ids = set()
    for raw_id in req.tracking_numbers or []:
        tid = clean_tracking_number(raw_id)
        if not tid or len(tid) < 8:
            continue
        if tid in seen_ids:
            continue
        seen_ids.add(tid)
        k = f"usps:{tid}"
        if req.resume and k in completed:
            continue
        cleaned_ids.append(tid)

    chunk_size = max(1, min(35, int(req.batch_size or 35)))
    chunks: List[List[str]] = [
        cleaned_ids[i : i + chunk_size] for i in range(0, len(cleaned_ids), chunk_size)
    ]
    total_tabs_needed = len(chunks)
    max_tabs = max(1, min(15, int(req.max_open_tabs or 8)))

    reset_live_progress(
        f"USPS Tracking ({len(cleaned_ids)} IDs -> {total_tabs_needed} tabs @ {chunk_size}/tab)",
        len(cleaned_ids),
        f"Preparing {total_tabs_needed} Chrome tabs...",
    )

    if not cleaned_ids:
        finish_live_progress("USPS Tracking Completed (Nothing new)")
        return {
            "results": output_rows,
            "total_tracking_ids": 0,
            "tabs_required": 0,
            "batch_size": chunk_size,
        }

    async with async_playwright() as pw:
        browser, context, is_persistent = await open_real_browser(pw, req.browser_channel, "tools.usps.com")
        try:
            active_pages: List[Page] = []
            for _ in range(min(max_tabs, total_tabs_needed)):
                active_pages.append(await context.new_page())

            done_ids = 0
            for tab_idx, chunk in enumerate(chunks):
                pg = active_pages[tab_idx % len(active_pages)]
                set_live_progress(
                    f"USPS Tab {tab_idx + 1} of {total_tabs_needed} ({len(chunk)} IDs)",
                    done_ids,
                    len(cleaned_ids),
                    f"Tab {tab_idx + 1}: {chunk[0]} .. {chunk[-1]}",
                    True,
                )

                chunk_rows = await extract_usps_statuses_from_tab(pg, chunk)
                for r in chunk_rows:
                    item_key = f"usps:{r['trackingId']}"
                    record_item_in_checkpoint(cp, item_key, [r])
                    output_rows.append(r)

                done_ids += len(chunk)
                set_live_progress(
                    f"USPS Tab {tab_idx + 1} of {total_tabs_needed} Complete",
                    done_ids,
                    len(cleaned_ids),
                    f"Completed Tab {tab_idx + 1}/{total_tabs_needed}",
                    True,
                    chunk_rows,
                )
                # Polite pacing for slow USPS servers
                if tab_idx + 1 < total_tabs_needed:
                    await asyncio.sleep(random.uniform(2.0, 4.0))
        finally:
            await close_real_browser(browser, context, is_persistent)

    finish_live_progress(f"USPS Tracking Completed ({len(cleaned_ids)} IDs across {total_tabs_needed} tabs)")
    return {
        "results": output_rows,
        "total_tracking_ids": len(cleaned_ids),
        "tabs_required": total_tabs_needed,
        "batch_size": chunk_size,
    }



from fastapi.responses import FileResponse, JSONResponse
from fastapi import UploadFile, File, Form
import uuid
import json as _json


# ============================================================
# DATA CLOUD STORAGE & GOOGLE DRIVE LOCAL FOLDER BACKUP
# ============================================================
from fastapi.responses import FileResponse, JSONResponse
from fastapi import UploadFile, File, Form
import uuid
import shutil
import zipfile as _zipfile
import json as _json

CLOUD_STORAGE_DIR = BASE_DIR / "cloud_storage_files"
CLOUD_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
CLOUD_INDEX_FILE = CLOUD_STORAGE_DIR / "index.json"
BACKUP_CONFIG_FILE = CLOUD_STORAGE_DIR / "backup_config.json"


def _load_cloud_files_index() -> List[Dict[str, Any]]:
    if not CLOUD_INDEX_FILE.exists():
        return []
    try:
        data = _json.loads(CLOUD_INDEX_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_cloud_files_index(items: List[Dict[str, Any]]):
    tmp_path = CLOUD_INDEX_FILE.with_suffix(".tmp")
    tmp_path.write_text(_json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, CLOUD_INDEX_FILE)


def _get_drive_backup_dir() -> Optional[Path]:
    if not BACKUP_CONFIG_FILE.exists():
        return None
    try:
        cfg = _json.loads(BACKUP_CONFIG_FILE.read_text(encoding="utf-8"))
        p = (cfg.get("gdrive_backup_path") or "").strip()
        return Path(p) if p else None
    except Exception:
        return None


def _mirror_to_gdrive_folder(local_file: Path, subfolder: str = "files") -> Optional[str]:
    gdrive_root = _get_drive_backup_dir()
    if not gdrive_root:
        return None
    try:
        target_dir = gdrive_root / subfolder
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / local_file.name
        shutil.copy2(local_file, dest)
        return str(dest)
    except Exception as exc:
        return f"Mirror warning: {exc}"


@app.get("/api/cloud-backup/config")
async def get_cloud_backup_config():
    gdrive_root = _get_drive_backup_dir()
    return {
        "gdrive_backup_path": str(gdrive_root) if gdrive_root else "",
        "cloud_storage_dir": str(CLOUD_STORAGE_DIR),
    }


@app.post("/api/cloud-backup/config")
async def set_cloud_backup_config(payload: Dict[str, Any]):
    gdrive_path = str(payload.get("gdrive_backup_path") or "").strip()
    if gdrive_path:
        Path(gdrive_path).mkdir(parents=True, exist_ok=True)
    BACKUP_CONFIG_FILE.write_text(
        _json.dumps({"gdrive_backup_path": gdrive_path}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"saved": True, "gdrive_backup_path": gdrive_path}


@app.post("/api/cloud-backup/snapshot")
async def create_full_backup_snapshot(
    room: str = Form("DEFAULT"),
    created_by: str = Form("Operator"),
    state_json: str = Form(""),
):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_id = uuid.uuid4().hex[:10]
    zip_name = f"Backup_{room}_{stamp}_{file_id}.zip"
    zip_path = CLOUD_STORAGE_DIR / zip_name

    with _zipfile.ZipFile(zip_path, "w", _zipfile.ZIP_DEFLATED) as zf:
        if state_json.strip():
            zf.writestr("workspace_state_snapshot.json", state_json)
        if CHECKPOINT_FILE.exists():
            zf.write(CHECKPOINT_FILE, arcname="progress_checkpoint.json")
        if CLOUD_INDEX_FILE.exists():
            zf.write(CLOUD_INDEX_FILE, arcname="cloud_files_index.json")
        for f in CLOUD_STORAGE_DIR.iterdir():
            if f.is_file() and not f.name.startswith("Backup_") and f.name != "backup_config.json":
                zf.write(f, arcname=f"stored_files/{f.name}")

    gdrive_copy = _mirror_to_gdrive_folder(zip_path, subfolder="snapshots")
    note_txt = "Full Data Backup Snapshot"
    if gdrive_copy and not str(gdrive_copy).startswith("Mirror warning"):
        note_txt += " • Synced to Google Drive Folder"

    entry = {
        "id": file_id,
        "name": zip_name,
        "stored_name": zip_name,
        "size": zip_path.stat().st_size,
        "content_type": "application/zip",
        "room": (room or "DEFAULT").strip().upper(),
        "uploaded_by": (created_by or "Operator").strip(),
        "note": note_txt,
        "uploaded_at": datetime.now().isoformat(),
    }
    items = _load_cloud_files_index()
    items.insert(0, entry)
    _save_cloud_files_index(items)
    return {"file": entry, "gdrive_mirror": gdrive_copy}


@app.get("/api/cloud-files")
async def list_cloud_files(room: str = "DEFAULT", q: str = ""):
    room_norm = (room or "DEFAULT").strip().upper()
    query_norm = (q or "").strip().lower()
    items = _load_cloud_files_index()
    filtered = [
        it for it in items
        if (it.get("room", "DEFAULT").upper() == room_norm)
        and (not query_norm or query_norm in str(it.get("name", "")).lower() or query_norm in str(it.get("note", "")).lower())
    ]
    return {"room": room_norm, "files": filtered}


@app.post("/api/cloud-files/upload")
async def upload_cloud_file(
    file: UploadFile = File(...),
    room: str = Form("DEFAULT"),
    uploaded_by: str = Form("Operator"),
    note: str = Form(""),
):
    if not file or not file.filename:
        return JSONResponse(status_code=400, content={"error": "No file provided"})
    safe_name = os.path.basename(file.filename)
    file_id = uuid.uuid4().hex[:12]
    stored_name = f"{file_id}_{safe_name}"
    dest_path = CLOUD_STORAGE_DIR / stored_name

    content_bytes = await file.read()
    dest_path.write_bytes(content_bytes)
    gdrive_copy = _mirror_to_gdrive_folder(dest_path, subfolder="files")

    entry = {
        "id": file_id,
        "name": safe_name,
        "stored_name": stored_name,
        "size": len(content_bytes),
        "content_type": file.content_type or "application/octet-stream",
        "room": (room or "DEFAULT").strip().upper(),
        "uploaded_by": (uploaded_by or "Operator").strip(),
        "note": (note or "").strip(),
        "uploaded_at": datetime.now().isoformat(),
    }
    items = _load_cloud_files_index()
    items.insert(0, entry)
    _save_cloud_files_index(items)
    return {"file": entry, "gdrive_mirror": gdrive_copy}


@app.get("/api/cloud-files/{file_id}/download")
async def download_cloud_file(file_id: str):
    items = _load_cloud_files_index()
    entry = next((it for it in items if it.get("id") == file_id), None)
    if not entry:
        return JSONResponse(status_code=404, content={"error": "File not found"})
    file_path = CLOUD_STORAGE_DIR / entry.get("stored_name", "")
    if not file_path.exists():
        return JSONResponse(status_code=404, content={"error": "File missing on disk"})
    return FileResponse(
        path=str(file_path),
        filename=entry.get("name", file_path.name),
        media_type=entry.get("content_type", "application/octet-stream"),
    )


@app.delete("/api/cloud-files/{file_id}")
async def delete_cloud_file(file_id: str):
    items = _load_cloud_files_index()
    entry = next((it for it in items if it.get("id") == file_id), None)
    if not entry:
        return JSONResponse(status_code=404, content={"error": "File not found"})
    file_path = CLOUD_STORAGE_DIR / entry.get("stored_name", "")
    if file_path.exists():
        file_path.unlink()
    remaining = [it for it in items if it.get("id") != file_id]
    _save_cloud_files_index(remaining)
    return {"deleted": file_id}



# ============================================================
# REAL GOOGLE DRIVE API v3 (OAuth 2.0) INTEGRATION
# ============================================================
GDRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
GDRIVE_CREDENTIALS_FILE = CLOUD_STORAGE_DIR / "credentials.json"
GDRIVE_TOKEN_FILE = CLOUD_STORAGE_DIR / "token.json"
GDRIVE_FOLDER_NAME = "BookExtractor_Backups"


def _get_gdrive_service():
    """Returns authenticated Google Drive v3 service or None if not connected."""
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
    except ImportError:
        raise RuntimeError(
            "Google Drive libraries installed nahi hain. "
            "Run: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"
        )

    creds = None
    if GDRIVE_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(GDRIVE_TOKEN_FILE), GDRIVE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            GDRIVE_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        else:
            return None
    return build("drive", "v3", credentials=creds)


def _get_or_create_gdrive_folder(service, folder_name: str = GDRIVE_FOLDER_NAME) -> str:
    query = (
        f"name = '{folder_name}' and "
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    res = service.files().list(q=query, spaces="drive", fields="files(id, name)", pageSize=5).execute()
    files = res.get("files", [])
    if files:
        return files[0]["id"]
    meta = {
        "name": folder_name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    created = service.files().create(body=meta, fields="id").execute()
    return created["id"]


def _upload_file_to_gdrive_api(local_path: Path, mime_type: str = "application/octet-stream") -> Optional[Dict[str, str]]:
    """Uploads a local file directly to the user's Google Drive using Drive API v3."""
    try:
        service = _get_gdrive_service()
        if not service:
            return None
        from googleapiclient.http import MediaFileUpload
        folder_id = _get_or_create_gdrive_folder(service, GDRIVE_FOLDER_NAME)
        media = MediaFileUpload(str(local_path), mimetype=mime_type, resumable=True)
        meta = {"name": local_path.name, "parents": [folder_id]}
        uploaded = service.files().create(
            body=meta,
            media_body=media,
            fields="id, name, webViewLink",
        ).execute()
        return {
            "id": uploaded.get("id", ""),
            "name": uploaded.get("name", local_path.name),
            "webViewLink": uploaded.get("webViewLink", ""),
        }
    except Exception as exc:
        return {"error": str(exc)}


@app.get("/api/gdrive-api/status")
async def gdrive_api_status():
    has_creds = GDRIVE_CREDENTIALS_FILE.exists()
    connected = False
    account_email = ""
    error_msg = ""
    if GDRIVE_TOKEN_FILE.exists():
        try:
            service = _get_gdrive_service()
            if service:
                about = service.about().get(fields="user(emailAddress,displayName)").execute()
                user = about.get("user", {})
                connected = True
                account_email = user.get("emailAddress", "")
        except Exception as exc:
            error_msg = str(exc)
    return {
        "has_credentials_json": has_creds,
        "connected": connected,
        "email": account_email,
        "folder_name": GDRIVE_FOLDER_NAME,
        "error": error_msg,
    }


@app.post("/api/gdrive-api/upload-credentials")
async def gdrive_api_upload_credentials(file: UploadFile = File(...)):
    if not file or not file.filename.endswith(".json"):
        return JSONResponse(status_code=400, content={"error": "Valid credentials.json file upload karein."})
    content = await file.read()
    try:
        parsed = _json.loads(content.decode("utf-8"))
        if "installed" not in parsed and "web" not in parsed:
            return JSONResponse(status_code=400, content={"error": "Invalid OAuth client credentials.json format."})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"error": f"JSON parse error: {exc}"})
    GDRIVE_CREDENTIALS_FILE.write_bytes(content)
    return {"saved": True, "filename": file.filename}


@app.post("/api/gdrive-api/connect")
async def gdrive_api_connect():
    if not GDRIVE_CREDENTIALS_FILE.exists():
        return JSONResponse(
            status_code=400,
            content={"error": "Pehle Google Cloud Console se download ki gayi credentials.json upload karein."},
        )
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        return JSONResponse(
            status_code=500,
            content={"error": "Run: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"},
        )
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(GDRIVE_CREDENTIALS_FILE), GDRIVE_SCOPES)
        creds = flow.run_local_server(port=0)
        GDRIVE_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        service = _get_gdrive_service()
        about = service.about().get(fields="user(emailAddress,displayName)").execute()
        email = about.get("user", {}).get("emailAddress", "")
        return {"connected": True, "email": email, "folder_name": GDRIVE_FOLDER_NAME}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@app.post("/api/gdrive-api/disconnect")
async def gdrive_api_disconnect():
    if GDRIVE_TOKEN_FILE.exists():
        GDRIVE_TOKEN_FILE.unlink()
    return {"connected": False}


@app.get("/api/gdrive-api/files")
async def gdrive_api_list_files():
    try:
        service = _get_gdrive_service()
        if not service:
            return JSONResponse(status_code=401, content={"error": "Google Drive connected nahi hai."})
        folder_id = _get_or_create_gdrive_folder(service, GDRIVE_FOLDER_NAME)
        res = service.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="files(id, name, size, modifiedTime, webViewLink)",
            orderBy="modifiedTime desc",
            pageSize=50,
        ).execute()
        return {"folder_name": GDRIVE_FOLDER_NAME, "files": res.get("files", [])}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@app.post("/api/gdrive-api/backup-now")
async def gdrive_api_backup_now(
    room: str = Form("DEFAULT"),
    created_by: str = Form("Operator"),
    state_json: str = Form(""),
):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_id = uuid.uuid4().hex[:10]
    zip_name = f"Backup_{room}_{stamp}_{file_id}.zip"
    zip_path = CLOUD_STORAGE_DIR / zip_name

    with _zipfile.ZipFile(zip_path, "w", _zipfile.ZIP_DEFLATED) as zf:
        if state_json.strip():
            zf.writestr("workspace_state_snapshot.json", state_json)
        if CHECKPOINT_FILE.exists():
            zf.write(CHECKPOINT_FILE, arcname="progress_checkpoint.json")
        if CLOUD_INDEX_FILE.exists():
            zf.write(CLOUD_INDEX_FILE, arcname="cloud_files_index.json")
        for f in CLOUD_STORAGE_DIR.iterdir():
            if f.is_file() and not f.name.startswith("Backup_") and f.name not in ("backup_config.json", "credentials.json", "token.json"):
                zf.write(f, arcname=f"stored_files/{f.name}")

    gdrive_res = _upload_file_to_gdrive_api(zip_path, mime_type="application/zip")
    entry = {
        "id": file_id,
        "name": zip_name,
        "stored_name": zip_name,
        "size": zip_path.stat().st_size,
        "content_type": "application/zip",
        "room": (room or "DEFAULT").strip().upper(),
        "uploaded_by": (created_by or "Operator").strip(),
        "note": "Full Backup Snapshot" + (" • Uploaded to Google Drive API" if gdrive_res and gdrive_res.get("id") else ""),
        "uploaded_at": datetime.now().isoformat(),
    }
    items = _load_cloud_files_index()
    items.insert(0, entry)
    _save_cloud_files_index(items)
    return {"file": entry, "gdrive_api": gdrive_res}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
