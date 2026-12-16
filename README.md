# Warehouse Ops Pro — Secure ISBN Packing, Box QC & Auto-Sync

## What's New in Production v2
1. **Role-Based Login Security (Admin & Packer):**
   - App blocks all data until authenticated with SHA-256 encrypted credentials.
   - **Default Admin Login:** 
   - **Default Packer Login:**
2. **Admin User Management (`4. Admin` Tab):**
   - Admin can create unlimited Packer or Admin IDs (`Name`, `User ID`, `Password`, `Role`), disable/enable accounts, and view Manual Stock Edit Audit Logs.
3. **Zero-Click Automatic Cloud Sync (PC <-> Mobile):**
   - Auto-detects `owner/repo` from GitHub Pages URL (`sachin-01001.github.io/warehouse_ops_github_project
/`).
   - Once GitHub Fine-Grained Token (`Contents: Read and Write`) is saved once in Cloud Settings, every scan, manual stock edit, or new Packer ID **auto-pushes within 1.5s** and **auto-pulls every 12s** across PC and Phone.
4. **Manual Stock & Warehouse Location Editor (`ISBN Packing`):**
   - Edit `Manual Found Qty` and `Warehouse Location` for any ISBN (even if Stock Sheet shows `0`).
   - Excel Export separates **`Sheet Stock`**, **`Manual Updated Stock`**, **`Final Effective Stock`**, **`Warehouse Location`**, and **`Updated By`** into distinct columns.

## Deployment Steps
1. Extract this ZIP and upload all files (`index.html`, `sync_state.json`, `README.md`, and `.github/workflows/`) to your GitHub repository (`main` branch).
2. Recommended: Make your GitHub repository **Private** (`Settings` -> `General` -> `Change visibility`) so `sync_state.json` is never publicly readable while GitHub Pages remains live.
3. Open your live site, login as `admin` / `admin123`, click the cloud icon (`☁️`), enter your GitHub Fine-Grained Token once, and start working across PC and Mobile seamlessly.
# Universal Book Catalog & Amazon Enrichment Studio (v3)

## What's New in v3 (Power / Internet Drop & Resume Support)
- **Server Checkpoint (`progress_checkpoint.json`)**: Every completed ISBN, PDF book, or link-harvested book is saved atomically right away so power cuts or internet drops do not wipe prior progress.
- **Browser Auto-Backup (`localStorage`)**: Extracted table rows are automatically backed up in your browser.
- **Resume From Checkpoint Button**: Click **Resume From Checkpoint** after power or internet returns to skip already-saved items and continue from where it stopped.
- **Reset All & Checkpoint**: Clears table rows and deletes `progress_checkpoint.json` when starting a fresh batch.


---

## v14 Unified Release — Book Extractor Studio + Warehouse Ops

### Default Login Credentials
- **Admin:** `admin` / `admin123` (Full access to Book Extractor, USPS Tracking, ISBN Packing, Box QC, Col Z Check, User/Role Management, Audit Logs & Cloud Sync)
- **Packer:** `packer1` / `123456` (Role-restricted access; Admin panel hidden)

### Included Files
- `index.html` — Unified single-file frontend combining Book Extractor Studio (v13) + Warehouse Ops & QC Suite
- `server.py`, `requirements.txt`, `start_helper.bat`, `run_server.bat` — Local Python helper for Amazon extraction, OCR & USPS tracking
- `sync_state.json`, `.github/workflows/sync-state.yml`, `.github/workflows/pages.yml` — GitHub Pages & cross-device state sync files
- `work/sample_work.js` — Starter template for dynamic custom work subheads
