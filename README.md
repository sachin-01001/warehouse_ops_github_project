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
