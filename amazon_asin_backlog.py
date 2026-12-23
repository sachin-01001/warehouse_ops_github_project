import asyncio
import os
import random
import re
import sys
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from playwright.async_api import Page, async_playwright

# =========================
# CONFIG
# =========================
INPUT_URL = os.getenv("TARGET_URL", "").strip()
TARGET_BINDING = os.getenv("TARGET_BINDING", "Paperback").strip()  # e.g., Paperback, Hardcover
OUTPUT_FILE = "amazon_backlog_output.xlsx"
CHECKPOINT_FILE = "checkpoint_asins.csv"
HEADLESS = True  # Set False if you want to watch browser or solve captcha manually
MAX_SCROLL_ROUNDS = 15
SAVE_EVERY_N = 5
NAV_TIMEOUT_MS = 35000
RETRY_LIMIT = 2

ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?]|$)", re.I)


def extract_asin_from_url(url: str) -> str:
    if not url:
        return ""
    m = ASIN_RE.search(url)
    return m.group(1).upper() if m else ""


def clean_text(text: Optional[str]) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def load_processed_asins(checkpoint_path: str) -> set:
    if not os.path.exists(checkpoint_path):
        return set()
    try:
        df = pd.read_csv(checkpoint_path, dtype=str)
        if "source_asin" in df.columns:
            # Retry non-OK rows if user re-runs, skip only OK rows
            ok_df = df[df["status"] == "OK"]
            return set(ok_df["source_asin"].dropna().str.upper().tolist())
    except Exception:
        pass
    return set()


def save_rows_to_checkpoint(rows: List[Dict], checkpoint_path: str) -> None:
    if not rows:
        return
    df_new = pd.DataFrame(rows)
    if os.path.exists(checkpoint_path):
        df_old = pd.read_csv(checkpoint_path, dtype=str)
        df = pd.concat([df_old, df_new], ignore_index=True)
        df.drop_duplicates(subset=["source_asin"], keep="last", inplace=True)
    else:
        df = df_new
    df.to_csv(checkpoint_path, index=False, encoding="utf-8-sig")


def export_styled_excel(checkpoint_path: str, output_xlsx: str) -> None:
    if not os.path.exists(checkpoint_path):
        print("No data to export yet.")
        return

    df = pd.read_csv(checkpoint_path, dtype=str).fillna("")
    seen_resolved = {}
    statuses = []
    for _, row in df.iterrows():
        st = row.get("status", "")
        r_asin = row.get("resolved_asin", "").strip().upper()
        if st == "OK" and r_asin:
            if r_asin in seen_resolved:
                statuses.append("DUPLICATE_RESOLVED")
            else:
                seen_resolved[r_asin] = True
                statuses.append("OK")
        else:
            statuses.append(st)
    df["status"] = statuses

    df.to_excel(output_xlsx, index=False, sheet_name="Books Data")

    wb = load_workbook(output_xlsx)
    ws = wb["Books Data"]

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    ok_fill = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
    warn_fill = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    err_fill = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")

    for col_idx in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    status_col = None
    for idx, col in enumerate(df.columns, start=1):
        if col == "status":
            status_col = idx
            break

    if status_col:
        for r in range(2, ws.max_row + 1):
            val = str(ws.cell(row=r, column=status_col).value or "")
            if val == "OK":
                ws.cell(row=r, column=status_col).fill = ok_fill
            elif val in ("BINDING_MISMATCH", "DUPLICATE_RESOLVED", "NO_PAPERBACK_AVAILABLE"):
                ws.cell(row=r, column=status_col).fill = warn_fill
            else:
                ws.cell(row=r, column=status_col).fill = err_fill

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = str(cell.value or "")
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(output_xlsx)
    print(f"[EXPORT] Saved styled Excel: {output_xlsx} ({len(df)} rows)")


