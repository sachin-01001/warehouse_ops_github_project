# Warehouse Ops — ISBN Packing, Box QC & Check Status Tracker

End-to-end web application for warehouse operations:
1. **Page 1 — ISBN Packing:** Upload stock Excel/CSV, scan/check ISBNs, track OK vs Reject, copy OK list, and export scan report to Excel.
2. **Page 2 — Box QC:** Upload packing sheet (`packing_sheet.xlsx` format), enter **Box Series** and click **Open Box**, view **Title**, **Author**, **Weight**, **Case Qty**, and **Label ISBN / FNSKU (Column E)**, scan with camera or barcode scanner with configurable **2.0s / 2.5s / 3.0s** same-label cooldown, **Voice** & **Vibration** alerts, save box QC, and export QC report to Excel.
3. **Page 3 — Check Status:** View all important boxes marked **Check** in **Column Z** (or toggled in Box QC) along with their **Box No** and QC status (**`OK`** or **`PENDING`**), plus export to Excel.
4. **GitHub Cloud Sync (`sync_state.json`):** Push from phone and pull on laptop using a GitHub Fine-Grained Personal Access Token (`Contents: Read and write` for this repository).

## Quick Setup on GitHub
1. Create a new GitHub repository and upload all files from this ZIP (keeping `.github/workflows/` and `sync_state.json`).
2. Enable **GitHub Pages** (`Settings` → `Pages` → `Build and deployment` → `GitHub Actions`).
3. Create a **Fine-grained personal access token** (`GitHub` → `Settings` → `Developer settings` → `Fine-grained personal access tokens`) scoped to this repository with **Contents: Read and write**.
4. Open the hosted app URL on your phone and laptop, click **☁️ Sync**, enter `owner/repo`, branch `main`, and your token to push/pull `sync_state.json`.
