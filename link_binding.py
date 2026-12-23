# -*- coding: utf-8 -*-
"""link_binding.py - SIRF Link Working ke liye. ISBN / Title+Author / Top-N ise use nahi karte.

Listing se mila ASIN kholo -> usi book ke format tiles se Hardcover / Paperback / Board book
dhoondo -> har binding par switch karke data nikalo. Kindle / audio / large print ka data nahi.
Spanish / French / German jaise edition skip.
"""
import os
import re
from typing import Dict, List, Optional, Set, Tuple

from bs4 import BeautifulSoup

import worker as W

BASE = "https://www.amazon.com"
MKT = "amazon.com"
DEBUG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "link_debug")
DEBUG_MAX = 10

# Sirf is book ka format area (doosri books ke carousel / "other editions" yahan nahi aate)
FORMAT_AREA = ("#tmmSwatches, [id^='tmm-grid-swatch'], #formats, #mediaTabs_tabSet, "
               "#twister-plus-inline-twister, #MediaMatrix")
_HREF_ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})")
_SWATCH_REF = re.compile(r"tmm_([a-z]+)_(?:meta_binding_)?(?:swatch|title)", re.I)
_PRINT_REF = {"hrd": "hardcover", "pap": "paperback", "mmp": "paperback", "bbk": "board book", "brd": "board book"}
_ORDER = {"hardcover": 0, "paperback": 1, "board book": 2}
_EDITION_RE = re.compile(
    r"\b(spanish|german|french|italian|portuguese|dutch|japanese|chinese|korean|arabic|russian|hindi|polish|"
    r"turkish|swedish|danish|norwegian|hebrew|greek|vietnamese)\s+(language\s+)?edition\b"
    r"|\bedición\b|\bédition\s+française\b|\bausgabe\b|\bedizione\b|\bedição\b", re.I)


def is_foreign_text(text: str) -> bool:
    """Sirf "French Edition" jaisa likha ho tab. "The French Chef" English hi hai."""
    return bool(_EDITION_RE.search(text or ""))


def foreign_hint_asins(html: str) -> Set[str]:
    """Listing / slider me jin links ya cover par "X Edition" likha hai unke ASIN (inhe kholna nahi)."""
    out: Set[str] = set()
    for a in BeautifulSoup(html or "", "lxml").select("a[href*='/dp/'], a[href*='/gp/product/']"):
        m = _HREF_ASIN.search(a.get("href", ""))
        if not m:
            continue
        parts = [a.get_text(" ", strip=True), a.get("title", ""), a.get("aria-label", "")]
        parts += [i.get("alt", "") for i in a.select("img")]
        if is_foreign_text(" ".join(parts)):
            out.add(m.group(1))
    return out


def page_language(html: str) -> str:
    """'english' | 'foreign' | 'unknown'"""
    soup = BeautifulSoup(html or "", "lxml")
    head = " ".join(e.get_text(" ", strip=True) for e in soup.select("#productTitle, #productSubtitle"))
    if is_foreign_text(head):
        return "foreign"
    lang = W.quick_page_language(html).lower()
    if not lang:
        return "unknown"
    return "english" if lang.startswith("english") else "foreign"


def print_kind(text: str) -> str:
    """'hardcover' | 'paperback' | 'board book' | '' (Kindle / audio / large print / CD)"""
    low = W.clean_str(text).lower()
    if not low or W.is_large_print_or_blocked(low) or "kindle" in low or "audio" in low:
        return ""
    return next((k for k in _ORDER if k in low), "")


def is_kindle_page(html: str) -> bool:
    """Binding padh na paye to parser "Paperback" maan leta hai; Kindle page ko yahan pakdo."""
    soup = BeautifulSoup(html or "", "lxml")
    if soup.select_one("#ebooksProductTitle, #kindle-price, #ebooksProductSubtitle"):
        return True
    sel = soup.select("#productSubtitle, #tmmSwatches .swatchElement.selected, [id^='tmm-grid-swatch'].selected, "
                      "[id^='tmm-grid-swatch'].a-button-selected")
    return any("kindle" in e.get_text(" ", strip=True).lower() for e in sel)


def binding_links(html: str) -> Tuple[Dict[str, str], Set[str]]:
    """(print bindings {asin: kind}, is book ke saare format ASIN)."""
    soup = BeautifulSoup(html or "", "lxml")
    found: Dict[str, str] = {}
    family: Set[str] = set()

    def add(asin: str, kind: str):
        family.add(asin)
        if kind:
            found.setdefault(asin, kind)

    # 1) format tiles ke link. Amazon inme ref=tmm_<format>_swatch lagata hai.
    for a in soup.select("a[href]"):
        href = a.get("href", "")
        m, ref = _HREF_ASIN.search(href), _SWATCH_REF.search(href)
        if not m or not ref or "offer-listing" in href:
            continue
        text = a.get_text(" ", strip=True)
        if W.is_large_print_or_blocked(text):
            add(m.group(1), "")
        else:
            add(m.group(1), _PRINT_REF.get(ref.group(1).lower(), "") or print_kind(text))
    # 2) format area ke andar ke link (ref tag na ho tab)
    for area in soup.select(FORMAT_AREA):
        for a in area.select("a[href]"):
            m = _HREF_ASIN.search(a.get("href", ""))
            if m:
                tile = a.find_parent(["li"]) or a
                add(m.group(1), print_kind(tile.get_text(" ", strip=True)))
    # 3) purana finder + page ka embedded twister JSON
    for text, url in W.discover_binding_candidates(html, BASE):
        add(url.rsplit("/", 1)[-1], print_kind(text))
    for asin, label in W._twister_binding_map(html).items():
        add(asin, "" if is_foreign_text(label) else print_kind(label))
    return found, family