async def collect_asins_from_page(page: Page) -> List[str]:
    last_height = 0
    for _ in range(MAX_SCROLL_ROUNDS):
        await page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
        await asyncio.sleep(1.0)
        new_height = await page.evaluate("document.body.scrollHeight")
        if new_height == last_height:
            break
        last_height = new_height

    asins: List[str] = await page.evaluate(
        """() => {
            const found = [];
            const seen = new Set();
            const add = (val) => {
                if (!val) return;
                const a = val.trim().toUpperCase();
                if (/^[A-Z0-9]{10}$/.test(a) && !seen.has(a)) {
                    seen.add(a);
                    found.push(a);
                }
            };
            document.querySelectorAll('[data-asin]').forEach(el => {
                const v = el.getAttribute('data-asin');
                if (v && v.length === 10) add(v);
            });
            document.querySelectorAll('a[href*="/dp/"], a[href*="/gp/product/"]').forEach(a => {
                const href = a.getAttribute('href') || '';
                const m = href.match(/\\/(?:dp|gp\\/product)\\/([A-Z0-9]{10})(?:[/?]|$)/i);
                if (m) add(m[1]);
            });
            return found;
        }"""
    )
    return list(dict.fromkeys(asins))


async def get_current_page_state(page: Page) -> Dict[str, str]:
    """Reads current ASIN, URL, and active binding on the loaded product page."""
    return await page.evaluate(
        """() => {
            const txt = (sel) => {
                const el = document.querySelector(sel);
                return el ? el.innerText.replace(/\\s+/g, ' ').trim() : '';
            };
            const asinInput = (document.querySelector('#ASIN') || {}).value || '';
            const selectedSwatch =
                txt('#tmmSwatches .swatchElement.selected .slot-title') ||
                txt('#tmmSwatches .swatchElement.selected') ||
                txt('[id^="tmm-grid-swatch-"].selected') ||
                txt('#formats .a-button-selected') ||
                txt('#productSubtitle');
            return {
                asin: asinInput.trim().toUpperCase(),
                binding: selectedSwatch,
                url: window.location.href
            };
        }"""
    )


