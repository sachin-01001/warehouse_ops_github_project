# BLUEPRINT — Warehouse Ops & Universal Book Extractor Studio

> **Kisi bhi AI ke liye:** is file ko poora padho, phir seedha kaam shuru karo. Purani kahani / chat share karne ki zaroorat nahi.
> **Rule (har update ke baad):** (1) neeche "CHANGELOG" me nayi entry sabse upar jodo, (2) jo bhi file/endpoint/setting badli use is file ke related section me update karo, (3) `Version` badlo, (4) `README.md` me sirf user-facing note jodo. Is file ko purana mat rehne do.

- **Version:** v51 (2026-12-23)
- **Owner language:** Hinglish (Hindi in Roman script). UI text aur user se baat isi me; code comments English/Hinglish mix.
- **Stack:** Python 3.10+ / FastAPI + Playwright (backend, `localhost:8000`), single-file `index.html` frontend (vanilla JS, no build step), optional Google Apps Script cloud sync.
- **Run:** `start.bat` (Windows; venv + packages + Playwright browsers + server + opens browser). UI: `http://localhost:8000/`.

---

## 1. Product ek nazar me
1. **Book Extractor tab** — Amazon (amazon.in = INR, amazon.com = USD) se book data nikalna: ISBN / Link / PDF / Title+Author / Top-N search / Top 1-100 bestsellers. Universal Input card sab tarah ka data (Excel, CSV, PDF, image OCR, paste) leta hai aur ON/OFF working buttons se decide hota hai ki kis working par chale.
2. **Stock Master & Packing QC tab (Warehouse)** — Stock file + Packing sheet upload, Box Series QC with camera/label scan, aur alag **ISBN Stock Check** (bina box series).
3. **Admin tab** — users/roles/permissions, **Live Jobs Monitor**, **Proxy rotation + limits**, **Activity log**, **Cloud Sync (Google Script)**, disk/cache clean.
4. **Multi-device sync** — Google Apps Script (no GitHub API/token). Laptop band ho to phone se same data.

## 2. File map (root = project folder)
| File | Role |
|---|---|
| `link_sources.py` | Link Working ke 11 fixed sources. |
| `link_binding.py` | SIRF Link Working: ASIN kholne ke baad binding switch + extract. |
| `server.py` | FastAPI app: API endpoints, **job queue/manager**, admin API, activity log, Top-1-100 worker, stock/packing store, `/universal/parse`, PDF endpoints. Imports `worker` (`import worker as W`, `from worker import *`). |
| `worker.py` | Scraping engine: Playwright launcher (+proxy), parsing, binding discovery, modes (isbn/link/title_author/top_search), HTTP-first path, captcha pause/resume, checkpoint, settings.json + proxy pool, per-job state proxy. |
| `index.html` | Poora frontend (login, 3 tabs, all JS). Markers: `/* ==== CLOUD SYNC START/END ==== */`, sections `UNIVERSAL INPUT`, `ADMIN: jobs / proxy / activity`. |
| `google_apps_script/Code.gs` | Cloud sync backend (SECRET placeholder). GitHub par safe. |
| `private/Code_with_secret.gs` | Same + user ka SECRET. **Kabhi GitHub par nahi** (`private/` gitignored). Google Script me yahi paste hota hai. |
| `start.bat` / `run_server.bat` | Windows launchers. |
| `pack_project.py/.bat` | Zip banata hai (profiles, caches, `.env`, `settings.json` skip). `--with-data` data files bhi. |
| `clean_project.py/.bat` | Browser profile cache clean (`--full` profiles bhi). |
| `requirements.txt`, `.env.example`, `.gitignore`, `README.md`, `BLUEPRINT.md` | Config/docs. |
| Runtime files (gitignored) | `.env`, `settings.json` (proxy list + admin limits), `activity_log.jsonl`, `progress_checkpoint.json` & `progress_checkpoint_<user>.json`, `sync_state.json`, `bot_profile_v33_*` dirs. |

