# Warehouse Ops & Universal Book Extractor Studio (v23)

Complete end-to-end updated project with all requested features:
- **Clean Binding & Price Separation**: Strips currency symbols, amounts, and dashes from `Binding`, filling `Price` if empty.
- **Weight Conversion (`0.xxx` unitless kg)**: Converts grams, kg, compound weights (`1 kg 320 g` -> `1.320`), `lbs`, and `oz` to numeric 3-decimal kg format (`230 g` -> `0.230`).
- **Binding Priority Filter**: Prioritizes `Hardcover`, `Paperback`, and `Board Book`; falls back to `Kindle` / `Kindle Edition` only if none of the 3 exist; skips all other bindings.
- **Box Set Expansion & Strict Single-Tab Mode**: Extracts individual books in box sets and keeps extraction in a single tab (closing extra tabs automatically).
- **Browser Selection & Live Background Toggle**: Choose `Edge`, `Firefox`, or `Chromium` and toggle Background (`headless`) mode ON/OFF live.
- **Selective Data Fields**: Extract All Fields, Pub Date Only, Author + Pub Date, or Binding + Price + Weight.
- **Improved PDF -> Detailed Excel**: `/pdf/extract-table-xlsx` exports tables/structured text from any PDF into an `.xlsx` file.
- **USPS Accumulative Batch Paste ("Add to List" for 1,000-2,000+ IDs)**: Paste a 35-ID batch page dump, click **Add to List** to append & deduplicate into the accumulated tracking table (persisted in `localStorage`), repeat as many times as needed, and export all accumulated IDs to Excel.
- **Amazon Top 1-100 Sales Rank Books**: Extracts Hardcover & Paperback books from `amazon.in` and `amazon.com` best sellers into a 2-sheet Excel file (`amazon.in` and `amazon.com`).
- **Admin Full Password Access**: Admin can update their own password and any user's password.
