import re
import asyncio
from typing import List, Dict, Any, Optional
from urllib.parse import quote_plus, urljoin
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from playwright.async_api import async_playwright, Page

app = FastAPI(title="Amazon.in & Amazon.com Book Extractor Helper")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SKIP_BINDING_KEYWORDS = (
    "large print", "large type", "audio cd", "audiobook", "audible", "mp3 cd", "cd-rom", "board book"
)


class IsbnRequest(BaseModel):
    isbns: List[str]
    domain: str = "amazon.in"
    source: str = "isbn working"


class LinkRequest(BaseModel):
    links: List[str]
    domain: str = "amazon.in"
    site_mode: str = "amazon.in"
    source: str = "link working"


class TitleAuthorItem(BaseModel):
    title: str
    author: str = ""


class TitleAuthorRequest(BaseModel):
    items: List[TitleAuthorItem]
    domain: str = "amazon.in"
    source: str = "title+author working"


class UspsRequest(BaseModel):
    tracking_ids: List[str]
    source: str = "usps tracking"


def clean_isbn(val: str) -> str:
    return re.sub(r"[^0-9Xx]", "", str(val or "")).upper()


def is_skipped_binding(text: str) -> bool:
    low = str(text or "").lower()
    return any(k in low for k in SKIP_BINDING_KEYWORDS)


def normalize_sales_rank(raw_rank: str) -> str:
    digits = re.findall(r"[0-9][0-9,]*", str(raw_rank or ""))
    return digits[0].replace(",", "") if digits else ""


def parse_price_and_currency(raw_price: str, domain: str):
    txt = str(raw_price or "").strip()
    currency = "INR" if "amazon.in" in domain else "USD"
    if "₹" in txt or "INR" in txt.upper():
        currency = "INR"
    elif "$" in txt or "USD" in txt.upper():
        currency = "USD"
    m = re.search(r"[0-9][0-9,]*(?:\.[0-9]{1,2})?", txt)
    price = m.group(0).replace(",", "") if m else ""
    return currency, price


async def extract_page_details(page: Page, domain: str, source_label: str) -> Optional[Dict[str, Any]]:
    data: Dict[str, Any] = {
        "source": source_label,
        "isbn": "",
        "title": "",
        "author": "",
        "binding": "",
        "publisher": "",
        "weight": "",
        "pubDate": "",
        "currency": "INR" if "amazon.in" in domain else "USD",
        "price": "",
        "salesRank": "",
        "site": domain,
    }

    title_el = await page.query_selector("#productTitle")
    if title_el:
        data["title"] = (await title_el.inner_text()).strip()

    author_els = await page.query_selector_all("#bylineInfo .author a.a-link-normal, #bylineInfo a.contributorNameID")
    if author_els:
        authors: List[str] = []
        for a in author_els:
            t = (await a.inner_text()).strip()
            if t and t not in authors:
                authors.append(t)
        data["author"] = ", ".join(authors)

    binding_el = await page.query_selector(
        "#productSubtitle, #tmmSwatches .swatchElement.selected .slot-title span, #tmmSwatches .a-button-selected .a-button-text span"
    )
    if binding_el:
        b_raw = (await binding_el.inner_text()).strip().split("–")[0].strip()
        if is_skipped_binding(b_raw):
            return None
        data["binding"] = b_raw

    price_el = await page.query_selector(
        "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen, "
        "#corePrice_feature_div .a-price .a-offscreen, "
        "#tmmSwatches .swatchElement.selected .slot-price span, "
        "#priceblock_ourprice, #price"
    )
    if price_el:
        curr, pr = parse_price_and_currency((await price_el.inner_text()).strip(), domain)
        data["currency"] = curr
        data["price"] = pr

    detail_rows = await page.query_selector_all("#detailBullets_feature_div li, #productDetails_detailBullets_sections1 tr")
    isbn13 = ""
    isbn10 = ""
    for row in detail_rows:
        txt = re.sub(r"\s+", " ", (await row.inner_text())).strip()
        low = txt.lower()
        if is_skipped_binding(txt) and not data["binding"]:
            return None
        if "isbn-13" in low:
            m = re.search(r"97[89][- ]?[0-9]{10}", txt)
            if m:
                isbn13 = clean_isbn(m.group(0))
        elif "isbn-10" in low:
            m = re.search(r"\b[0-9]{9}[0-9Xx]\b", txt)
            if m:
                isbn10 = clean_isbn(m.group(0))
        elif "publisher" in low:
            parts = txt.split(":", 1)
            val = parts[1].strip() if len(parts) > 1 else txt
            dm = re.search(r"\(([^)]+)\)", val)
            if dm and not data["pubDate"]:
                data["pubDate"] = dm.group(1).strip()
            data["publisher"] = re.sub(r"\([^)]*\)", "", val).strip()
        elif "publication date" in low:
            parts = txt.split(":", 1)
            data["pubDate"] = parts[1].strip() if len(parts) > 1 else txt
        elif "item weight" in low or "weight" in low:
            parts = txt.split(":", 1)
            data["weight"] = parts[1].strip() if len(parts) > 1 else txt
        elif "best sellers rank" in low:
            parts = txt.split(":", 1)
            data["salesRank"] = normalize_sales_rank(parts[1].strip() if len(parts) > 1 else txt)

    data["isbn"] = isbn13 or isbn10
    return data


