# Warehouse Ops & Universal Book Extractor Studio

Files: `server.py` (API) · `worker.py` (scraping) · `index.html` (UI) · `google_apps_script/Code.gs` (cloud sync) ·
`pack_project.py` (zip) · `clean_project.py` (folder size) · `.env.example`

## Laptop par chalana
1. `pip install -r requirements.txt` aur `python -m playwright install chromium`
2. `python server.py` (ya apna `start_helper.bat`)
3. Browser me **http://localhost:8000/** kholein.

## Folder size (500 MB+) kyun badhta hai
Har run ka Chromium cache `bot_profile_v33_*` folder me jama hota tha. Ab:
- Browser cache limit ke saath chalta hai, aur **har run ke start/end par cache apne-aap saaf** hota hai (login/cookies/CAPTCHA-clearance safe rehte hain).
- Admin tab → **Browser cache saaf karo** button, ya `python clean_project.py` (poora reset: `--full`).
- `.venv` aur `pip` packages ka size alag hai — wo normal hai; zip/GitHub me `.venv` jata nahi.
- `python pack_project.py` → profile, cache, `.env` hata kar chhota zip banata hai.

## Multi-device sync (laptop + phone) — GitHub token nahi, Google Script se
Sync hota hai: Users, Extracted Rows, Stock Master, Packing Sheet, Box QC. Har 5–10 sec. Controls sirf **Admin tab** me; data sab IDs se sync.
1. `google_apps_script/Code.gs` kholein → script.google.com par naya project → paste → **SECRET** badlein (lamba random).
2. Deploy → New deployment → Web app → Execute as **Me**, access **Anyone** → URL copy (`…/exec`).
3. Laptop par admin login → Admin → ☁ Cloud Sync → URL + SECRET → **Auto Sync ON** → Save & Connect.
4. Phone par: GitHub Pages link kholein → login screen par **"Naya device? Cloud se connect"** me URL + SECRET → Connect → apne ID/password se login. Phone par stock/QC/results laptop se aa jayenge, aur laptop band ho to bhi QC wahin se aage chalta hai.

## GitHub par host (sirf UI)
1. Repo banayein, `index.html` (+ chahein to baaki files) upload karein. `.env`, `bot_profile*`, SECRET **mat** daalein (`.gitignore` ready hai).
2. Settings → Pages → Branch `main` / root → link milta hai.
3. Phone me wahi link kholein. Scraping sirf laptop par chalti hai (server.py wahin chalta hai); phone par data dekhna/QC/stock chalta hai.

## Dhyan rakhein
- Default `admin / 12345678` badal dein. Public GitHub repo me `index.html` ke andar default users dikhte hain.
- Users ke passwords app me `btoa` (reversible) hain aur cloud me bhi isi form me jate hain; Drive file sirf aapke account me hai, par SECRET kisi ko na dein.
- Sync last-write-wins hai: do devices ek hi record ek saath badlen to baad wala jeetta hai.
- Tab chhupa ho (background) to polling ruk jaati hai; wapas aate hi turant sync.
- Google Apps Script ki daily limits hoti hain; bahut saare devices 5 sec par khuli chhodne se bachein.

## Optional .env
`HTTP_FIRST=1` → ISBN/Link/Title+Author pehle HTTP se, block dikhe to browser fallback.

## Update (Warehouse + Universal fixes)
- **Universal Run**: ISBN/Link/Title ab kisi bhi ON working par chalte hain (sirf Top Search ON ho to ISBN bhi Top-N search me jayega).
- **Camera scan**: patla panel, beep + vibration, zoom, scan list me har scan ke aage ✕ delete, case qty/QTY se zyada scan par ⚠ EXTRA.
- **OK (Add Box to List)** ke baad box details hat jate hain, "➕ New Box Open" aata hai.
- **ISBN Stock Check (bina box series)**: Stock Master se pura data, Manual Stock + Comment, delete, duplicate scan count, alag CSV export. QC Box export alag.
- **Google Script**: `Code.gs` me naya collection `isbnchk` juda hai — **Code.gs dobara paste karke "New version" deploy karein**, warna ISBN Check cloud sync nahi hoga (baki sab chalta rahega).
- Amazon "I am human" auto-tick / CAPTCHA extension support **nahi** hai; CAPTCHA aane par run pause hota hai, aap solve karke "OK — Resume" dabate hain. Speed ke liye Turbo + HTTP-first use karein.

