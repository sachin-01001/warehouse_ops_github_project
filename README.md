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