async def switch_to_binding(page: Page, target_binding: str) -> Tuple[bool, str]:
    """
    Finds target_binding (e.g. Paperback) across all Amazon swatch layouts:
    1. #tmmSwatches .swatchElement
    2. #tmm-grid-swatch-PAPERBACK / #tmm-grid-swatch-HARDCOVER
    3. #formats / #mediaTabs_feature_div / any format button
    Clicks and verifies that URL or #ASIN actually shifted away from Kindle.
    """
    target_lower = target_binding.lower()
    initial_state = await get_current_page_state(page)
    initial_asin = initial_state["asin"] or extract_asin_from_url(page.url)

    # Already on target binding?
    if target_lower in initial_state["binding"].lower() and "kindle" not in initial_state["binding"].lower():
        return True, initial_state["binding"]

    # Locate candidate swatch elements via DOM inspection
    candidate = await page.evaluate(
        """(targetLower) => {
            const selectors = [
                '#tmmSwatches .swatchElement',
                '[id^="tmm-grid-swatch-"]',
                '#formats .swatchElement',
                '#formats li',
                '#mediaTabs_feature_div li',
                '#twisterContainer .swatchElement'
            ];
            const nodes = [];
            selectors.forEach(sel => {
                document.querySelectorAll(sel).forEach(el => nodes.push(el));
            });

            for (const el of nodes) {
                const rawText = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                const lower = rawText.toLowerCase();
                if (!lower.includes(targetLower)) continue;

                // Mark element temporarily so Playwright can click it reliably
                el.setAttribute('data-codex-target-swatch', '1');

                // Extract href if available inside
                const link = el.tagName === 'A' ? el : el.querySelector('a[href]');
                const href = link ? (link.getAttribute('href') || '') : '';
                const dataUrl = el.getAttribute('data-a-button-url') || (link ? link.getAttribute('data-a-button-url') : '') || '';
                return {
                    found: true,
                    text: rawText,
                    href: href,
                    dataUrl: dataUrl
                };
            }
            return { found: false, text: '', href: '', dataUrl: '' };
        }""",
        target_lower,
    )

    if not candidate.get("found"):
        return False, f"NO_{target_binding.upper()}_AVAILABLE (Current: {initial_state['binding']})"

    # Method 1: Click the marked swatch element directly
    target_loc = page.locator('[data-codex-target-swatch="1"]').first
    try:
        clickable = target_loc.locator("a, button, .a-button-text, .slot-title").first
        if await clickable.count() > 0:
            await clickable.click(timeout=8000)
        else:
            await target_loc.click(timeout=8000)
    except Exception:
        pass

    # Wait up to 6 seconds for ASIN or URL to change
    for _ in range(12):
        await asyncio.sleep(0.5)
        now_state = await get_current_page_state(page)
        now_asin = now_state["asin"] or extract_asin_from_url(page.url)
        if now_asin and now_asin != initial_asin:
            return True, now_state["binding"]
        if target_lower in now_state["binding"].lower() and "kindle" not in now_state["binding"].lower():
            return True, now_state["binding"]

    # Method 2: Direct URL fallback if click didn't trigger navigation
    raw_href = candidate.get("href") or candidate.get("dataUrl") or ""
    if raw_href and not raw_href.startswith("javascript"):
        full_url = urljoin("https://www.amazon.in", raw_href)
        await page.goto(full_url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await asyncio.sleep(2.0)
        after_state = await get_current_page_state(page)
        if target_lower in after_state["binding"].lower() and "kindle" not in after_state["binding"].lower():
            return True, after_state["binding"]

    final_state = await get_current_page_state(page)
    is_matched = target_lower in final_state["binding"].lower() and "kindle" not in final_state["binding"].lower()
    return is_matched, final_state["binding"]


async def parse_product_details(page: Page) -> Dict[str, str]:
    data = await page.evaluate(
        """() => {
            const txt = (sel) => {
                const el = document.querySelector(sel);
                return el ? el.innerText.replace(/\\s+/g, ' ').trim() : '';
            };

            const title = txt('#productTitle');
            const author = Array.from(document.querySelectorAll('#bylineInfo .author a'))
                .map(a => a.innerText.trim()).filter(Boolean).join(', ');

            const price =
                txt('#tmmSwatches .swatchElement.selected .slot-price') ||
                txt('[id^="tmm-grid-swatch-"].selected .slot-price') ||
                txt('.a-price .a-offscreen') ||
                txt('#price');

            let binding =
                txt('#tmmSwatches .swatchElement.selected .slot-title') ||
                txt('[id^="tmm-grid-swatch-"].selected .slot-title') ||
                txt('#formats .a-button-selected') ||
                txt('#productSubtitle');

            const details = {};
            document.querySelectorAll('#detailBullets_feature_div li, #productDetails_detailBullets_sections1 tr').forEach(el => {
                const t = el.innerText.replace(/\\s+/g, ' ').trim();
                if (t.includes(':')) {
                    const parts = t.split(':');
                    const k = parts[0].replace(/[\\u200e\\u200f]/g, '').trim().toLowerCase();
                    const v = parts.slice(1).join(':').replace(/[\\u200e\\u200f]/g, '').trim();
                    details[k] = v;
                } else {
                    const th = el.querySelector('th');
                    const td = el.querySelector('td');
                    if (th && td) {
                        details[th.innerText.trim().toLowerCase()] = td.innerText.replace(/\\s+/g, ' ').trim();
                    }
                }
            });

            const bodyText = document.body.innerText || '';
            let salesRank = '';
            const rankMatch = bodyText.match(/Best Sellers Rank[:\\s]+([^\\n]+)/i);
            if (rankMatch) salesRank = rankMatch[1].trim();

            return {
                title,
                author,
                price,
                binding,
                publisher: details['publisher'] || '',
                language: details['language'] || '',
                isbn10: details['isbn-10'] || '',
                isbn13: details['isbn-13'] || '',
                pages: details['paperback'] || details['hardcover'] || details['print length'] || '',
                weight: details['item weight'] || '',
                dimensions: details['dimensions'] || '',
                pub_date: details['publication date'] || '',
                sales_rank: salesRank || details['best sellers rank'] || '',
                page_asin: ((document.querySelector('#ASIN') || {}).value || '').trim().toUpperCase()
            };
        }"""
    )
    return data


async def process_asin(page: Page, source_asin: str, target_binding: str) -> Dict[str, str]:
    url = f"https://www.amazon.in/dp/{source_asin}"
    base_row = {
        "source_asin": source_asin,
        "resolved_asin": "",
        "requested_binding": target_binding,
        "resolved_binding": "",
        "title": "",
        "author": "",
        "publisher": "",
        "price": "",
        "isbn10": "",
        "isbn13": "",
        "pages": "",
        "language": "",
        "weight": "",
        "dimensions": "",
        "pub_date": "",
        "sales_rank": "",
        "product_url": url,
        "status": "FAILED",
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    for attempt in range(1, RETRY_LIMIT + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            await asyncio.sleep(random.uniform(1.5, 2.5))

            content = await page.content()
            if "Enter the characters you see below" in content or "Sorry, we just need to make sure you're not a robot" in content:
                base_row["status"] = "CAPTCHA"
                return base_row

            matched, resolved_binding_text = await switch_to_binding(page, target_binding)
            details = await parse_product_details(page)

            resolved_asin = (
                details.get("page_asin", "")
                or extract_asin_from_url(page.url)
                or source_asin
            )
            final_binding = clean_text(details.get("binding") or resolved_binding_text)

            # Strict guard: never mark OK if Kindle is still loaded when Paperback was requested
            if target_binding.lower() not in final_binding.lower() or "kindle" in final_binding.lower():
                matched = False

            status_val = "OK" if matched else (
                "NO_PAPERBACK_AVAILABLE" if "NO_" in resolved_binding_text else "BINDING_MISMATCH"
            )

            base_row.update(
                {
                    "resolved_asin": resolved_asin,
                    "resolved_binding": final_binding,
                    "title": details.get("title", ""),
                    "author": details.get("author", ""),
                    "publisher": details.get("publisher", ""),
                    "price": details.get("price", ""),
                    "isbn10": details.get("isbn10", ""),
                    "isbn13": details.get("isbn13", ""),
                    "pages": details.get("pages", ""),
                    "language": details.get("language", ""),
                    "weight": details.get("weight", ""),
                    "dimensions": details.get("dimensions", ""),
                    "pub_date": details.get("pub_date", ""),
                    "sales_rank": details.get("sales_rank", ""),
                    "product_url": f"https://www.amazon.in/dp/{resolved_asin}",
                    "status": status_val,
                }
            )
            return base_row

        except Exception as e:
            if attempt == RETRY_LIMIT:
                base_row["status"] = f"ERROR: {str(e)[:60]}"
            await asyncio.sleep(1.5)

    return base_row


async def main() -> None:
    target_url = INPUT_URL
    if not target_url:
        target_url = input("Amazon listing/search URL paste karein: ").strip()
    if not target_url:
        print("URL empty hai. Exiting.")
        sys.exit(1)

    target_binding = TARGET_BINDING
    print(f"\n[1/4] Opening URL: {target_url}")
    print(f"[INFO] Target Binding: {target_binding} | Headless: {HEADLESS}")

    processed = load_processed_asins(CHECKPOINT_FILE)
    if processed:
        print(f"[RESUME] Checkpoint mein {len(processed)} OK ASINs pehle se done hain (non-OK retry honge).")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=HEADLESS)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/128.0.0.0 Safari/537.36"
            ),
            locale="en-IN",
        )
        page = await context.new_page()

        await page.goto(target_url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await asyncio.sleep(2.0)

        print("[2/4] Scanning loaded page & collecting unique ASINs...")
        all_asins = await collect_asins_from_page(page)
        print(f"[INFO] Total unique ASINs collected: {len(all_asins)}")

        pending_asins = [a for a in all_asins if a not in processed]
        print(f"[3/4] Pending ASINs to extract: {len(pending_asins)}")

        batch_rows: List[Dict] = []
        for idx, asin in enumerate(pending_asins, start=1):
            print(f"   ({idx}/{len(pending_asins)}) source={asin} ...", end=" ")
            row = await process_asin(page, asin, target_binding)
            print(f"-> resolved={row['resolved_asin']} | binding={row['resolved_binding']} | {row['status']}")
            batch_rows.append(row)

            if len(batch_rows) >= SAVE_EVERY_N:
                save_rows_to_checkpoint(batch_rows, CHECKPOINT_FILE)
                batch_rows.clear()

            if row["status"] == "CAPTCHA":
                print("[STOP] Captcha detected! Progress saved.")
                break

            await asyncio.sleep(random.uniform(1.0, 2.0))

        if batch_rows:
            save_rows_to_checkpoint(batch_rows, CHECKPOINT_FILE)

        await browser.close()

    print("[4/4] Exporting styled Excel report...")
    export_styled_excel(CHECKPOINT_FILE, OUTPUT_FILE)
    print("[DONE] Kaam poora ho gaya!")


if __name__ == "__main__":
    asyncio.run(main())