## 3. Backend architecture
### 3.1 Per-job state (multi-user) — IMPORTANT
- `worker.JOBS: {job_id: {id,user,state,created,started,finished,slot,mode,marketplace}}`; `state` = dict from `_new_state()` (running, queued, total, completed, extracted_rows, current_item, status_msg, captcha_paused, captcha_confirmed_resume, stop_requested, rows, failed_items, proxy, headless, visibility_toggle_requested, last_error).
- Worker code still calls `update_progress(...)` / `PROGRESS_STATE[...]`. `PROGRESS_STATE` ek **proxy mapping** hai jo current thread ke `_tl.job_id` ki state par jaata hai (`_cur_state()`); thread ke bina → `_DEFAULT_STATE` (Top-1-100 worker isi par chalta hai).
- Thread-locals `_tl`: `job_id, user, speed, http_first, proxy, slot`. `spd()` aur `_http_first_on()` inhi se padhte hain (global `SPEED_FACTOR`/`HTTP_FIRST` sirf fallback).
- `server._job_thread` : queue me wait (`JOB_COND`, `ACTIVE_SLOTS`, limit = `settings.max_parallel`) → slot milne par `run_extraction_worker`. **Slot number = browser profile suffix** (`extractor`, `extractor_1`, ...) taaki parallel jobs ka profile lock na ho.
- **Ek user ka ek hi active/queued job** (409 otherwise; Matrix `allow_parallel` isse chhoot). Finished jobs me se last 15 memory me rehte hain.
- Checkpoint per user: `checkpoint_path(user)`.

### 3.2 Modes (per-item `mode` in `/extract/start` items)
`isbn`, `link` (product/listing link, `max_pages`), `title_author`, `top_search` (`top_n`; query = title / ISBN / link). `run_extraction_worker` loop me `item_mode` branch.
- **v43 rules**: Top search ek book ek tab, row turant add; sirf English books (sab sections).
- **v48 order**: har binding page par language check → English ho tabhi data extract; warna agli binding.
- **Top search**: sirf **organic** results — `organic_search_urls()` sponsored cards skip karta hai; horizontal shelves sirf box set/collection title par skip, ginti top_n tak chalti rehti hai. Phir har product ke saare Priority bindings.
- **Bindings**: priority = Hardcover > Paperback > Board Book (Kindle sirf fallback; audio/large print/CD blocked). `discover_binding_candidates()` = purana `#tmmSwatches` + **naya slider/carousel** (`_BINDING_ITEM_SELECTORS`) + page ke embedded twister JSON (`dimensionValuesDisplayData`). `reveal_binding_slider(page)` next-arrow click/scroll karta hai. Selector badalna ho to yahin.
- **Price/binding without buy box**: `parse_product_page_dom` pehle normal selectors (`#corePrice...`) try karta hai; khali ho to `price_fallback` / `binding_fallback` (upar changelog v42.1). Order badalna ho to wahi 2 functions.
- **Box set** (Top N me band, v48.1): `is_box_set_product` → `extract_box_set_individual_book_urls` → har book ke bindings.
- **amazon.com**: UI se ZIP (`us_zip`), default `US_DELIVERY_ZIP = "10001"`. `ensure_us_location()` har mode se pehle (per browser session ek baar). amazon.com par HTTP-first band (price ZIP par depend).
- **HTTP-first** (opt-in checkbox / `HTTP_FIRST=1`): httpx se pehle try; koi bhi block/mismatch → browser fallback. `_http_row_ok` guard.
- **Turbo**: `speed=0.35`, images/fonts/media block.
- **CAPTCHA**: `wait_if_captcha_present` job ko pause karta hai; user khud solve karke "OK — Resume" dabata hai. **Auto-solve / auto-tick / extension se bypass NAHI banana** (policy; user ko bataya ja chuka hai).

### 3.3 Proxy rotation
- `settings.json` (`load_settings/save_settings`): `proxy_enabled, proxies[], rotate_every, rotate_on_fail, max_parallel(1-8), max_items_per_job`.
- Formats: `http://user:pass@host:port`, `host:port`, `host:port:user:pass`, `socks5://host:port` (`parse_proxy`). Round-robin `next_proxy()`; fail hone par `mark_proxy_bad` (10 min skip).
- Job start par ek proxy; har `rotate_every` items par ya last item fail hone par (rotate_on_fail) browser relaunch next proxy ke saath. Proxy Playwright launch (`_launch_browser_session_raw`, `_tl.proxy`) aur httpx (`http_fetch_html`) dono me lagta hai.
- Proxy test: `POST /admin/proxy/test` (api.ipify.org via each proxy).

