// modules/extractor.js
window.ExtractorModule = (() => {
  const API_BASE = 'http://127.0.0.1:8000';
  let records = [];

  function normalizeIsbn(raw) {
    return String(raw || '').replace(/[^0-9Xx]/g, '').toUpperCase();
  }

  function isValidISBN10(code) {
    const c = normalizeIsbn(code);
    if (!/^[0-9]{9}[0-9X]$/.test(c)) return false;
    let sum = 0;
    for (let i = 0; i < 10; i++) {
      const val = (i === 9 && c[9] === 'X') ? 10 : parseInt(c[i], 10);
      sum += (10 - i) * val;
    }
    return sum % 11 === 0;
  }

  function isValidISBN13(code) {
    const c = normalizeIsbn(code);
    if (!/^(978|979)[0-9]{10}$/.test(c)) return false;
    let sum = 0;
    for (let i = 0; i < 12; i++) {
      const d = parseInt(c[i], 10);
      sum += (i % 2 === 0) ? d : d * 3;
    }
    return ((10 - (sum % 10)) % 10) === parseInt(c[12], 10);
  }

  function parseList(raw) {
    return String(raw || '').split(/[\r\n,;]+/).map(s => s.trim()).filter(Boolean);
  }

  async function checkBackend() {
    try {
      const res = await fetch(`${API_BASE}/health`, { method: 'GET' });
      return res.ok;
    } catch (_) {
      return false;
    }
  }

  function renderTable() {
    const body = document.getElementById('extTableBody');
    if (!body) return;
    if (!records.length) {
      body.innerHTML = '<tr><td colspan="13" style="text-align:center;color:#94a3b8;">No extracted rows yet.</td></tr>';
      return;
    }
    body.innerHTML = records.map((r, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${r.source || ''}</td>
        <td>${r.isbn || ''}</td>
        <td>${r.title || ''}</td>
        <td>${r.author || ''}</td>
        <td>${r.binding || ''}</td>
        <td>${r.publisher || ''}</td>
        <td>${r.weight || ''}</td>
        <td>${r.pubDate || ''}</td>
        <td>${r.currency || ''}</td>
        <td>${r.price || ''}</td>
        <td>${r.salesRank || ''}</td>
        <td>${r.site || ''}</td>
      </tr>
    `).join('');
  }

  async function runIsbnWorking() {
    const raw = document.getElementById('isbnWorkingInput')?.value || '';
    const domain = document.getElementById('isbnSiteSelect')?.value || 'amazon.in';
    const status = document.getElementById('extStatusText');
    const isbns = parseList(raw);
    if (!isbns.length) return alert('Paste ISBNs for ISBN Working.');
    if (!(await checkBackend())) {
      const msg = 'Local server offline (127.0.0.1:8000). Run run_server.bat first.';
      if (status) status.textContent = msg;
      return alert(msg);
    }
    if (status) status.textContent = `ISBN Working (${domain}): extracting bindings & details...`;
    const res = await fetch(`${API_BASE}/api/process-isbns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ isbns, domain, source: 'isbn working' })
    });
    const data = await res.json();
    const rows = Array.isArray(data?.results) ? data.results : [];
    records = rows.concat(records);
    renderTable();
    if (status) status.textContent = `ISBN Working (${domain}) complete: ${rows.length} rows.`;
  }

  async function runLinkWorking() {
    const raw = document.getElementById('linkWorkingInput')?.value || '';
    const siteMode = document.getElementById('linkSiteSelect')?.value || 'amazon.in';
    const domain = siteMode === 'auto' ? 'amazon.in' : siteMode;
    const status = document.getElementById('extStatusText');
    const links = parseList(raw);
    if (!links.length) return alert('Paste Amazon links for Link Working.');
    if (!(await checkBackend())) {
      const msg = 'Local server offline (127.0.0.1:8000). Run run_server.bat first.';
      if (status) status.textContent = msg;
      return alert(msg);
    }
    if (status) status.textContent = `Link Working (${domain}): opening links & extracting bindings...`;
    const res = await fetch(`${API_BASE}/api/process-links`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ links, domain, site_mode: siteMode, source: 'link working' })
    });
    const data = await res.json();
    const rows = Array.isArray(data?.results) ? data.results : [];
    records = rows.concat(records);
    renderTable();
    if (status) status.textContent = `Link Working (${domain}) complete: ${rows.length} rows.`;
  }

  async function runTitleAuthorWorking() {
    const raw = document.getElementById('taWorkingInput')?.value || '';
    const domain = document.getElementById('taSiteSelect')?.value || 'amazon.in';
    const status = document.getElementById('extStatusText');
    const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    if (!lines.length) return alert('Paste Title | Author lines.');
    const items = lines.map(l => {
      const parts = l.split(/[|\t]+/);
      return { title: (parts[0] || '').trim(), author: (parts[1] || '').trim() };
    });
    if (!(await checkBackend())) {
      const msg = 'Local server offline (127.0.0.1:8000). Run run_server.bat first.';
      if (status) status.textContent = msg;
      return alert(msg);
    }
    if (status) status.textContent = `Title+Author (${domain}): searching & extracting bindings...`;
    const res = await fetch(`${API_BASE}/api/process-title-author`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items, domain, source: 'title+author working' })
    });
    const data = await res.json();
    const rows = Array.isArray(data?.results) ? data.results : [];
    records = rows.concat(records);
    renderTable();
    if (status) status.textContent = `Title+Author (${domain}) complete: ${rows.length} rows.`;
  }

  async function runUspsTracking() {
    const raw = document.getElementById('uspsWorkingInput')?.value || '';
    const status = document.getElementById('extStatusText');
    const ids = parseList(raw);
    if (!ids.length) return alert('Paste USPS tracking numbers.');
    if (!(await checkBackend())) {
      const msg = 'Local server offline (127.0.0.1:8000). Run run_server.bat first.';
      if (status) status.textContent = msg;
      return alert(msg);
    }
    const res = await fetch(`${API_BASE}/api/process-usps`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tracking_ids: ids, source: 'usps tracking' })
    });
    const data = await res.json();
    const rows = (Array.isArray(data?.results) ? data.results : []).map(r => ({
      source: r.source, isbn: r.trackingId, title: r.status, site: r.site
    }));
    records = rows.concat(records);
    renderTable();
    if (status) status.textContent = `USPS Tracking processed: ${rows.length} items.`;
  }

  function clearRecords() {
    records = [];
    renderTable();
  }

  function exportExcel() {
    if (!records.length) return alert('No records to export.');
    const ws = XLSX.utils.json_to_sheet(records);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Amazon_Extractor');
    XLSX.writeFile(wb, `Amazon_Extractor_${new Date().toISOString().slice(0, 10)}.xlsx`);
  }

  return {
    normalizeIsbn, isValidISBN10, isValidISBN13,
    runIsbnWorking, runLinkWorking, runTitleAuthorWorking, runUspsTracking,
    clearRecords, exportExcel, renderTable
  };
})();
