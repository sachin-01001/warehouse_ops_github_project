# Warehouse Ops & Universal Book Extractor Studio

Files: `server.py` (API) · `worker.py` (scraping) · `index.html` (UI) · `google_apps_script/Code.gs` (cloud sync) ·
`pack_project.py` (zip) · `clean_project.py` (folder size) · `.env.example`

## Laptop par chalana
1. `pip install -r requirements.txt` aur `python -m playwright install chromium`
2. `python server.py` (ya apna `start_helper.bat`)
3. Browser me **http://localhost:8000/** kholein.
4. **Server ON/OFF Button:** UI ke top header mein ab Server ka status live dikhta hai (`⚡ Server: ON/OFF`). **⏹ Server OFF** dabane par backend ka `/shutdown` endpoint call hokar server safety ke sath completely close ho jata hai (system resource free karne aur system slow hone se bachane ke liye). Server ON karne ke liye `start_helper.bat` use karein.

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
- CAPTCHA / "I am human" bypass extension support **nahi** hai — Amazon ka security control hai, auto-click nahi kiya ja sakta.
- CAPTCHA aane par run pause hota hai aur UI par warning dikhta hai. Browser mein **khud manually tick karein ("I am human")** — solve hone ke baad working **apne-aap resume** ho jayegi (OK button ki zaroorat nahi).
- Firefox bhi persistent profile (`bot_profile_v33_firefox_*`) use karta hai — session/cookies/CAPTCHA-clearance reuse hote hain, jisse CAPTCHA kam aata hai.
- Speed ke liye Turbo + HTTP-first use karein.
