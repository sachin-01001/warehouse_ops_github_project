// modules/packing.js
window.PackingModule = (() => {
  const stockMap = new Map();
  const scans = [];
  let lastAction = null;

  function applyBulkStock() {
    const raw = document.getElementById('packBulkStockInput')?.value || '';
    const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    let added = 0;
    for (const line of lines) {
      const parts = line.split(/[\t,|]+/).map(x => x.trim());
      const isbn = window.ExtractorModule.normalizeIsbn(parts[0] || '');
      if (!isbn) continue;
      const qty = parseInt(String(parts[1] || '0').replace(/[^0-9-]/g, ''), 10) || 0;
      const loc = parts[2] || 'MAIN';
      stockMap.set(isbn, { isbn, qty, loc });
      added++;
    }
    const info = document.getElementById('packStockSummary');
    if (info) info.textContent = `Stock Master items: ${stockMap.size} (updated ${added} lines)`;
  }

  function recordScan() {
    const inp = document.getElementById('packScanInput');
    const code = window.ExtractorModule.normalizeIsbn(inp?.value || '');
    if (!code) return;
    const valid = window.ExtractorModule.isValidISBN13(code) || window.ExtractorModule.isValidISBN10(code);
    const entry = stockMap.get(code) || { isbn: code, qty: 0, loc: 'UNLISTED' };
    const row = { isbn: code, valid: valid ? 'VALID' : 'CHECK_ISBN', stockQty: entry.qty, location: entry.loc, time: new Date().toLocaleTimeString() };
    scans.unshift(row);
    lastAction = { type: 'add', row };
    if (inp) inp.value = '';
    renderScans();
  }

  function undoLast() {
    if (!lastAction) return;
    if (lastAction.type === 'add') {
      const idx = scans.indexOf(lastAction.row);
      if (idx !== -1) scans.splice(idx, 1);
    }
    lastAction = null;
    renderScans();
  }

  function renderScans() {
    const body = document.getElementById('packScansBody');
    if (!body) return;
    body.innerHTML = scans.length ? scans.map((s, i) => `
      <tr><td>${i + 1}</td><td>${s.isbn}</td><td>${s.valid}</td><td>${s.stockQty}</td><td>${s.location}</td><td>${s.time}</td></tr>
    `).join('') : '<tr><td colspan="6" style="text-align:center;color:#94a3b8;">No packing scans yet.</td></tr>';
  }

  function exportPackingExcel() {
    if (!scans.length) return alert('No packing scans to export.');
    const ws = XLSX.utils.json_to_sheet(scans);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Packing_Scans');
    XLSX.writeFile(wb, `Packing_Scans_${new Date().toISOString().slice(0, 10)}.xlsx`);
  }

  return { applyBulkStock, recordScan, undoLast, renderScans, exportPackingExcel };
})();