def expand_hidden_formats(page):
    """'See more formats' jaisa button (jo page nahi badalta) ho to khol do."""
    try:
        page.evaluate(
            r"""(area) => {
                document.querySelectorAll(area).forEach(box => {
                    box.querySelectorAll('a, button, [role="button"]').forEach(el => {
                        const t = (el.innerText || '').trim().toLowerCase();
                        const h = el.getAttribute('href') || '';
                        const stays = !h || h.startsWith('#') || h.startsWith('javascript');
                        if (stays && /(more|other|all)\s+formats?/.test(t)) el.click();
                    });
                });
            }""", FORMAT_AREA)
        page.wait_for_timeout(int(W.spd(500)))
    except Exception:
        pass


def click_to_find(page, start_url: str, skip_kinds: Set[str]) -> Dict[str, str]:
    """Jis binding tile me seedha link nahi hai use click karke ASIN nikalo."""
    out: Dict[str, str] = {}
    start = W._asin(start_url)
    tiles_sel = ", ".join(f"{s.strip()} {t}" for s in ("#tmmSwatches", "#formats", "#mediaTabs_tabSet", "#MediaMatrix")
                          for t in ("li", "[role='radio']")) + ", [id^='tmm-grid-swatch']"
    for kind in _ORDER:
        if kind in skip_kinds or W._stopped():
            continue
        try:
            tile = page.locator(tiles_sel).filter(has_text=re.compile(kind.replace(" ", r"\s*"), re.I)).first
            if not tile.count() or not print_kind(tile.inner_text(timeout=1500)):
                continue
            inner = tile.locator("a, button, [role='button']").first
            (inner if inner.count() else tile).click(timeout=2500)
            for _ in range(8):
                page.wait_for_timeout(500)
                m = _HREF_ASIN.search(page.url)
                box = page.locator("input#ASIN").first
                asin = m.group(1) if m and m.group(1) != start else (box.get_attribute("value") if box.count() else "")
                if asin and asin != start:
                    out[asin] = kind
                    break
            if out and not W.safe_goto_url(page, start_url):
                break
        except Exception:
            continue
    return out


def save_debug(page, asin: str):
    """Print binding na mile to sirf format area ka HTML rakho (agli baar fix karne ke liye)."""
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        if len(os.listdir(DEBUG_DIR)) >= DEBUG_MAX:
            return
        soup = BeautifulSoup(page.content(), "lxml")
        blocks = [str(e) for e in soup.select(FORMAT_AREA)]
        blocks += [str(a) for a in soup.select("a[href*='tmm_']")]
        with open(os.path.join(DEBUG_DIR, f"{asin}.html"), "w", encoding="utf-8") as f:
            f.write("\n".join(blocks) or "<!-- format area nahi mila -->")
    except Exception:
        pass


def extract_link_book(page, book_url: str, source_name: str) -> Tuple[List[dict], Set[str]]:
    """book_url pehle se khula hona chahiye. -> (print binding rows, is book ke saare format ASIN)."""
    start_asin = W._asin(book_url)
    start_url = f"{BASE}/dp/{start_asin}"
    html = page.content()
    if page_language(html) == "foreign":
        W._tl.skipped_lang = True
        W.update_progress(status_msg=f"Skip (non-English edition): {start_asin}")
        return [], {start_asin}

    expand_hidden_formats(page)
    W.reveal_binding_slider(page)
    html = page.content()
    found, family = binding_links(html)
    family.add(start_asin)

    # Khula hua page khud print binding ho to use bhi lo
    first = W.parse_product_page_dom(html, start_url, MKT, source_name)
    if first and print_kind(first.get("binding", "")) and not is_kindle_page(html):
        found[start_asin] = print_kind(first["binding"])
    else:
        found.pop(start_asin, None)

    if len(set(found.values())) < len(_ORDER):
        clicked = click_to_find(page, start_url, set(found.values()))
        found.update(clicked)
        family.update(clicked)

    print(f"[LINK] {start_asin}: print bindings = {found or 'koi nahi'}", flush=True)
    if not found:
        W.update_progress(status_msg=f"{start_asin}: Hardcover/Paperback/Board book nahi mila, data nahi liya")
        save_debug(page, start_asin)
        return [], family

    rows: List[dict] = []
    order = sorted(found, key=lambda a: (a != start_asin, _ORDER[found[a]]))   # khula page pehle
    for asin in order:
        if W._stopped():
            break
        url = f"{BASE}/dp/{asin}"
        if W._asin(page.url) != asin:
            W.update_progress(status_msg=f"{found[asin].title()} par switch: {asin}")
            if not W.safe_goto_url(page, url):
                continue
        html_b = page.content()
        lang = page_language(html_b)
        if lang != "english":
            if lang == "foreign":
                W._tl.skipped_lang = True
            W.update_progress(status_msg=f"Skip binding (language {lang}): {asin}")
            continue
        row = W.parse_product_page_dom(html_b, url, MKT, source_name)
        # page sach me wahi print binding dikha raha ho (Kindle par atka na ho)
        if not row or not print_kind(row.get("binding", "")) or is_kindle_page(html_b):
            continue
        row["_any_lang"] = True   # language upar check ho chuki; title ke shabd se dobara filter nahi
        rows.append(row)
    rows.sort(key=lambda r: _ORDER.get(print_kind(r["binding"]), 9))
    return rows, family