### 3.4 API (server.py)
| Endpoint | Kaam |
|---|---|
| `GET /` , `GET /health` | UI serve / health |
| `POST /extract/start` | body: mode, items[], marketplace, max_pages, headless, browser, selected_fields, turbo, http_first, **user_id** → `{job_id}` (queue) |
| `GET /extract/progress?job_id=&user_id=` | job state (+`job_id`); fallback latest job of user / default |
| `POST /extract/stop?job_id=&user_id=` | apna job stop |
| `POST /extract/pause`, `/extract/resume` | pause / resume |
| `POST /shutdown` | server band (sirf localhost) |
| `POST /extract/resume-captcha?job_id=&user_id=` | CAPTCHA ke baad resume |
| `POST /browser/visibility` | headless toggle (job_id/user_id optional) |
| `GET/DELETE /checkpoint?user=` | per-user checkpoint rows |
| `POST /universal/parse` | xlsx/xls/csv/pdf/image(OCR)/text → items (isbn/link/title) |
| `POST /pdf/extract-entries`, `/pdf/extract-table-xlsx` | PDF tools |
| `POST /top100/start`, `GET /top100/progress` | Amazon Top 1-100 (in+com, Hardcover & Paperback) |
| `/stock/*`, `/packing/*`, `/files/large-upload` | warehouse server store (UI mostly browser-side) |
| `GET /maintenance/disk`, `POST /maintenance/clean-cache` | profile size / clean (409 if any job running) |
| **Admin** (header `X-Admin-Token` agar `.env ADMIN_TOKEN` set; `X-User` log ke liye): `GET/POST /admin/settings`, `POST /admin/proxy/test`, `GET /admin/jobs`, `POST /admin/jobs/{id}/stop`, `POST /admin/jobs/stop-all`, `GET/DELETE /admin/activity` | |
- Activity log events: `job_queued, job_start, job_end, job_stop_by_user, job_stop_by_admin, stop_all_jobs, settings_changed`.
- Proxies GET par password masked (`***`); POST me masked line wapas bhejo to original password retain hota hai.

## 4. Frontend (index.html)
- **Auth**: users `localStorage wh_users_v34` (btoa passwords — weak, local only; default `admin/12345678`, `packer1/12345678` **badal do**). Session `sessionStorage wh_sess_v34`. Roles ADMIN/PACKER + perms `{extractor, top100, warehouse, admin}`.
- **Tabs**: Extractor (Universal Input; sections 1-4 working cards; **5 Top Search + 6 Top 1-100 side-by-side** (`#top100Card`, perm `top100` se hide); results table/export), Warehouse, Admin. Top100 ka alag tab hata diya gaya.
- **Universal Input**: `uniItems` (kind isbn|link|title), working buttons `wkIsbn, wkLink, wkTitle, wkTop`. `uniBuildItems()` routing: ISBN → isbn (ON) warna top_search → title_author → isbn; Link → link (ya top_search); Title → top_search → title_author. Editable preview, failed-items panel + retry.
- **Job UI**: `curUserId()`, `currentJobId` (sessionStorage `wh_job_id`), `startProgressPoll`, `stopMyJob`, `resumeJobPolling` (reload/phone par chalta job wapas dikhta hai), proxy pill.
- **Warehouse**: stock `stockMasterMap`, packing `packingRowsBySeries`, QC list `checkedBoxesList`, **ISBN check list `isbnCheckList`** (code canonical 13-digit, `scanCount`, manual stock, comment, separate CSV). Camera: `BarcodeDetector` loop (`onCamCode` → `scanTarget` qc/isbn), `scanFeedback` (beep+vibrate), thin 96px panel, per-scan delete, extra-scan flag (> min(caseQty, qty)), `newBoxOpen()` after OK. 3 s cooldown sirf QC scans par.
- **Cloud sync engine** (markers in file): collections `users, boxes, isbnchk, packing, rows, stock`; per-record last-write-wins + seq + tombstones; hash-diff push, chunk 1500; first pull before push; poll 5–10 s (paused when tab hidden). Adapters in `cloudAdapters` (snap/apply). Naya collection = `CLOUD_COLLS` + adapter + **`Code.gs` `COLLS`** (dono Code files) + user ko Apps Script redeploy.
- **Admin JS**: `adminApi`, `adminLoadSettings/SaveSettings/TestProxies`, `adminRefreshJobs` (3 s auto), `adminLoadActivity`, `adminTabOpened` (switchTab hook).

## 5. Google Apps Script setup (user ne kiya/kar raha hai)
`private/Code_with_secret.gs` paste → function `authorizeOnce` Run → Allow (Drive permission) → Deploy → Manage deployments → New version → Web app URL + SECRET ko Admin → Cloud Sync me daalo → Test connection. Code.gs badle to **New version** redeploy zaroori.

## 6. Constraints / decisions (mat todna)
- Pehle se chalti extraction logic (ISBN/Link/Title/Top) jaisi thi waisi hi — sirf additive changes.
- Single-tab flow, edge/firefox/chromium, headless toggle, amazon.in/.com only, **no USPS**.
- **CAPTCHA/"I am human" bypass nahi**, "Amazon Human Helper" jaisi extension load nahi hogi. Legit speed: Turbo, HTTP-first.
- SECRET / proxy list / `.env` kabhi GitHub me nahi.
- User free plan par hai (Claude browser/computer control nahi) — code sirf file-based deliver hota hai (zip).

