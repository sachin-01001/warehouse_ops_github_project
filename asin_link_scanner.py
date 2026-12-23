# -*- coding: utf-8 -*-
"""asin_link_scanner.py - Add-on for Warehouse Ops & Universal Book Extractor Studio.

Scans Link Working pages (sliders, carousels, lazy bottom sections) for unique ASINs,
supports Top N pagination with auto-learned selectors, and performs strict /dp/<ASIN>
verification with binding-aware selection (blocking Kindle and Large Print).
"""
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ASIN_RE = re.compile(r"^(?:B0[A-Z0-9]{8}|[0-9]{9}[0-9X])$", re.I)
ASIN_IN_URL_RE = re.compile(r"/(?:dp|gp/product|product-reviews|aw/d)/([A-Z0-9]{10})", re.I)
BLOCKED_BINDINGS = ("kindle", "large print")
ALLOWED_BINDINGS = ("hardcover", "paperback", "board book")

DEFAULT_LEARNED = {
    "version": 1,
    "link_working": {
        "slider_selectors": [
            ".a-carousel-goto-nextpage",
            '[aria-label*="Next"]',
            ".carousel-next",
        ],
        "asin_selectors": [
            "[data-asin]",
            ".a-carousel-card",
            ".s-result-item",
            "[data-csa-c-asin]",
            'a[href*="/dp/"]',
            'a[href*="/gp/product/"]',
        ],
        "stats": {},
    },
    "top_n": {
        "list_selectors": [
            'div[data-component-type="s-search-result"]',
            ".s-result-item[data-asin]",
            "#zg-ordered-list .zg-item-immersion",
        ],
        "stats": {},
    },
    "binding_hits": {},
    "updated_at": None,
}


class StudioAutoLearner:
    def __init__(self, store_path: Optional[Path] = None) -> None:
        base = Path(__file__).resolve().parent
        self.path = Path(store_path) if store_path else (base / "learned_patterns.json")
        self._lock = threading.Lock()
        self.data = self._load()

    def _load(self) -> Dict:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged = json.loads(json.dumps(DEFAULT_LEARNED))
                    for k in ("link_working", "top_n"):
                        if isinstance(raw.get(k), dict):
                            merged[k].update(raw[k])
                    if isinstance(raw.get("binding_hits"), dict):
                        merged["binding_hits"].update(raw["binding_hits"])
                    return merged
            except Exception:
                pass
        return json.loads(json.dumps(DEFAULT_LEARNED))

    def save(self) -> None:
        with self._lock:
            self.data["updated_at"] = datetime.now(timezone.utc).isoformat()
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    def selectors_for(self, mode: str) -> List[str]:
        if mode == "top_n":
            sec = self.data["top_n"]
            items = list(sec.get("list_selectors", []))
        else:
            sec = self.data["link_working"]
            items = list(sec.get("asin_selectors", []))
        stats = sec.get("stats", {})
        return sorted(items, key=lambda s: stats.get(s, {}).get("hits", 0) - stats.get(s, {}).get("misses", 0), reverse=True)

    def slider_selectors(self) -> List[str]:
        return list(self.data["link_working"].get("slider_selectors", []))

    def record_outcome(self, mode: str, used_selectors: List[str], count: int) -> None:
        key = "top_n" if mode == "top_n" else "link_working"
        with self._lock:
            stats = self.data[key].setdefault("stats", {})
            for sel in used_selectors or []:
                st = stats.setdefault(sel, {"hits": 0, "misses": 0, "last_count": 0})
                if count > 0:
                    st["hits"] += 1
                    st["last_count"] = count
                else:
                    st["misses"] += 1
        self.save()

    def record_binding(self, binding: str) -> None:
        if not binding:
            return
        with self._lock:
            hits = self.data.setdefault("binding_hits", {})
            hits[binding] = int(hits.get(binding, 0)) + 1
        self.save()


def normalize_asin(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    s = str(val).strip().upper()
    return s if ASIN_RE.match(s) else None


def scroll_full_page_for_sliders(page, learner: Optional[StudioAutoLearner] = None, max_steps: int = 18, pause_ms: int = 450) -> None:
    sliders = learner.slider_selectors() if learner else [".a-carousel-goto-nextpage", '[aria-label*="Next"]', ".carousel-next"]
    last_h = 0
    for _ in range(max_steps):
        page.evaluate(
            r"""(selectors) => {
                for (const sel of selectors) {
                    const btns = document.querySelectorAll(sel);
                    btns.forEach((b, idx) => {
                        if (idx < 6 && !b.disabled) {
                            try { b.click(); } catch (e) {}
                        }
                    });
                }
            }""",
            sliders,
        )
        page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.85));")
        page.wait_for_timeout(pause_ms)
        curr_h = page.evaluate("document.body.scrollHeight")
        at_bottom = page.evaluate("(window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 120)")
        if at_bottom and curr_h == last_h:
            break
        last_h = curr_h
    page.evaluate("window.scrollTo(0, 0);")
    page.wait_for_timeout(200)