async def collect_binding_urls(page: Page, domain: str) -> List[str]:
    urls = [page.url]
    swatches = await page.query_selector_all("#tmmSwatches a[href], #twister a[href]")
    for sw in swatches:
        href = (await sw.get_attribute("href") or "").strip()
        label = (await sw.inner_text() or "").strip()
        if is_skipped_binding(label):
            continue
        if href and not href.startswith("javascript:"):
            full = urljoin(f"https://www.{domain}", href)
            if full not in urls:
                urls.append(full)
    return urls[:8]


async def find_first_product_url(page: Page, query: str, domain: str) -> Optional[str]:
    search_url = f"https://www.{domain}/s?k={quote_plus(query)}&i=stripbooks"
    await page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(1.5)
    selectors = [
        "div[data-component-type='s-search-result'][data-asin] h2 a[href]",
        "div.s-result-item[data-asin] a[href*='/dp/']",
        "a.a-link-normal[href*='/dp/']",
    ]
    for sel in selectors:
        els = await page.query_selector_all(sel)
        for el in els:
            href = (await el.get_attribute("href") or "").strip()
            if href and not href.startswith("javascript:") and ("/dp/" in href or "/gp/product/" in href):
                return urljoin(f"https://www.{domain}", href)
    return None


@app.get("/health")
async def health():
    return {"ok": True, "sites": ["amazon.in", "amazon.com"]}


@app.post("/api/process-isbns")
async def process_isbns(req: IsbnRequest):
    domain = req.domain if req.domain in ("amazon.in", "amazon.com") else "amazon.in"
    rows: List[Dict[str, Any]] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        page = await browser.new_page()
        try:
            for raw in req.isbns:
                code = clean_isbn(raw)
                if not code:
                    continue
                prod_url = await find_first_product_url(page, code, domain)
                if not prod_url:
                    rows.append({"source": req.source, "isbn": code, "title": f"Not Found on {domain}", "site": domain})
                    continue
                b_urls = await collect_binding_urls(page, domain)
                for idx, b_url in enumerate(b_urls):
                    if idx > 0 and b_url != page.url:
                        await page.goto(b_url, wait_until="domcontentloaded", timeout=30000)
                        await asyncio.sleep(1.0)
                    det = await extract_page_details(page, domain, req.source)
                    if not det:
                        continue
                    if not det.get("isbn"):
                        det["isbn"] = code
                    if det.get("title"):
                        rows.append(det)
        finally:
            await browser.close()
    return {"results": rows}


@app.post("/api/process-links")
async def process_links(req: LinkRequest):
    domain = req.domain if req.domain in ("amazon.in", "amazon.com") else "amazon.in"
    rows: List[Dict[str, Any]] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        page = await browser.new_page()
        try:
            for raw_link in req.links:
                lnk = str(raw_link or "").strip()
                if not lnk:
                    continue
                target_dom = domain
                if "amazon.com" in lnk:
                    target_dom = "amazon.com"
                elif "amazon.in" in lnk:
                    target_dom = "amazon.in"
                await page.goto(lnk, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(1.5)
                book_links: List[str] = []
                if "/dp/" in lnk or "/gp/product/" in lnk:
                    book_links = [lnk]
                else:
                    anchors = await page.query_selector_all("a[href*='/dp/'], a[href*='/gp/product/']")
                    for a in anchors:
                        href = (await a.get_attribute("href") or "").strip()
                        if href and not href.startswith("javascript:"):
                            full = urljoin(f"https://www.{target_dom}", href).split("?")[0]
                            if full not in book_links:
                                book_links.append(full)
                            if len(book_links) >= 25:
                                break
                for b_url in book_links:
                    await page.goto(b_url, wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(1.0)
                    b_urls = await collect_binding_urls(page, target_dom)
                    for idx, u in enumerate(b_urls):
                        if idx > 0 and u != page.url:
                            await page.goto(u, wait_until="domcontentloaded", timeout=30000)
                            await asyncio.sleep(1.0)
                        det = await extract_page_details(page, target_dom, req.source)
                        if det and det.get("title"):
                            rows.append(det)
        finally:
            await browser.close()
    return {"results": rows}


@app.post("/api/process-title-author")
async def process_title_author(req: TitleAuthorRequest):
    domain = req.domain if req.domain in ("amazon.in", "amazon.com") else "amazon.in"
    rows: List[Dict[str, Any]] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        page = await browser.new_page()
        try:
            for item in req.items:
                query = f"{item.title} {item.author}".strip()
                if not query:
                    continue
                prod_url = await find_first_product_url(page, query, domain)
                if not prod_url:
                    rows.append({
                        "source": req.source, "isbn": "", "title": item.title,
                        "author": item.author, "site": domain, "binding": "Not Found"
                    })
                    continue
                b_urls = await collect_binding_urls(page, domain)
                for idx, b_url in enumerate(b_urls):
                    if idx > 0 and b_url != page.url:
                        await page.goto(b_url, wait_until="domcontentloaded", timeout=30000)
                        await asyncio.sleep(1.0)
                    det = await extract_page_details(page, domain, req.source)
                    if det and det.get("title"):
                        if not det.get("author") and item.author:
                            det["author"] = item.author
                        rows.append(det)
        finally:
            await browser.close()
    return {"results": rows}


@app.post("/api/process-usps")
async def process_usps(req: UspsRequest):
    cleaned = [re.sub(r"[^A-Za-z0-9]", "", str(t or "")).upper() for t in req.tracking_ids]
    cleaned = [c for c in cleaned if c]
    results = [
        {"source": req.source, "trackingId": cid, "status": "Queued via Local Helper", "site": "usps.com"}
        for cid in cleaned
    ]
    return {"results": results}