## 7. Known gaps / ideas
- Live Amazon par binding-slider / sponsored-skip / ZIP-set **fixtures par tested, live par nahi** — pehle chhota run.
- Passwords `btoa` (reversible); backend auth sirf optional `ADMIN_TOKEN`; non-admin endpoints open hain (LAN me `0.0.0.0` bind — firewall/ADMIN_TOKEN dhyan).
- Top-1-100 ek global job (alag lock); proxy rotation usme nahi.
- Parallel jobs RAM-heavy (har job ek browser); default 2.
- `progress_checkpoint_<user>.json` kabhi auto-clean nahi hota.
- Ideas: per-user quotas, proxy per-job pinning, backend login, row-level export history.

## 8. Test checklist (kisi bhi change ke baad)
`python -m py_compile server.py worker.py` • `python -c "import server"` • index.html JS: `node --check` on extracted script + DOM-id cross-check • mock job queue test (2 parallel, 3rd queued, stop) • UI smoke (Playwright): login → Top100 card Top-N ke side me → Admin tab settings save • fixtures: `discover_binding_candidates`, `organic_search_urls`.

## 9. CHANGELOG (naya upar)
- **v51 (2026-12-23)** — Link Working binding switch: naya `link_binding.py` (format tiles `ref=tmm_*_swatch`, format area links, twister JSON, "more formats", click fallback). Kindle page ka data ab save nahi hota; sirf Hardcover/Paperback/Board book. "X Edition" (French/German...) listing par hi skip. Na mile to `link_debug/<asin>.html`. Baaki workings ka code nahi badla. Nakli Amazon page + server job test pass; live Amazon par nahi.
- **v49 (2026-12-22)** — Link Working: fixed sources `link_sources.py` + dropdown (`/link-sources`), server doosre link reject karta hai. Sponsored skip, slider max 5 (loop par ruk jao), sirf Hardcover/Paperback/Board book, Kindle/box set nahi, HTTP mode nahi. Buy box price `buy_box_price_el`. Fake test, live nahi. PENDING: ISBN section changes (sab section review ke baad).
- **v48.6 (2026-12-22)** — Bestseller loop fix: next page `pg=` (max 2), sirf grid items, same ASIN dobara nahi. Hard Refresh `skip_asins` bhejta hai. Fake test, live nahi.
- **v48.5 (2026-12-22)** — Top N Amazon search me sirf book cards (`is_book_card`: format label). Non-book ginti me nahi. Fake-page test, live nahi.
- **v48.4 (2026-12-22)** — Top N search URL normal browser jaisa: `&i=stripbooks` hataya. Live test nahi.
- **v48.3 (2026-12-22)** — Top N = N English books. Non-English / duplicate book ginti me nahi, agli book wahi number leti hai; zarurat ho to search page 2-5. See all formats/editions nahi khulta. Fake-page test, live nahi.
- **v48.2 (2026-12-22)** — Search card title me "Spanish/German/... Edition" ho to book nahi khulti (ginti me rehti hai). Binding page title/byline se bhi skip. Twister JSON sirf tab jab format selector khali ho. Fake-page test, live nahi.
- **v48.1 (2026-12-22)** — Top N: sirf Top N books aur unki bindings. Box set ke andar ki books / page ke carousel links ab nahi khulte (`expand_box_set=False`). Baaki modes jaise the. Fake-page test, live nahi.
- **v48 (2026-12-22)** — Speed: har binding par pehle language (`quick_page_language`, `skip_non_english`). Non-English binding turant skip, agli binding (Hardcover > Paperback > Board Book; Kindle fallback). Saari non-English to book skip (failed list me nahi). Non-English ISBN: search nahi, row nahi. ISBN/Link/Title/Top + HTTP-first + Top 1-100. Language na mile to row rakhte hain. Fake-page test, live Amazon par nahi.
- **v47.1 (2026-12-22)** — Label Change ab Packing Sheet se hi (`labelCode`: header "Label Change", warna AA); alag upload hataya. Old = column E.
- **v47 (2026-12-22)** — Label Change tab (`#labelTab`, object `L`; column "Label Change", warna AA). Auto-save IndexedDB `wh_autosave` (stock, packing, boxes, isbnchk, label). Box edit, ISBN Check XLSX. Label data cloud sync me nahi. Real browser/camera test nahi.
- **v46 (2026-12-22)** — Header: `#jobBar` (marketplace, Pause/Resume/Restart/Stop, Hard Refresh, Server OFF); Admin tab ab top ⚙️ icon (`#adminIcon`). Results `#wsFilter` (table + export). Task List: add-row, PDF type, default open.
- **v45 (2026-12-22)** — Har `CACHE_EVERY`=30 books/items par browser restart + apni profile ka cache clean (`clean_profile_cache(suffix)`; `disk_report` + Admin button pehle se). Optional Parallel Matrix (`#matrixCard`, `allow_parallel`, limit `max_parallel`). Row tag `working_source`. Hard Refresh Top-N me `start_book`/`done_books` se continue. Dedup key me marketplace. Offline test.
- **v44 (2026-12-22)** — Selector fallbacks (title/author/search cards). `_launch_with_recovery` (auto install, profile lock, nayi profile). `STOP_EVENT` per job (`_tl.stop_event`), `nap()`, `POST /extract/pause`, `/extract/resume`, `/shutdown` (sirf localhost). UI: Pause, Resume, Restart, Hard Refresh, Server OFF. Pause/Stop Top 1-100 par nahi. Windows/live Amazon par test nahi.
- **v43.2 (2026-12-22)** — Top-N: box set/collection title (`is_box_set_query`) par horizontal shelves skip, baaki searches me horizontal+vertical (sponsored dono me skip). US ZIP UI field `#usZip` → `us_zip` (`/extract/start`, `/top100/start`), default 10001, `us_zip()`, verify + warning. Offline test.
- **v43.1 (2026-12-22)** — Large Print global block (title, binding, publisher; `is_large_print_row`). Priority Paperback/Hardcover (Board Book pehle jaisa), dono na hon to Kindle; Top 1-100 me bhi Kindle fallback. Offline test.
- **v43 (2026-12-22)** — Top-N: ek-ek book (ek hi tab), binding milte hi row add (`on_row`). English-only sab sections + Top 1-100 (`is_english`, `_EnglishRows`; language na mile to row rakhte hain). Stop flag har page load/book/binding se pehle; UI `refreshRestartJob()`; stop-requested job naye job ko block nahi karta. Retry message me asli error. Offline test, live Amazon par nahi.
- **v42.1 (2026-12-22)** — Buy box na ho tab bhi data: `binding_fallback()` (Format text, selected format card, detail bullet "Paperback : N pages", subtitle/title, twister JSON) aur `price_fallback()` (format/slider card price, current-ASIN card, other-sellers/"New from" lines, offer widgets, embedded JSON, MRP last resort) — dono `parse_product_page_dom` me. Fixture-tested, live nahi.
- **v42 (2026-12-22)** — Top 1-100 tab hata kar Extractor tab me Top-N ke side me card (6). **Proxy rotation** (settings.json, per-N items / on-fail, httpx + Playwright, test button). **Multi-user jobs**: per-job state, queue, `max_parallel`, per-user single job, stop, reload-resume. **Admin**: Live Jobs Monitor, Proxy & Limits card, Activity Log, optional `ADMIN_TOKEN`, stop-all. `BLUEPRINT.md` added. `start.bat` added.
- v41.3 (2026-12-22) — amazon.com Deliver-to ZIP 10001 hard-coded for all modes; HTTP-first off on .com.
- v41.2 (2026-12-22) — Binding slider support (`discover_binding_candidates`, `reveal_binding_slider`); Top-N organic-only (sponsored/carousel skip).
- v41.1 (2026-12-20) — Warehouse: thin camera + beep/vibrate + scan delete + extra-scan flag; New Box after OK; separate ISBN Stock Check (+cloud collection `isbnchk`); Universal Run routing fix.
- v41 — Universal Input, HTTP-first, Turbo, failed-items retry, cloud sync (Google Script), folder-size cleanup, `worker.py` split from user's v41 `server.py`.
- Pre-v41 — user's own project (server.py v41 / index.html / README v39) was the base; first scratch build was discarded.

## v50 (22 Dec 2026) — final rules (purane rules se takraye to yahi lagu)
- ISBN: sirf top non-sponsored result; match na ho to usi page ki binding badlo; language filter nahi; Large Print nahi; warna Not Found.
- Title+Author: sirf top 1 book, title/author match (80% shabd); Hardcover/Paperback/Board book, English; box set ho to andar ki books bhi; warna Not Found.
- Link: sirf 11 fixed sources. Top N: sirf main search list, N English books, max 5 search pages.
- Sab jagah: Kindle, HTTP fast mode, Large Print band. Ek book max 90 sec; page load 2 try; browser crash par restart.
- Top 1-100 section hata diya.