def extract_all_page_asins(page, mode: str = "link_working", learner: Optional[StudioAutoLearner] = None, include_sponsored: bool = False) -> List[str]:
    scroll_full_page_for_sliders(page, learner=learner)
    selectors = learner.selectors_for(mode) if learner else ["[data-asin]", ".a-carousel-card", ".s-result-item", 'a[href*="/dp/"]']
    payload = page.evaluate(
        r"""({ includeSponsored, selectors }) => {
            const out = [];
            const seen = new Set();
            const matched = [];
            const pushAsin = (v) => {
                if (!v) return;
                const s = String(v).trim().toUpperCase();
                if (/^(?:B0[A-Z0-9]{8}|[0-9]{9}[0-9X])$/.test(s) && !seen.has(s)) {
                    seen.add(s);
                    out.push(s);
                }
            };
            for (const sel of selectors) {
                let nodes = [];
                try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
                let hits = 0;
                for (const el of nodes) {
                    if (!includeSponsored) {
                        const sp = el.closest('[data-component-type="sp-sponsored-result"], .s-sponsored-label-info-icon');
                        if (sp) continue;
                    }
                    const prev = seen.size;
                    for (const attr of ['data-asin', 'data-csa-c-asin', 'data-default-asin']) {
                        pushAsin(el.getAttribute(attr));
                    }
                    const href = el.getAttribute('href') || (el.querySelector ? (el.querySelector('a[href*="/dp/"], a[href*="/gp/product/"]')?.getAttribute('href') || '') : '');
                    if (href) {
                        const m = href.match(/\/(?:dp|gp\/product|product-reviews|aw\/d)\/([A-Z0-9]{10})/i);
                        if (m) pushAsin(m[1]);
                    }
                    if (seen.size > prev) hits += 1;
                }
                if (hits > 0) matched.push(sel);
            }
            return { asins: out, matched };
        }""",
        {"includeSponsored": include_sponsored, "selectors": selectors},
    )
    asins = []
    for x in (payload or {}).get("asins", []):
        n = normalize_asin(x)
        if n and n not in asins:
            asins.append(n)
    if learner:
        learner.record_outcome(mode, (payload or {}).get("matched", []), len(asins))
    return asins


def pick_binding_condition(page, learner: Optional[StudioAutoLearner] = None) -> Optional[str]:
    swatches = page.evaluate(
        r"""() => {
            const out = [];
            const nodes = document.querySelectorAll('#tmmSwatches .swatchElement, #twister .swatchElement, [id^="a-autoid-"]');
            for (const n of nodes) {
                const txt = (n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim();
                const disabled = n.className.includes('unavailable') || n.className.includes('a-button-disabled');
                if (txt) out.append ? out.push({ txt, disabled }) : out.push({ txt, disabled });
            }
            return out;
        }"""
    )
    for sw in swatches or []:
        low = sw["txt"].lower()
        if any(b in low for b in BLOCKED_BINDINGS) or sw.get("disabled"):
            continue
        for allowed in ALLOWED_BINDINGS:
            if allowed in low:
                matched = allowed.title()
                if learner:
                    learner.record_binding(matched)
                return matched
    body = (page.locator("body").inner_text(timeout=3500) or "").lower()
    if any(b in body for b in BLOCKED_BINDINGS) and not any(a in body for a in ALLOWED_BINDINGS):
        return None
    for allowed in ALLOWED_BINDINGS:
        if allowed in body:
            matched = allowed.title()
            if learner:
                learner.record_binding(matched)
            return matched
    return None


def verify_strict_asin_page(page, expected_asin: str) -> bool:
    target = normalize_asin(expected_asin)
    if not target:
        return False
    m = ASIN_IN_URL_RE.search((page.url or "").upper())
    url_asin = normalize_asin(m.group(1)) if m else None
    inp_asin = normalize_asin(
        page.evaluate(
            r"""() => {
                const el = document.querySelector('input#ASIN, input[name="ASIN"]');
                return el ? el.value : null;
            }"""
        )
    )
    return (inp_asin or url_asin) == target