## Update (Binding slider + Top-N organic results)
- **Binding slider**: Amazon ka format selector ab slider/carousel hai. `reveal_binding_slider()` slider ko next-arrow se aage scroll karta hai, aur `discover_binding_candidates()` slider cards, purane `#tmmSwatches` aur page ke embedded twister JSON — teeno se Hardcover/Paperback/Board Book links nikalta hai.
- **Top-N search**: sirf organic results gine jate hain. Sponsored cards aur beech me aane wali horizontal (carousel) books skip hoti hain, aur ginti top-N poore hone tak chalti rehti hai. HTTP-first search bhi yahi filter use karta hai.
- Note: yeh Amazon ke live pages par maine test nahi kiya (fixture HTML par test hua). Agar Amazon ka layout phir badle to `_BINDING_ITEM_SELECTORS` aur `_SPONSORED_SEL` (worker.py) me selector badal sakte hain.

- **Amazon.com Deliver-to ZIP**: `worker.py` me `US_DELIVERY_ZIP = "10001"` hard-coded hai. amazon.com par har mode (ISBN/Link/Title/Top Search) se pehle ZIP set hota hai taaki USD price/availability usi location ki aaye. Dusra ZIP chahiye to sirf yeh constant badlo. amazon.com par HTTP-first band rehta hai (browser flow use hota hai).

## Update v42
- **Top 1-100** ab Extractor tab me Top-N ke side me (alag tab hata diya).
- **Proxy rotation + multi-user jobs + Admin controls** (Admin tab: Live Jobs Monitor, Proxy & Limits, Activity Log). Optional `.env` me `ADMIN_TOKEN`.
- **BLUEPRINT.md** = poora project structure/blueprint. Kisi bhi AI ko yahi file do — wo wahin se aage kaam karega. Har update ke baad isme CHANGELOG update hota hai.

## Update v42.1
- **Buy box na ho** tab bhi price/binding pick hoti hai: format/slider card ki price, "New from / other sellers" price, embedded price, last me MRP. Binding "Format: Paperback" ya details ("Paperback : 320 pages") se.


## Update v43
- Top-N me har binding milte hi table me aati hai. Sirf English books.
- Stop ab beech me bhi kaam karta hai; atakne par **Refresh & Restart** dabayein. Update ke baad server band karke dobara chalayein.


## Update v43.1
- Large Print books har section me skip. Paperback/Hardcover na hon to Kindle.


## Update v43.2
- US ZIP field (default 10001). Horizontal shelves sirf Box Set/Collection title search par skip.


## Update v44
- Buttons: Pause, Resume, Restart, Hard Refresh, Server OFF. Browser launch auto-recovery. Selector fallbacks.


## Update v45
- Optional Parallel Matrix, Working Source column, auto cache cleanup, Hard Refresh se Top-N continue.


## Update v46
- Job controls top header me, Admin ⚙️ icon se. Working Source filter. Task List me PDF.


## Update v47
- Label Change tab, refresh-proof auto-save, box edit, ISBN Check XLSX.


## Update v47.1
- Label Change alag sheet nahi leta, Packing Sheet se chalta hai.


## v48
- Har binding par pehle language check hoti hai. English nahi to turant agli binding; koi English binding na ho to book skip.

## v48.1
- Top N ab sirf Top N books aur unki bindings ka data nikalta hai.
\n## v48.2\n- Search list me "Spanish Edition" jaisi books ab khulti hi nahi.\n
## v48.3
- Top N me poori N English books li jati hain; dusri language wali ki jagah agli book.

## v48.4
- Top N search ab normal Amazon search jaisa (bina Books filter).

## v48.5
- Top N me sirf books (Paperback/Hardcover/Board book/Kindle wale results).

## v48.6
- Bestseller link par same section dobara chalne wali dikkat fix.

## v51
- Link Working: khuli book ke Hardcover / Paperback / Board book par switch karke data leta hai. Kindle data nahi. Kisi book me print binding na mile to `link_debug` folder me us page ka format hissa save hota hai.

## v49
- Link Working: dropdown se source chunein aur Run. Naye link `link_sources.py` me judte hain.

## v50 (22 Dec 2026) — final rules (purane rules se takraye to yahi lagu)
- ISBN: sirf top non-sponsored result; match na ho to usi page ki binding badlo; language filter nahi; Large Print nahi; warna Not Found.
- Title+Author: sirf top 1 book, title/author match (80% shabd); Hardcover/Paperback/Board book, English; box set ho to andar ki books bhi; warna Not Found.
- Link: sirf 11 fixed sources. Top N: sirf main search list, N English books, max 5 search pages.
- Sab jagah: Kindle, HTTP fast mode, Large Print band. Ek book max 90 sec; page load 2 try; browser crash par restart.
- Top 1-100 section hata diya.

