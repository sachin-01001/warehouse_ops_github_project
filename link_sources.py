# -*- coding: utf-8 -*-
"""Link Working ke FIXED sources (Link_Data.xlsx se). Link section me inke alawa koi link nahi chalta.
type: list = sliders + page ki books | best = bestseller/new release grid | search = search result pages"""

LINK_SOURCES = [
    {"name": "Award Winner", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/b?ie=UTF8&node=122176947011&nodl=0&ref=ebooks_dsk_sn_award-winners-3b94d"},
    {"name": "Best Books of 2025 So Far", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/b?ie=UTF8&node=17276804011&ref=abptr_srm_ed_boty_ebooks_dsk_sn_featured"},
    {"name": "Amazon Editorial", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/b?node=215530438011&ref=books_dsk_sn_sarah-selects-c6461"},
    {"name": "Goodreads New", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/b?node=23579470011&ref=books_dsk_sn_goodreads-cho-852bb"},
    {"name": "The New York Times Best Sellers", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/Books/b?ie=UTF8&node=549028&nodl=0&ref=ebooks_dsk_sn_new-york-time-f669d"},
    {"name": "Amazon Charts Top 20 (Most Read)", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/charts/2026-06-21/mostread/nonfiction?ref=chrt_bk_nav_fwd"},
    {"name": "Early Access to Editors' Picks", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/firstreads?ref=books_dsk_sn_amazon-first--93891"},
    {"name": "Amazon Best Sellers", "pages": 2, "type": "best",
     "url": "https://www.amazon.com/gp/bestsellers/books/ref=pd_zg_ts_books"},
    {"name": "Best Books by Month", "pages": 1, "type": "list",
     "url": "https://www.amazon.com/gp/browse.html?node=17143709011&nodl=0&ref=ebooks_dsk_sn_editors-picks-0c4bd"},
    {"name": "Amazon Hot New Releases", "pages": 2, "type": "best",
     "url": "https://www.amazon.com/gp/new-releases/books/ref=zg_bsnr_nav_books_0"},
    {"name": "Pre Order Books", "pages": 3, "type": "search",
     "url": "https://www.amazon.com/preorder-books/s?k=preorder+books"},
]


def find_source(url: str):
    u = (url or "").strip()
    return next((s for s in LINK_SOURCES if s["url"] == u), None)
